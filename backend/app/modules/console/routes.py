"""Read models and guarded editing for the management console; no separate auth path."""

import json
from typing import Literal
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import Field

from app.api import Context, Revision, ensure_admin, get_database
from app.core.config import PROJECT_ROOT
from app.core.errors import SecurityError
from app.infrastructure import tables as t
from app.infrastructure.database import tenant_now
from app.modules.authorization.policy import (
    ResourceScope,
    active_assignment,
    document_query,
    kb_gate,
    rbac,
    require,
)
from app.modules.console.monitoring import Monitor, http_link, safe_url
from app.modules.knowledge.routes import document_access
from app.modules.knowledge.schemas import UploadMetadata
from app.modules.organization.schemas import Assignment, Input
from app.modules.organization.service import changed, get_row, mutation
from app.modules.retrieval.routes import Auth

router = APIRouter(prefix="/api/v1", tags=["console"])


@router.get("/demo/accounts")
async def demo_accounts(request: Request):
    cfg = request.app.state.settings
    if cfg.is_production or not cfg.demo_mode or cfg.postgres_schema != "jwm_local":
        raise SecurityError("NOT_FOUND", 404)
    path = PROJECT_ROOT / "runtime/demo-accounts.json"
    if not path.exists():
        raise SecurityError("NOT_FOUND", 404)
    return JSONResponse(
        json.loads(path.read_text(encoding="utf-8")), headers={"Cache-Control": "no-store"}
    )


class LibraryUpdate(Input):
    name: str = Field(min_length=1, max_length=200)
    classification_floor: int = Field(ge=0, le=3)
    status: Literal["ACTIVE", "ARCHIVED"] = "ACTIVE"
    visibility: Literal["LEGACY", "TENANT", "COMPANY", "DEPARTMENT"] | None = None
    access_department_id: UUID | None = None
    include_descendants: bool | None = None


@router.put("/knowledge-bases/{kb_id}")
async def update_library(kb_id: UUID, payload: LibraryUpdate, ctx: Context, revision: Revision):
    session, principal = ctx
    principal = await mutation(session, principal, revision)
    kb = await get_row(session, t.knowledge_bases, kb_id)
    if kb["deleted_at"]:
        raise SecurityError("NOT_FOUND", 404)
    await require(session, principal, "kb.manage", ResourceScope(kb["company_id"], kb_id=kb_id))
    if payload.classification_floor > principal.clearance_level:
        raise SecurityError("CLASSIFICATION_NOT_ALLOWED", 403)
    data = payload.model_dump(exclude_unset=True)
    visibility = data.get("visibility") or kb["visibility"]
    department_id = data.get("access_department_id", kb["access_department_id"])
    if visibility == "DEPARTMENT":
        if department_id is None:
            raise SecurityError("DEPARTMENT_REQUIRED", 422)
        department = await get_row(session, t.departments, department_id)
        if department["company_id"] != kb["company_id"]:
            raise SecurityError("INVALID_DEPARTMENT", 422)
    else:
        data["access_department_id"] = None
        data["include_descendants"] = False
    await session.execute(
        t.knowledge_bases.update().where(t.knowledge_bases.c.id == kb_id).values(**data)
    )
    return await changed(session, principal, "kb.update", "knowledge_base", kb_id)


@router.delete("/knowledge-bases/{kb_id}")
async def delete_library(kb_id: UUID, ctx: Context, revision: Revision):
    session, principal = ctx
    principal = await mutation(session, principal, revision)
    kb = await get_row(session, t.knowledge_bases, kb_id)
    await require(session, principal, "kb.manage", ResourceScope(kb["company_id"], kb_id=kb_id))
    await session.execute(
        t.knowledge_bases.update()
        .where(t.knowledge_bases.c.id == kb_id)
        .values(deleted_at=await tenant_now(session), status="ARCHIVED")
    )
    await session.execute(
        t.documents.update()
        .where(t.documents.c.kb_id == kb_id)
        .values(current_version_id=None, policy_revision=t.documents.c.policy_revision + 1)
    )
    return await changed(session, principal, "kb.delete", "knowledge_base", kb_id)


@router.delete("/members/{member_id}")
async def delete_member(member_id: UUID, ctx: Context, revision: Revision):
    session, principal = ctx
    principal = await mutation(session, principal, revision)
    await require(session, principal, "member.manage")
    if member_id == principal.member_id:
        raise SecurityError("CANNOT_DELETE_SELF", 409)
    await get_row(session, t.members, member_id)
    await session.execute(
        t.members.update()
        .where(t.members.c.id == member_id)
        .values(status="DISABLED", deleted_at=await tenant_now(session))
    )
    await ensure_admin(session)
    await session.execute(
        t.sessions.update()
        .where(t.sessions.c.member_id == member_id)
        .values(revoked_at=await tenant_now(session))
    )
    await session.execute(t.assignments.delete().where(t.assignments.c.member_id == member_id))
    await session.execute(t.role_bindings.delete().where(t.role_bindings.c.member_id == member_id))
    return await changed(session, principal, "member.delete", "member", member_id)


@router.put("/assignments/{assignment_id}")
async def update_assignment(
    assignment_id: UUID, payload: "Assignment", ctx: Context, revision: Revision
):
    session, principal = ctx
    principal = await mutation(session, principal, revision)
    old = await get_row(session, t.assignments, assignment_id)
    await require(
        session,
        principal,
        "organization.manage",
        ResourceScope(old["company_id"], old["department_id"]),
    )
    await require(
        session,
        principal,
        "organization.manage",
        ResourceScope(payload.company_id, payload.department_id),
    )
    if payload.member_id != old["member_id"]:
        raise SecurityError("MEMBER_IMMUTABLE", 422)
    await get_row(session, t.departments, payload.department_id)
    await session.execute(
        t.assignments.update()
        .where(t.assignments.c.id == assignment_id)
        .values(**payload.model_dump())
    )
    return await changed(session, principal, "assignment.update", "assignment", assignment_id)


@router.get("/knowledge-bases/{kb_id}/upload-options")
async def upload_options(kb_id: UUID, ctx: Context):
    session, principal = ctx
    kb = await get_row(session, t.knowledge_bases, kb_id)
    await require(
        session, principal, "document.upload", ResourceScope(kb["company_id"], kb_id=kb_id)
    )
    if not await session.scalar(
        sa.select(kb_gate(principal)).where(t.knowledge_bases.c.id == kb_id)
    ):
        raise SecurityError("NOT_FOUND", 404)
    # Minimal share-target directory, not organization management access.
    companies = (
        (
            await session.execute(
                sa.select(t.companies.c.id, t.companies.c.name).where(
                    t.companies.c.data_region == kb["region"],
                    sa.or_(
                        active_assignment(
                            principal, t.assignments.c.company_id == t.companies.c.id
                        ),
                        rbac(principal, "kb.manage", ResourceScope(t.companies.c.id, kb_id=kb_id)),
                    ),
                )
            )
        )
        .mappings()
        .all()
    )
    departments = (
        (
            await session.execute(
                sa.select(
                    t.departments.c.id,
                    t.departments.c.name,
                    t.departments.c.company_id,
                    t.departments.c.parent_id,
                ).where(t.departments.c.company_id.in_([company["id"] for company in companies]))
            )
        )
        .mappings()
        .all()
    )
    return {"companies": companies, "departments": departments}


@router.get("/archives")
async def archives(ctx: Context, limit: int = Query(50, ge=1, le=200), after: UUID | None = None):
    session, principal = ctx
    d, v, kb = t.documents, t.versions, t.knowledge_bases
    authorized = (
        document_query(principal, "document.history.read").with_only_columns(v.c.id).correlate(None)
    )
    query = (
        sa.select(
            v.c.id,
            v.c.version_no,
            v.c.filename,
            v.c.created_at,
            v.c.classification,
            v.c.visibility,
            d.c.id.label("document_id"),
            d.c.title,
            kb.c.name.label("kb_name"),
            kb.c.id.label("kb_id"),
        )
        .select_from(d.join(v, v.c.document_id == d.c.id).join(kb, kb.c.id == d.c.kb_id))
        .where(
            d.c.deleted_at.is_(None),
            kb_gate(principal),
            v.c.id.is_distinct_from(d.c.current_version_id),
            v.c.classification <= principal.clearance_level,
            sa.exists(sa.select(1).where(t.publication_events.c.to_version_id == v.c.id)),
            sa.or_(v.c.id.in_(authorized), d.c.owner_member_id == principal.member_id),
        )
    )
    if after:
        query = query.where(v.c.id > after)
    return (await session.execute(query.order_by(v.c.id).limit(limit))).mappings().all()


@router.get("/dashboard")
async def dashboard(ctx: Context):
    session, principal = ctx
    kb, d, v = t.knowledge_bases, t.documents, t.versions
    libraries = sa.select(kb.c.id).where(
        kb.c.deleted_at.is_(None),
        kb.c.classification_floor <= principal.clearance_level,
        kb.c.region.in_(principal.allowed_regions),
        sa.or_(
            sa.and_(
                rbac(principal, "kb.read", ResourceScope(kb.c.company_id, kb_id=kb.c.id)),
                kb_gate(principal),
            ),
            rbac(principal, "kb.manage", ResourceScope(kb.c.company_id, kb_id=kb.c.id)),
        ),
    )
    own = (
        sa.select(v.c.id)
        .join(d, d.c.id == v.c.document_id)
        .where(
            d.c.owner_member_id == principal.member_id,
            d.c.deleted_at.is_(None),
            d.c.kb_id.in_(libraries),
            v.c.classification <= principal.clearance_level,
        )
    )
    readable = document_query(principal).with_only_columns(d.c.id).distinct().subquery()

    async def count(query):
        return await session.scalar(sa.select(sa.func.count()).select_from(query.subquery()))

    pending = (
        sa.select(v.c.id)
        .join(d, d.c.id == v.c.document_id)
        .join(kb, kb.c.id == d.c.kb_id)
        .where(
            v.c.review_status == "SUBMITTED",
            d.c.deleted_at.is_(None),
            kb_gate(principal),
            v.c.classification <= principal.clearance_level,
            d.c.owner_member_id != principal.member_id,
            rbac(
                principal,
                "document.approve",
                ResourceScope(d.c.owning_company_id, d.c.owning_department_id, d.c.kb_id),
            ),
        )
    )
    return {
        "libraries": await count(libraries),
        "readable_documents": await session.scalar(
            sa.select(sa.func.count()).select_from(readable)
        ),
        "my_uploads": await count(own),
        "my_drafts": await count(own.where(v.c.review_status == "DRAFT")),
        "my_submitted": await count(own.where(v.c.review_status == "SUBMITTED")),
        "pending_reviews": await count(pending),
    }


@router.get("/operations")
async def operations(request: Request, response: Response, identity: Auth):
    response.headers["Cache-Control"] = "no-store"
    _, principal = identity
    # Release the tenant transaction before network checks; cached metrics never bypass auth.
    async with get_database(request).transaction(principal.tenant_id) as session:
        await require(session, principal, "system.manage")
        jobs = [
            dict(row)
            for row in (
                await session.execute(
                    sa.select(t.jobs.c.status, sa.func.count().label("count")).group_by(
                        t.jobs.c.status
                    )
                )
            )
            .mappings()
            .all()
        ]
        last_update = await session.scalar(sa.select(sa.func.max(t.jobs.c.updated_at)))
    settings = request.app.state.settings
    if not hasattr(request.app.state, "operations_monitor"):
        request.app.state.operations_monitor = Monitor(settings)
    snapshot = await request.app.state.operations_monitor.snapshot()
    services = [
        {
            "key": "postgres",
            "name": "PostgreSQL",
            "required": True,
            "status": "up",
            "endpoint": safe_url(f"{settings.postgres_host}:{settings.postgres_port}", "tcp"),
            "admin_url": http_link(settings.postgres_admin_url),
            "latency_ms": None,
            "detail": "本次请求已完成身份、权限及租户任务查询（真实数据库连接）",
        },
        *snapshot["services"],
    ]
    required = [row for row in services if row["required"]]
    return {
        **snapshot,
        "services": services,
        "summary": {
            "available": sum(row["status"] == "up" for row in required),
            "required": len(required),
        },
        "database_ready": request.app.state.database_ready,
        "storage_enabled": settings.storage_enabled,
        "external_processing_enabled": settings.external_processing_enabled,
        "service_version": request.app.version,
        "jobs": jobs,
        "last_job_update": last_update,
    }


@router.get("/me/navigation")
async def navigation(ctx: Context):
    session, principal = ctx
    b, rp = t.role_bindings, t.role_permissions
    codes = (
        (
            await session.execute(
                sa.select(rp.c.permission_code)
                .select_from(
                    b.join(
                        rp, sa.and_(b.c.tenant_id == rp.c.tenant_id, b.c.role_id == rp.c.role_id)
                    )
                )
                .where(b.c.member_id == principal.member_id)
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    assignments = (
        (
            await session.execute(
                sa.select(t.assignments).where(t.assignments.c.member_id == principal.member_id)
            )
        )
        .mappings()
        .all()
    )
    # Menu hints only. A resource-scoped permission check is still required for writes.
    return {"permissions": sorted(codes), "assignments": assignments}


@router.get("/permissions")
async def permissions(ctx: Context):
    session, principal = ctx
    await require(session, principal, "role.manage")
    return sorted(t.PERMISSIONS)


@router.get("/members/{member_id}")
async def member_detail(member_id: UUID, ctx: Context):
    session, principal = ctx
    await require(session, principal, "member.manage")
    row = await get_row(session, t.members, member_id)
    if row["deleted_at"]:
        raise SecurityError("NOT_FOUND", 404)
    login = await session.scalar(
        sa.select(t.users.c.login_name).where(t.users.c.id == row["user_id"])
    )
    assignment = (
        (
            await session.execute(
                sa.select(t.assignments)
                .where(t.assignments.c.member_id == member_id)
                .order_by(t.assignments.c.is_primary.desc(), t.assignments.c.created_at)
                .limit(1)
            )
        )
        .mappings()
        .first()
    )
    roles = (
        await session.scalars(
            sa.select(t.role_bindings.c.role_id).where(
                t.role_bindings.c.member_id == member_id, t.role_bindings.c.scope_type == "TENANT"
            )
        )
    ).all()
    return {
        **row,
        "login_name": login,
        "role_ids": list(set(roles)),
        **{
            key: assignment[key] if assignment else None
            for key in ("company_id", "department_id", "position_id")
        },
    }


@router.get("/roles/{role_id}")
async def role_detail(role_id: UUID, ctx: Context):
    session, principal = ctx
    await require(session, principal, "role.manage")
    row = await get_row(session, t.roles, role_id)
    codes = (
        (
            await session.execute(
                sa.select(t.role_permissions.c.permission_code).where(
                    t.role_permissions.c.role_id == role_id
                )
            )
        )
        .scalars()
        .all()
    )
    return {**row, "permissions": sorted(codes)}


@router.get("/knowledge-bases/{kb_id}/grants")
async def kb_grants(kb_id: UUID, ctx: Context):
    session, principal = ctx
    kb = await get_row(session, t.knowledge_bases, kb_id)
    await require(session, principal, "policy.manage", ResourceScope(kb["company_id"], kb_id=kb_id))
    return (
        (
            await session.execute(
                sa.select(t.kb_grants)
                .where(t.kb_grants.c.kb_id == kb_id)
                .order_by(t.kb_grants.c.id)
                .limit(200)
            )
        )
        .mappings()
        .all()
    )


@router.get("/versions/{version_id}/access")
async def access_detail(version_id: UUID, ctx: Context):
    session, principal = ctx
    version = await get_row(session, t.versions, version_id)
    document = await get_row(session, t.documents, version["document_id"])
    kb = await get_row(session, t.knowledge_bases, document["kb_id"])
    await require(
        session,
        principal,
        "policy.manage",
        ResourceScope(document["owning_company_id"], document["owning_department_id"], kb["id"]),
    )
    if version["classification"] > principal.clearance_level or kb["region"] not in (
        principal.allowed_regions
    ):
        raise SecurityError("NOT_FOUND", 404)
    keys = (
        "classification",
        "visibility",
        "include_descendants",
        "abac_rules",
        "external_processing_allowed",
        "access_department_id",
    )
    grants = (
        (
            await session.execute(
                sa.select(t.version_grants).where(t.version_grants.c.version_id == version_id)
            )
        )
        .mappings()
        .all()
    )
    grant_keys = (
        "action",
        "effect",
        "member_id",
        "company_id",
        "department_id",
        "position_id",
        "role_id",
        "include_descendants",
    )
    return {
        **{key: version[key] for key in keys},
        "grants": [{key: grant[key] for key in grant_keys} for grant in grants],
        "frozen": version["review_status"] != "DRAFT",
    }


@router.patch("/versions/{version_id}/metadata")
async def draft_metadata(
    version_id: UUID, payload: UploadMetadata, ctx: Context, revision: Revision
):
    session, principal = ctx
    principal = await mutation(session, principal, revision)
    version = await get_row(session, t.versions, version_id)
    document, _ = await document_access(session, principal, version["document_id"])
    scope = ResourceScope(
        document["owning_company_id"], document["owning_department_id"], document["kb_id"]
    )
    # Ownership allows metadata editing, while ACL changes retain policy.manage.
    if document["owner_member_id"] != principal.member_id:
        await require(session, principal, "policy.manage", scope)
    await require(session, principal, "document.upload", scope)
    if version["review_status"] != "DRAFT":
        raise SecurityError("VERSION_ACCESS_FROZEN", 409)
    if (
        payload.owning_company_id != document["owning_company_id"]
        or payload.owning_department_id != document["owning_department_id"]
    ):
        raise SecurityError("OWNERSHIP_IMMUTABLE", 422)
    kb = await get_row(session, t.knowledge_bases, document["kb_id"])
    if not kb["classification_floor"] <= payload.classification <= principal.clearance_level:
        raise SecurityError("CLASSIFICATION_NOT_ALLOWED", 403)
    # Title is document-wide; only creation/new-version upload sets it.
    if payload.title != document["title"]:
        raise SecurityError("TITLE_IMMUTABLE", 422)
    if payload.access_department_id:
        target = await get_row(session, t.departments, payload.access_department_id)
        if target["company_id"] != document["owning_company_id"]:
            raise SecurityError("INVALID_DEPARTMENT", 422)
    await session.execute(
        t.versions.update()
        .where(t.versions.c.id == version_id)
        .values(
            **payload.model_dump(exclude={"title", "owning_company_id", "owning_department_id"})
        )
    )
    await session.execute(
        t.documents.update()
        .where(t.documents.c.id == document["id"])
        .values(policy_revision=t.documents.c.policy_revision + 1)
    )
    return await changed(session, principal, "version.metadata.update", "version", version_id)


@router.get("/versions/{version_id}/jobs")
async def version_jobs(version_id: UUID, ctx: Context):
    session, principal = ctx
    version = await get_row(session, t.versions, version_id)
    _, management = await document_access(session, principal, version["document_id"])
    if not management or version["classification"] > principal.clearance_level:
        raise SecurityError("NOT_FOUND", 404)
    rows = (
        (
            await session.execute(
                sa.select(t.jobs)
                .join(t.ingestion_runs, t.jobs.c.run_id == t.ingestion_runs.c.id)
                .where(t.ingestion_runs.c.version_id == version_id)
                .order_by(t.jobs.c.created_at.desc())
                .limit(20)
            )
        )
        .mappings()
        .all()
    )
    keys = ("id", "status", "attempts", "error_code", "created_at", "updated_at")
    return [{key: row[key] for key in keys if key in row} for row in rows]


@router.get("/query-runs")
async def query_runs(ctx: Context, limit: int = Query(50, ge=1, le=200), after: UUID | None = None):
    session, principal = ctx
    await require(session, principal, "audit.read")
    table = t.query_runs
    query = sa.select(
        *(
            table.c[key]
            for key in (
                "id",
                "actor_id",
                "trace_id",
                "status",
                "error_code",
                "created_at",
                "finished_at",
            )
        )
    )
    if after:
        cursor = await get_row(session, table, after)
        query = query.where(
            sa.tuple_(table.c.created_at, table.c.id)
            < sa.tuple_(cursor["created_at"], cursor["id"])
        )
    return (
        (
            await session.execute(
                query.order_by(table.c.created_at.desc(), table.c.id.desc()).limit(limit)
            )
        )
        .mappings()
        .all()
    )


@router.get("/model-capabilities")
async def model_capabilities(request: Request, ctx: Context):
    _, _principal = ctx
    settings = request.app.state.settings
    return {
        "external_processing_enabled": settings.external_processing_enabled,
        "rerank_configured": bool(settings.rerank_model and settings.dashscope_api_key),
        "generation_configured": bool(settings.deepseek_model and settings.deepseek_api_key),
    }
