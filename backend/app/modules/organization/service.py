from uuid import UUID, uuid4

import sqlalchemy as sa

from app.core.errors import SecurityError
from app.infrastructure import tables as t
from app.infrastructure.database import tenant_now
from app.modules.audit.service import record
from app.modules.authorization.policy import ResourceScope, require
from app.modules.identity.service import active_member


async def get_row(session, table, row_id):
    row = (await session.execute(sa.select(table).where(table.c.id == row_id))).mappings().first()
    if row is None:
        raise SecurityError("NOT_FOUND", 404)
    if table.name in {"knowledge_bases", "documents", "tenant_members"} and row.get("deleted_at"):
        raise SecurityError("NOT_FOUND", 404)
    return row


async def mutation(session, principal, expected_revision):
    epoch = await session.scalar(
        sa.select(t.tenants.c.policy_epoch)
        .where(t.tenants.c.id == principal.tenant_id)
        .with_for_update()
    )
    if epoch != expected_revision:
        raise SecurityError("REVISION_CONFLICT", 409)
    member = await active_member(session, principal.tenant_id, member_id=principal.member_id)
    if member is None:
        raise SecurityError("UNAUTHENTICATED", 401)
    # Mutations serialize on the tenant row. Recheck attributes after acquiring that lock.
    from dataclasses import replace

    return replace(
        principal,
        clearance_level=member["clearance_level"],
        allowed_regions=tuple(member["allowed_regions"]),
    )


async def changed(session, principal, action, resource_type, resource_id):
    revision = await session.scalar(
        t.tenants.update()
        .where(t.tenants.c.id == principal.tenant_id)
        .values(policy_epoch=t.tenants.c.policy_epoch + 1)
        .returning(t.tenants.c.policy_epoch)
    )
    await record(
        session, principal.tenant_id, principal.member_id, action, resource_type, resource_id
    )
    return {"id": resource_id, "revision": revision}


async def rebuild_closure(session, table, closure, tenant_id):
    nodes = (
        await session.execute(
            sa.select(table.c.id, table.c.parent_id).where(table.c.tenant_id == tenant_id)
        )
    ).all()
    parents = dict(nodes)
    rows = []
    for descendant in parents:
        ancestor, depth, visited = descendant, 0, set()
        while ancestor is not None:
            if ancestor in visited or ancestor not in parents:
                raise SecurityError("INVALID_ORGANIZATION_TREE", 409)
            visited.add(ancestor)
            rows.append(
                {
                    "tenant_id": tenant_id,
                    "ancestor_id": ancestor,
                    "descendant_id": descendant,
                    "depth": depth,
                }
            )
            ancestor, depth = parents[ancestor], depth + 1
    await session.execute(closure.delete().where(closure.c.tenant_id == tenant_id))
    if rows:
        await session.execute(closure.insert(), rows)


async def create_node(session, principal, kind, payload):
    table = {"companies": t.companies, "departments": t.departments, "positions": t.positions}[kind]
    data = payload.model_dump()
    if kind == "companies":
        # Company hierarchy is tenant-governed; scoped admins manage their departments/positions.
        await require(session, principal, "organization.manage")
        if data["data_region"] not in principal.allowed_regions:
            raise SecurityError(tenant_id=principal.tenant_id, actor_id=principal.member_id)
        if data["parent_id"]:
            await get_row(session, table, data["parent_id"])
    else:
        await get_row(session, t.companies, data["company_id"])
        parent_scope = data.get("parent_id") if kind == "departments" else None
        await require(
            session,
            principal,
            "organization.manage",
            ResourceScope(data["company_id"], parent_scope),
        )
        if kind == "departments" and data["parent_id"]:
            parent = await get_row(session, table, data["parent_id"])
            if parent["company_id"] != data["company_id"]:
                raise SecurityError("INVALID_PARENT", 409)
    row_id = uuid4()
    await session.execute(table.insert().values(id=row_id, tenant_id=principal.tenant_id, **data))
    if kind != "positions":
        await rebuild_closure(
            session,
            table,
            t.company_closure if kind == "companies" else t.department_closure,
            principal.tenant_id,
        )
    if kind == "departments":
        await require(
            session, principal, "organization.manage", ResourceScope(data["company_id"], row_id)
        )
    return await changed(session, principal, "organization.create", kind, row_id)


async def move_node(session, principal, kind, node_id, parent_id):
    table = t.companies if kind == "companies" else t.departments
    row = await get_row(session, table, node_id)
    await require(session, principal, "organization.manage")
    if parent_id:
        parent = await get_row(session, table, parent_id)
        if kind == "departments" and parent["company_id"] != row["company_id"]:
            raise SecurityError("INVALID_PARENT", 409)
    await session.execute(
        table.update()
        .where(table.c.id == node_id)
        .values(parent_id=parent_id, updated_at=await tenant_now(session))
    )
    await rebuild_closure(
        session,
        table,
        t.company_closure if kind == "companies" else t.department_closure,
        principal.tenant_id,
    )
    return await changed(session, principal, "organization.move", kind, node_id)


async def bind_role(session, principal, payload):
    role = await get_row(session, t.roles, payload.role_id)
    await get_row(session, t.members, payload.member_id)
    scopes = [ResourceScope()]
    if payload.scope_type == "COMPANY":
        await get_row(session, t.companies, payload.company_id)
        company_ids = [payload.company_id]
        if payload.include_descendants:
            company_ids = list(
                (
                    await session.scalars(
                        sa.select(t.company_closure.c.descendant_id).where(
                            t.company_closure.c.ancestor_id == payload.company_id
                        )
                    )
                ).all()
            )
        scopes = [ResourceScope(company_id=value) for value in company_ids]
    elif payload.scope_type == "DEPARTMENT":
        department = await get_row(session, t.departments, payload.department_id)
        ids = [payload.department_id]
        if payload.include_descendants:
            ids = list(
                (
                    await session.scalars(
                        sa.select(t.department_closure.c.descendant_id).where(
                            t.department_closure.c.ancestor_id == payload.department_id
                        )
                    )
                ).all()
            )
        scopes = [ResourceScope(department["company_id"], value) for value in ids]
    elif payload.scope_type == "KB":
        kb = await get_row(session, t.knowledge_bases, payload.kb_id)
        scopes = [ResourceScope(kb["company_id"], kb_id=kb["id"])]
    permissions = (
        await session.scalars(
            sa.select(t.role_permissions.c.permission_code).where(
                t.role_permissions.c.role_id == role["id"]
            )
        )
    ).all()
    for scope in scopes:
        await require(session, principal, "role.manage", scope)
        for permission in permissions:
            await require(session, principal, permission, scope)
    # Exact-scope authority cannot delegate a new descendant-expanding binding.
    if payload.include_descendants:
        await require(session, principal, "role.manage")
    row_id = uuid4()
    await session.execute(
        t.role_bindings.insert().values(
            id=row_id, tenant_id=principal.tenant_id, **payload.model_dump()
        )
    )
    return await changed(session, principal, "role.bind", "role_binding", row_id)


async def validate_grant_subject(session, payload):
    for key, table in {
        "member_id": t.members,
        "company_id": t.companies,
        "department_id": t.departments,
        "position_id": t.positions,
        "role_id": t.roles,
    }.items():
        value: UUID | None = getattr(payload, key)
        if value:
            await get_row(session, table, value)


async def delete_node(session, principal, kind, node_id):
    table = {"companies": t.companies, "departments": t.departments, "positions": t.positions}[kind]
    row = await get_row(session, table, node_id)
    await require(
        session,
        principal,
        "organization.manage",
        ResourceScope(row["company_id"]) if kind == "positions" else ResourceScope(),
    )
    reference_column = {
        "companies": t.assignments.c.company_id,
        "departments": t.assignments.c.department_id,
        "positions": t.assignments.c.position_id,
    }[kind]
    if await session.scalar(
        sa.select(t.assignments.c.id).where(reference_column == node_id).limit(1)
    ):
        raise SecurityError("ORGANIZATION_HAS_MEMBERS", 409)
    if kind != "positions":
        children = await session.scalar(
            sa.select(table.c.id).where(table.c.parent_id == node_id).limit(1)
        )
        if children:
            raise SecurityError("ORGANIZATION_NODE_IN_USE", 409)
        closure = t.company_closure if kind == "companies" else t.department_closure
        await session.execute(
            closure.delete().where(
                sa.or_(closure.c.ancestor_id == node_id, closure.c.descendant_id == node_id)
            )
        )
    await session.execute(table.delete().where(table.c.id == node_id))
    return await changed(session, principal, "organization.delete", kind, node_id)


async def update_node(session, principal, kind, node_id, payload):
    table = {"companies": t.companies, "departments": t.departments, "positions": t.positions}[kind]
    row = await get_row(session, table, node_id)
    data = payload.model_dump()
    if kind == "companies":
        await require(session, principal, "organization.manage")
        if data["data_region"] not in principal.allowed_regions:
            raise SecurityError(tenant_id=principal.tenant_id, actor_id=principal.member_id)
        if data["data_region"] != row["data_region"] and await session.scalar(
            sa.select(t.knowledge_bases.c.id)
            .where(t.knowledge_bases.c.company_id == node_id)
            .limit(1)
        ):
            raise SecurityError("REGION_MIGRATION_REQUIRED", 409)
    else:
        await require(
            session,
            principal,
            "organization.manage",
            ResourceScope(row["company_id"], node_id if kind == "departments" else None),
        )
        if data["company_id"] != row["company_id"]:
            raise SecurityError("COMPANY_REASSIGNMENT_NOT_SUPPORTED", 409)
    if kind != "positions":
        if data["parent_id"] != row["parent_id"]:
            await require(session, principal, "organization.manage")
        if data["parent_id"]:
            parent = await get_row(session, table, data["parent_id"])
            if kind == "departments" and parent["company_id"] != row["company_id"]:
                raise SecurityError("INVALID_PARENT", 409)
    await session.execute(
        table.update()
        .where(table.c.id == node_id)
        .values(**data, updated_at=await tenant_now(session))
    )
    if kind != "positions":
        await rebuild_closure(
            session,
            table,
            t.company_closure if kind == "companies" else t.department_closure,
            principal.tenant_id,
        )
    return await changed(session, principal, "organization.update", kind, node_id)
