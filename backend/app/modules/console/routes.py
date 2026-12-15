"""Read models and guarded editing for the management console; no separate auth path."""

from typing import Literal
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Query, Request
from pydantic import Field

from app.api import Context, Revision
from app.core.errors import SecurityError
from app.infrastructure import tables as t
from app.modules.authorization.policy import ResourceScope, require
from app.modules.knowledge.routes import document_access
from app.modules.knowledge.schemas import UploadMetadata
from app.modules.organization.schemas import Input
from app.modules.organization.service import changed, get_row, mutation

router = APIRouter(prefix="/api/v1", tags=["console"])


class LibraryUpdate(Input):
    name: str = Field(min_length=1, max_length=200)
    classification_floor: int = Field(ge=0, le=3)
    status: Literal["ACTIVE", "ARCHIVED"] = "ACTIVE"


@router.put("/knowledge-bases/{kb_id}")
async def update_library(kb_id: UUID, payload: LibraryUpdate, ctx: Context, revision: Revision):
    session, principal = ctx
    principal = await mutation(session, principal, revision)
    kb = await get_row(session, t.knowledge_bases, kb_id)
    await require(session, principal, "kb.manage", ResourceScope(kb["company_id"], kb_id=kb_id))
    if payload.classification_floor > principal.clearance_level:
        raise SecurityError("CLASSIFICATION_NOT_ALLOWED", 403)
    await session.execute(
        t.knowledge_bases.update()
        .where(t.knowledge_bases.c.id == kb_id)
        .values(**payload.model_dump())
    )
    return await changed(session, principal, "kb.update", "knowledge_base", kb_id)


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
