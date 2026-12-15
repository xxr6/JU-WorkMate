"""P2 HTTP surface. Authentication precedes tenant-scoped queries."""

from datetime import datetime
from typing import Annotated
from uuid import UUID, uuid4

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.concurrency import run_in_threadpool

from app.core.errors import SecurityError
from app.infrastructure import tables as t
from app.infrastructure.database import tenant_now
from app.modules.audit.service import record
from app.modules.authorization.policy import ResourceScope, document_query, kb_gate, rbac, require
from app.modules.identity import service as identity
from app.modules.identity.security import decode_access, hasher
from app.modules.organization import schemas as s
from app.modules.organization import service as org

router = APIRouter(prefix="/api/v1")
bearer = HTTPBearer(auto_error=False)


def get_database(request: Request):
    database = getattr(request.app.state, "database", None)
    if database is None or not request.app.state.database_ready:
        raise SecurityError("DATABASE_UNAVAILABLE", 503)
    return database


async def context(
    request: Request,
    credential: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    x_tenant_id: Annotated[UUID | None, Header()] = None,
):
    if credential is None or credential.scheme.lower() != "bearer":
        raise SecurityError("UNAUTHENTICATED", 401)
    settings = request.app.state.settings
    claims = decode_access(credential.credentials, settings)
    tenant_id = x_tenant_id or claims["tid"]
    if tenant_id != claims["tid"]:
        raise SecurityError("UNAUTHENTICATED", 401)
    database = get_database(request)
    async with database.transaction(tenant_id) as session:
        principal = await identity.authenticated(
            session, credential.credentials, settings, tenant_id
        )
        request.state.principal = principal
        try:
            yield session, principal
        except SecurityError as exc:
            if exc.tenant_id is None:
                exc.tenant_id, exc.actor_id = principal.tenant_id, principal.member_id
            raise


Context = Annotated[tuple, Depends(context, scope="function")]
Revision = Annotated[int, Header(alias="If-Match", ge=1)]


@router.post("/auth/login", tags=["identity"])
async def login(request: Request, payload: s.Login):
    return await identity.login(
        get_database(request),
        request.app.state.settings,
        payload.tenant_id,
        payload.login_name,
        payload.password.get_secret_value(),
        request.client.host if request.client else "unknown",
    )


@router.post("/auth/refresh", tags=["identity"])
async def refresh(request: Request, payload: s.Refresh):
    return await identity.refresh(
        get_database(request), request.app.state.settings, payload.refresh_token.get_secret_value()
    )


@router.post("/auth/logout", tags=["identity"])
async def logout(ctx: Context):
    session, principal = ctx
    await session.execute(
        t.sessions.update()
        .where(t.sessions.c.id == principal.session_id)
        .values(revoked_at=await tenant_now(session))
    )
    await record(
        session,
        principal.tenant_id,
        principal.member_id,
        "auth.logout",
        "session",
        principal.session_id,
    )
    return {"status": "revoked"}


@router.get("/me", tags=["identity"])
async def me(ctx: Context, request: Request):
    session, principal = ctx
    epoch = await session.scalar(
        sa.select(t.tenants.c.policy_epoch).where(t.tenants.c.id == principal.tenant_id)
    )
    tenant = (
        (
            await session.execute(
                sa.select(t.tenants.c.name, t.tenants.c.region).where(
                    t.tenants.c.id == principal.tenant_id
                )
            )
        )
        .mappings()
        .one()
    )
    login_name = await session.scalar(
        sa.select(t.users.c.login_name).where(t.users.c.id == principal.user_id)
    )
    return {
        "login_name": login_name,
        "tenant_name": tenant["name"],
        "region": tenant["region"],
        "allowed_regions": principal.allowed_regions,
        "user_id": principal.user_id,
        "member_id": principal.member_id,
        "tenant_id": principal.tenant_id,
        "clearance_level": principal.clearance_level,
        "revision": epoch,
        "demo_mode": bool(
            request.app.state.settings.demo_mode
            and not request.app.state.settings.is_production
            and request.app.state.settings.postgres_schema == "jwm_local"
        ),
    }


@router.get("/me/permissions", tags=["identity"])
async def my_permissions(
    ctx: Context,
    company_id: UUID | None = None,
    department_id: UUID | None = None,
    kb_id: UUID | None = None,
):
    session, principal = ctx
    scope = ResourceScope(company_id, department_id, kb_id)
    # Scope IDs are tenant-resolved. A department/KB must agree with supplied company.
    for value, table in [(department_id, t.departments), (kb_id, t.knowledge_bases)]:
        if value:
            resource = await org.get_row(session, table, value)
            if company_id and company_id != resource["company_id"]:
                raise SecurityError("NOT_FOUND", 404)
            company_id = resource["company_id"]
    if company_id:
        await org.get_row(session, t.companies, company_id)
    scope = ResourceScope(company_id, department_id, kb_id)
    permissions = [
        action
        for action in sorted(t.PERMISSIONS)
        if await session.scalar(sa.select(rbac(principal, action, scope)))
    ]
    return {"permissions": permissions, "scope": "requested", "document_acl_required": True}


@router.get("/companies", tags=["organization"])
async def companies(ctx: Context, limit: int = Query(50, ge=1, le=200), after: UUID | None = None):
    session, principal = ctx
    query = sa.select(t.companies).where(
        rbac(principal, "organization.read", ResourceScope(t.companies.c.id))
    )
    if after:
        query = query.where(t.companies.c.id > after)
    return (await session.execute(query.order_by(t.companies.c.id).limit(limit))).mappings().all()


@router.post("/companies", tags=["organization"])
async def company_create(payload: s.Company, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    return await org.create_node(session, principal, "companies", payload)


@router.post("/companies/{node_id}/move", tags=["organization"])
async def company_move(node_id: UUID, payload: s.Move, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    return await org.move_node(session, principal, "companies", node_id, payload.parent_id)


@router.get("/departments", tags=["organization"])
async def departments(
    ctx: Context,
    company_id: UUID | None = None,
    limit: int = Query(50, ge=1, le=200),
    after: UUID | None = None,
):
    session, principal = ctx
    query = sa.select(t.departments).where(
        rbac(
            principal,
            "organization.read",
            ResourceScope(t.departments.c.company_id, t.departments.c.id),
        )
    )
    if company_id:
        query = query.where(t.departments.c.company_id == company_id)
    if after:
        query = query.where(t.departments.c.id > after)
    return (await session.execute(query.order_by(t.departments.c.id).limit(limit))).mappings().all()


@router.post("/departments", tags=["organization"])
async def department_create(payload: s.Department, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    return await org.create_node(session, principal, "departments", payload)


@router.post("/departments/{node_id}/move", tags=["organization"])
async def department_move(node_id: UUID, payload: s.Move, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    return await org.move_node(session, principal, "departments", node_id, payload.parent_id)


@router.get("/positions", tags=["organization"])
async def positions(ctx: Context, limit: int = Query(50, ge=1, le=200), after: UUID | None = None):
    session, principal = ctx
    query = sa.select(t.positions).where(
        rbac(principal, "organization.read", ResourceScope(t.positions.c.company_id))
    )
    if after:
        query = query.where(t.positions.c.id > after)
    return (await session.execute(query.order_by(t.positions.c.id).limit(limit))).mappings().all()


@router.post("/positions", tags=["organization"])
async def position_create(payload: s.Position, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    return await org.create_node(session, principal, "positions", payload)


async def ensure_admin(session):
    count = await session.scalar(
        sa.select(sa.func.count())
        .select_from(
            t.role_bindings.join(t.roles, t.role_bindings.c.role_id == t.roles.c.id)
            .join(t.members, t.role_bindings.c.member_id == t.members.c.id)
            .join(t.users, t.members.c.user_id == t.users.c.id)
        )
        .where(
            t.roles.c.code == "tenant-admin",
            t.roles.c.system_managed,
            t.role_bindings.c.scope_type == "TENANT",
            t.members.c.status == "ACTIVE",
            t.users.c.status == "ACTIVE",
        )
    )
    if not count:
        raise SecurityError("LAST_ADMIN_REQUIRED", 409)


@router.get("/members", tags=["organization"])
async def members(ctx: Context, limit: int = Query(50, ge=1, le=200), after: UUID | None = None):
    session, principal = ctx
    await require(session, principal, "member.manage")
    query = (
        sa.select(t.members, t.users.c.login_name)
        .select_from(t.members.join(t.users, t.members.c.user_id == t.users.c.id))
        .where(t.members.c.deleted_at.is_(None))
    )
    if after:
        query = query.where(t.members.c.id > after)
    rows = (await session.execute(query.order_by(t.members.c.id).limit(limit))).mappings().all()
    assignments = (
        (
            await session.execute(
                sa.select(t.assignments)
                .where(t.assignments.c.member_id.in_([row["id"] for row in rows]))
                .order_by(t.assignments.c.is_primary.desc(), t.assignments.c.created_at)
            )
        )
        .mappings()
        .all()
    )
    primary = {}
    for assignment in assignments:
        primary.setdefault(assignment["member_id"], assignment)
    return [
        {
            **row,
            **{
                key: primary.get(row["id"], {}).get(key)
                for key in ("company_id", "department_id", "position_id")
            },
        }
        for row in rows
    ]


def member_attributes(principal, payload):
    if payload.clearance_level > principal.clearance_level or not set(
        payload.allowed_regions
    ).issubset(principal.allowed_regions):
        raise SecurityError(tenant_id=principal.tenant_id, actor_id=principal.member_id)


async def member_access(session, principal, member_id, payload, creating=False):
    if payload.department_id:
        await require(
            session,
            principal,
            "organization.manage",
            ResourceScope(payload.company_id, payload.department_id),
        )
        department = await org.get_row(session, t.departments, payload.department_id)
        if department["company_id"] != payload.company_id:
            raise SecurityError("INVALID_ASSIGNMENT", 422)
        if payload.position_id:
            position = await org.get_row(session, t.positions, payload.position_id)
            if position["company_id"] != payload.company_id:
                raise SecurityError("INVALID_ASSIGNMENT", 422)
        existing = await session.scalar(
            sa.select(t.assignments.c.id).where(
                t.assignments.c.member_id == member_id, t.assignments.c.is_primary.is_(True)
            )
        )
        values = dict(
            company_id=payload.company_id,
            department_id=payload.department_id,
            position_id=payload.position_id,
            is_primary=True,
        )
        if existing:
            await session.execute(
                t.assignments.update().where(t.assignments.c.id == existing).values(**values)
            )
        else:
            await session.execute(
                t.assignments.insert().values(
                    tenant_id=principal.tenant_id, member_id=member_id, **values
                )
            )
    role_ids = payload.role_ids
    if creating and role_ids is None:
        role_ids = [
            await session.scalar(sa.select(t.roles.c.id).where(t.roles.c.code == "employee"))
        ]
    if role_ids is not None:
        await require(session, principal, "role.manage")
        await session.execute(
            t.role_bindings.delete().where(
                t.role_bindings.c.member_id == member_id, t.role_bindings.c.scope_type == "TENANT"
            )
        )
        for role_id in set(role_ids):
            await org.get_row(session, t.roles, role_id)
            codes = (
                await session.scalars(
                    sa.select(t.role_permissions.c.permission_code).where(
                        t.role_permissions.c.role_id == role_id
                    )
                )
            ).all()
            for code in codes:
                await require(session, principal, code)
            await session.execute(
                t.role_bindings.insert().values(
                    tenant_id=principal.tenant_id,
                    member_id=member_id,
                    role_id=role_id,
                    scope_type="TENANT",
                )
            )


@router.post("/members", tags=["organization"])
async def member_create(payload: s.Member, revision: Revision, ctx: Context, request: Request):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    await require(session, principal, "member.manage")
    member_attributes(principal, payload)
    cfg = request.app.state.settings
    demo = cfg.demo_mode and not cfg.is_production and cfg.postgres_schema == "jwm_local"
    if len(payload.password.get_secret_value()) < 12 and not demo:
        raise SecurityError("PASSWORD_TOO_SHORT", 422)
    # Existing global identities are linked only through the offline provisioning CLI,
    # never by resetting someone else's password from a tenant admin endpoint.
    user_id, member_id = uuid4(), uuid4()
    encoded = await run_in_threadpool(hasher.hash, payload.password.get_secret_value())
    await session.execute(
        t.users.insert().values(id=user_id, login_name=payload.login_name, password_hash=encoded)
    )
    await session.execute(
        t.members.insert().values(
            id=member_id,
            tenant_id=principal.tenant_id,
            user_id=user_id,
            clearance_level=payload.clearance_level,
            allowed_regions=payload.allowed_regions,
        )
    )
    await member_access(session, principal, member_id, payload, creating=True)
    return await org.changed(session, principal, "member.create", "member", member_id)


@router.put("/members/{member_id}", tags=["organization"])
async def member_update(member_id: UUID, payload: s.MemberUpdate, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    await require(session, principal, "member.manage")
    member_attributes(principal, payload)
    member = await org.get_row(session, t.members, member_id)
    if member["deleted_at"]:
        raise SecurityError("NOT_FOUND", 404)
    await session.execute(
        t.members.update()
        .where(t.members.c.id == member_id)
        .values(
            **payload.model_dump(
                exclude={"company_id", "department_id", "position_id", "role_ids"}
            ),
            updated_at=await tenant_now(session),
        )
    )
    if payload.status == "DISABLED":
        await session.execute(
            t.sessions.update()
            .where(t.sessions.c.member_id == member_id)
            .values(revoked_at=await tenant_now(session))
        )
    await member_access(session, principal, member_id, payload)
    await ensure_admin(session)
    return await org.changed(session, principal, "member.update", "member", member_id)


@router.get("/assignments", tags=["organization"])
async def assignments(
    ctx: Context, limit: int = Query(50, ge=1, le=200), after: UUID | None = None
):
    session, principal = ctx
    query = sa.select(t.assignments).where(
        rbac(
            principal,
            "organization.read",
            ResourceScope(t.assignments.c.company_id, t.assignments.c.department_id),
        )
    )
    if after:
        query = query.where(t.assignments.c.id > after)
    return (await session.execute(query.order_by(t.assignments.c.id).limit(limit))).mappings().all()


@router.post("/assignments", tags=["organization"])
async def assignment_create(payload: s.Assignment, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    await require(
        session,
        principal,
        "organization.manage",
        ResourceScope(payload.company_id, payload.department_id),
    )
    await org.get_row(session, t.members, payload.member_id)
    department = await org.get_row(session, t.departments, payload.department_id)
    if department["company_id"] != payload.company_id:
        raise SecurityError("INVALID_ASSIGNMENT", 409)
    if payload.position_id:
        position = await org.get_row(session, t.positions, payload.position_id)
        if position["company_id"] != payload.company_id:
            raise SecurityError("INVALID_ASSIGNMENT", 409)
    row_id = uuid4()
    await session.execute(
        t.assignments.insert().values(
            id=row_id, tenant_id=principal.tenant_id, **payload.model_dump()
        )
    )
    return await org.changed(session, principal, "assignment.create", "assignment", row_id)


@router.delete("/assignments/{assignment_id}", tags=["organization"])
async def assignment_delete(assignment_id: UUID, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    row = await org.get_row(session, t.assignments, assignment_id)
    await require(
        session,
        principal,
        "organization.manage",
        ResourceScope(row["company_id"], row["department_id"]),
    )
    await session.execute(t.assignments.delete().where(t.assignments.c.id == assignment_id))
    return await org.changed(session, principal, "assignment.delete", "assignment", assignment_id)


@router.get("/roles", tags=["authorization"])
async def roles(ctx: Context, limit: int = Query(50, ge=1, le=200), after: UUID | None = None):
    session, principal = ctx
    await require(session, principal, "role.manage")
    query = sa.select(t.roles)
    if after:
        query = query.where(t.roles.c.id > after)
    return (await session.execute(query.order_by(t.roles.c.id).limit(limit))).mappings().all()


@router.post("/roles", tags=["authorization"])
async def role_create(payload: s.Role, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    await require(session, principal, "role.manage")
    if not set(payload.permissions).issubset(t.PERMISSIONS):
        raise SecurityError("INVALID_PERMISSION", 422)
    for permission in payload.permissions:
        await require(session, principal, permission)
    row_id = uuid4()
    await session.execute(
        t.roles.insert().values(
            id=row_id, tenant_id=principal.tenant_id, code=payload.code, name=payload.name
        )
    )
    if payload.permissions:
        await session.execute(
            t.role_permissions.insert(),
            [
                {"tenant_id": principal.tenant_id, "role_id": row_id, "permission_code": code}
                for code in set(payload.permissions)
            ],
        )
    return await org.changed(session, principal, "role.create", "role", row_id)


@router.get("/role-bindings", tags=["authorization"])
async def role_bindings(
    ctx: Context, limit: int = Query(50, ge=1, le=200), after: UUID | None = None
):
    session, principal = ctx
    await require(session, principal, "role.manage")
    query = sa.select(t.role_bindings)
    if after:
        query = query.where(t.role_bindings.c.id > after)
    return (
        (await session.execute(query.order_by(t.role_bindings.c.id).limit(limit))).mappings().all()
    )


@router.post("/role-bindings", tags=["authorization"])
async def binding_create(payload: s.Binding, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    return await org.bind_role(session, principal, payload)


@router.delete("/role-bindings/{binding_id}", tags=["authorization"])
async def binding_delete(binding_id: UUID, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    await require(session, principal, "role.manage")
    await org.get_row(session, t.role_bindings, binding_id)
    await session.execute(t.role_bindings.delete().where(t.role_bindings.c.id == binding_id))
    await ensure_admin(session)
    return await org.changed(session, principal, "role.unbind", "role_binding", binding_id)


@router.post("/knowledge-bases", tags=["authorization"])
async def kb_create(payload: s.KnowledgeBase, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    await require(session, principal, "kb.manage", ResourceScope(payload.company_id))
    await org.get_row(session, t.companies, payload.company_id)
    if payload.access_department_id:
        department = await org.get_row(session, t.departments, payload.access_department_id)
        if department["company_id"] != payload.company_id:
            raise SecurityError("INVALID_DEPARTMENT", 422)
    if (
        payload.region not in principal.allowed_regions
        or payload.classification_floor > principal.clearance_level
    ):
        raise SecurityError(tenant_id=principal.tenant_id, actor_id=principal.member_id)
    row_id = uuid4()
    await session.execute(
        t.knowledge_bases.insert().values(
            id=row_id,
            tenant_id=principal.tenant_id,
            owner_member_id=principal.member_id,
            **payload.model_dump(),
        )
    )
    await session.execute(
        t.kb_grants.insert().values(
            tenant_id=principal.tenant_id,
            kb_id=row_id,
            member_id=principal.member_id,
            effect="ALLOW",
            action="kb.read",
        )
    )
    return await org.changed(session, principal, "kb.create", "knowledge_base", row_id)


@router.post("/knowledge-bases/{kb_id}/grants", tags=["authorization"])
async def kb_grant(kb_id: UUID, payload: s.Grant, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    kb = await org.get_row(session, t.knowledge_bases, kb_id)
    await require(session, principal, "policy.manage", ResourceScope(kb["company_id"], kb_id=kb_id))
    if payload.action != "kb.read":
        raise SecurityError("INVALID_PERMISSION", 422)
    await org.validate_grant_subject(session, payload)
    row_id = uuid4()
    await session.execute(
        t.kb_grants.insert().values(
            id=row_id, tenant_id=principal.tenant_id, kb_id=kb_id, **payload.model_dump()
        )
    )
    return await org.changed(session, principal, "acl.create", "kb_grant", row_id)


@router.delete("/knowledge-bases/{kb_id}/grants/{grant_id}", tags=["authorization"])
async def kb_grant_delete(kb_id: UUID, grant_id: UUID, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    kb = await org.get_row(session, t.knowledge_bases, kb_id)
    await require(session, principal, "policy.manage", ResourceScope(kb["company_id"], kb_id=kb_id))
    grant = await org.get_row(session, t.kb_grants, grant_id)
    if grant["kb_id"] != kb_id:
        raise SecurityError("NOT_FOUND", 404)
    await session.execute(t.kb_grants.delete().where(t.kb_grants.c.id == grant_id))
    return await org.changed(session, principal, "acl.delete", "kb_grant", grant_id)


@router.post("/authorization/check", tags=["authorization"])
async def check(payload: s.Check, ctx: Context):
    session, principal = ctx
    row = (
        await session.execute(
            document_query(principal, payload.action)
            .where(t.documents.c.id == payload.document_id)
            .limit(1)
        )
    ).first()
    await record(
        session,
        principal.tenant_id,
        principal.member_id,
        "authorization.check",
        "document",
        payload.document_id,
        outcome="SUCCESS" if row else "DENIED",
    )
    # No reason/title/metadata is returned for a denied or nonexistent resource.
    return {"allowed": row is not None}


@router.put("/companies/{node_id}", tags=["organization"])
async def company_update(node_id: UUID, payload: s.Company, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    return await org.update_node(session, principal, "companies", node_id, payload)


@router.put("/departments/{node_id}", tags=["organization"])
async def department_update(node_id: UUID, payload: s.Department, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    return await org.update_node(session, principal, "departments", node_id, payload)


@router.put("/positions/{node_id}", tags=["organization"])
async def position_update(node_id: UUID, payload: s.Position, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    return await org.update_node(session, principal, "positions", node_id, payload)


@router.get("/knowledge-bases", tags=["authorization"])
async def knowledge_bases(
    ctx: Context, limit: int = Query(50, ge=1, le=200), after: UUID | None = None
):
    session, principal = ctx
    kb = t.knowledge_bases
    scope = ResourceScope(kb.c.company_id, kb_id=kb.c.id)
    query = sa.select(kb).where(
        kb.c.deleted_at.is_(None),
        kb.c.region.in_(principal.allowed_regions),
        kb.c.classification_floor <= principal.clearance_level,
        sa.or_(
            rbac(principal, "kb.manage", scope),
            sa.and_(rbac(principal, "kb.read", scope), kb_gate(principal)),
        ),
    )
    if after:
        query = query.where(kb.c.id > after)
    return (await session.execute(query.order_by(kb.c.id).limit(limit))).mappings().all()


@router.delete("/companies/{node_id}", tags=["organization"])
async def company_delete(node_id: UUID, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    return await org.delete_node(session, principal, "companies", node_id)


@router.delete("/departments/{node_id}", tags=["organization"])
async def department_delete(node_id: UUID, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    return await org.delete_node(session, principal, "departments", node_id)


@router.delete("/positions/{node_id}", tags=["organization"])
async def position_delete(node_id: UUID, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    return await org.delete_node(session, principal, "positions", node_id)


@router.put("/roles/{role_id}", tags=["authorization"])
async def role_update(role_id: UUID, payload: s.Role, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    await require(session, principal, "role.manage")
    role = await org.get_row(session, t.roles, role_id)
    if role["system_managed"]:
        raise SecurityError("SYSTEM_ROLE_IMMUTABLE", 409)
    if not set(payload.permissions).issubset(t.PERMISSIONS):
        raise SecurityError("INVALID_PERMISSION", 422)
    for permission in payload.permissions:
        await require(session, principal, permission)
    await session.execute(
        t.roles.update()
        .where(t.roles.c.id == role_id)
        .values(code=payload.code, name=payload.name, updated_at=await tenant_now(session))
    )
    await session.execute(
        t.role_permissions.delete().where(t.role_permissions.c.role_id == role_id)
    )
    if payload.permissions:
        await session.execute(
            t.role_permissions.insert(),
            [
                {"tenant_id": principal.tenant_id, "role_id": role_id, "permission_code": code}
                for code in set(payload.permissions)
            ],
        )
    return await org.changed(session, principal, "role.update", "role", role_id)


@router.delete("/roles/{role_id}", tags=["authorization"])
async def role_delete(role_id: UUID, revision: Revision, ctx: Context):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    await require(session, principal, "role.manage")
    role = await org.get_row(session, t.roles, role_id)
    if role["system_managed"]:
        raise SecurityError("SYSTEM_ROLE_IMMUTABLE", 409)
    if await session.scalar(
        sa.select(t.role_bindings.c.id).where(t.role_bindings.c.role_id == role_id).limit(1)
    ):
        raise SecurityError("ROLE_IN_USE", 409)
    await session.execute(
        t.role_permissions.delete().where(t.role_permissions.c.role_id == role_id)
    )
    await session.execute(t.roles.delete().where(t.roles.c.id == role_id))
    return await org.changed(session, principal, "role.delete", "role", role_id)


@router.put("/versions/{version_id}/access", tags=["authorization"])
async def version_access(
    version_id: UUID, payload: s.VersionAccess, revision: Revision, ctx: Context
):
    session, principal = ctx
    principal = await org.mutation(session, principal, revision)
    version = await org.get_row(session, t.versions, version_id)
    document = await org.get_row(session, t.documents, version["document_id"])
    kb = await org.get_row(session, t.knowledge_bases, document["kb_id"])
    scope = ResourceScope(document["owning_company_id"], document["owning_department_id"], kb["id"])
    await require(session, principal, "policy.manage", scope)
    if version["review_status"] != "DRAFT":
        raise SecurityError("VERSION_ACCESS_FROZEN", 409)
    if payload.access_department_id:
        department = await org.get_row(session, t.departments, payload.access_department_id)
        if department["company_id"] != document["owning_company_id"]:
            raise SecurityError("INVALID_DEPARTMENT", 422)
    if payload.visibility == "DEPARTMENT" and not (
        payload.access_department_id or document["owning_department_id"]
    ):
        raise SecurityError("DEPARTMENT_REQUIRED", 422)
    if (
        payload.classification > principal.clearance_level
        or payload.classification < kb["classification_floor"]
        or kb["region"] not in principal.allowed_regions
    ):
        raise SecurityError(tenant_id=principal.tenant_id, actor_id=principal.member_id)
    for company_id in payload.abac_rules.allowed_company_ids:
        await org.get_row(session, t.companies, company_id)
    for position_id in payload.abac_rules.required_position_ids:
        await org.get_row(session, t.positions, position_id)
    await session.execute(
        t.version_grants.delete().where(t.version_grants.c.version_id == version_id)
    )
    for grant in payload.grants:
        if grant.action not in {
            "document.read",
            "document.metadata",
            "document.download",
            "document.preview",
            "document.history.read",
        }:
            raise SecurityError("INVALID_PERMISSION", 422)
        if (
            payload.visibility == "PRIVATE"
            and grant.effect == "ALLOW"
            and (grant.member_id != document["owner_member_id"])
        ):
            raise SecurityError("PRIVATE_OWNER_ONLY", 422)
        await org.validate_grant_subject(session, grant)
        await session.execute(
            t.version_grants.insert().values(
                tenant_id=principal.tenant_id, version_id=version_id, **grant.model_dump()
            )
        )
    await session.execute(
        t.versions.update()
        .where(t.versions.c.id == version_id)
        .values(
            classification=payload.classification,
            access_department_id=payload.access_department_id,
            visibility=payload.visibility,
            external_processing_allowed=payload.external_processing_allowed,
            include_descendants=payload.include_descendants,
            abac_rules=payload.abac_rules.model_dump(mode="json"),
            updated_at=await tenant_now(session),
        )
    )
    await session.execute(
        t.documents.update()
        .where(t.documents.c.id == document["id"])
        .values(policy_revision=t.documents.c.policy_revision + 1)
    )
    return await org.changed(session, principal, "version.access.update", "version", version_id)


@router.get("/audit/events", tags=["audit"])
async def audit_events(
    ctx: Context,
    limit: int = Query(50, ge=1, le=200),
    after: UUID | None = None,
    action: str | None = Query(None, max_length=100),
    actor_id: UUID | None = None,
    trace_id: str | None = Query(None, max_length=200),
    since: datetime | None = None,
    until: datetime | None = None,
):
    session, principal = ctx
    await require(session, principal, "audit.read")
    query = sa.select(t.audit_events)
    for value, column in (
        (action, t.audit_events.c.action),
        (actor_id, t.audit_events.c.actor_id),
        (trace_id, t.audit_events.c.trace_id),
    ):
        if value is not None:
            query = query.where(column == value)
    for value, lower in ((since, True), (until, False)):
        if value is not None:
            if value.utcoffset() is None:
                raise SecurityError("TIMEZONE_REQUIRED", 422)
            query = query.where(
                t.audit_events.c.created_at >= value
                if lower
                else t.audit_events.c.created_at < value
            )
    if after:
        cursor = await org.get_row(session, t.audit_events, after)
        query = query.where(
            sa.tuple_(t.audit_events.c.created_at, t.audit_events.c.id)
            < sa.tuple_(cursor["created_at"], cursor["id"])
        )
    return (
        (
            await session.execute(
                query.order_by(
                    t.audit_events.c.created_at.desc(), t.audit_events.c.id.desc()
                ).limit(limit)
            )
        )
        .mappings()
        .all()
    )
