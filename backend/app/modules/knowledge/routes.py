from typing import Annotated
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, File, Form, Header, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from app.api import Context, get_database
from app.core.errors import SecurityError
from app.infrastructure import tables as t
from app.modules.audit.service import record
from app.modules.authorization.policy import ResourceScope, document_query, rbac, require
from app.modules.identity.service import authenticated
from app.modules.knowledge import service as svc
from app.modules.knowledge.parsing import DocumentError, validate_file
from app.modules.knowledge.schemas import Decision, Publish, UploadMetadata
from app.modules.organization.service import get_row

router = APIRouter(prefix="/api/v1", tags=["documents"])
Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


async def file_bytes(file, settings):
    data = bytearray()
    while block := await file.read(64 * 1024):
        data.extend(block)
        if len(data) > settings.upload_max_bytes:
            raise SecurityError("FILE_TOO_LARGE", 413)
    try:
        mime = await run_in_threadpool(
            validate_file, file.filename, bytes(data), settings.upload_max_bytes
        )
    except DocumentError as exc:
        raise SecurityError(
            str(exc), 415 if "FORMAT" in str(exc) or "CONVERTER" in str(exc) else 422
        ) from None
    finally:
        await file.close()
    return bytes(data), mime


def parse_metadata(raw):
    try:
        return UploadMetadata.model_validate_json(raw)
    except ValidationError:
        raise SecurityError("INVALID_DOCUMENT_METADATA", 422) from None


@router.post("/knowledge-bases/{kb_id}/documents", status_code=202)
async def upload(
    kb_id: UUID,
    request: Request,
    ctx: Context,
    key: Key,
    file: Annotated[UploadFile, File()],
    metadata: Annotated[str, Form(max_length=12000)],
):
    session, principal = ctx
    meta = parse_metadata(metadata)
    await svc.kb_for_upload(session, principal, kb_id, meta)
    data, mime = await file_bytes(file, request.app.state.settings)
    route = f"upload:{kb_id}"
    digest = svc.sha256(
        svc.canonical(
            {"metadata": meta.model_dump(), "filename": file.filename, "sha256": svc.sha256(data)}
        )
    )
    previous = await svc.idempotent(session, principal, route, key, digest)
    if previous is not None:
        return previous
    result = await svc.create_upload(
        session,
        get_database(request),
        request.app.state.object_store,
        principal,
        kb_id,
        meta,
        file.filename,
        data,
        mime,
    )
    return await svc.remember(session, principal, route, key, digest, result)


@router.post("/documents/{document_id}/versions", status_code=202)
async def upload_version(
    document_id: UUID,
    request: Request,
    ctx: Context,
    key: Key,
    file: Annotated[UploadFile, File()],
    metadata: Annotated[str | None, Form(max_length=12000)] = None,
):
    session, principal = ctx
    document = await get_row(session, t.documents, document_id)
    if document["owner_member_id"] != principal.member_id:
        raise SecurityError()
    latest = (
        (
            await session.execute(
                sa.select(t.versions)
                .where(t.versions.c.document_id == document_id)
                .order_by(t.versions.c.version_no.desc())
                .limit(1)
            )
        )
        .mappings()
        .one()
    )
    meta = (
        parse_metadata(metadata)
        if metadata
        else UploadMetadata(
            title=document["title"],
            owning_company_id=document["owning_company_id"],
            owning_department_id=document["owning_department_id"],
            classification=latest["classification"],
            visibility=latest["visibility"],
            access_department_id=latest["access_department_id"],
            include_descendants=latest["include_descendants"],
            effective_from=latest["effective_from"],
            effective_until=latest["effective_until"],
        )
    )
    if (
        meta.owning_company_id != document["owning_company_id"]
        or meta.owning_department_id != document["owning_department_id"]
    ):
        raise SecurityError("DOCUMENT_OWNERSHIP_IMMUTABLE", 409)
    await svc.kb_for_upload(session, principal, document["kb_id"], meta)
    data, mime = await file_bytes(file, request.app.state.settings)
    route = f"version:{document_id}"
    digest = svc.sha256(
        svc.canonical(
            {"metadata": meta.model_dump(), "filename": file.filename, "sha256": svc.sha256(data)}
        )
    )
    previous = await svc.idempotent(session, principal, route, key, digest)
    if previous is not None:
        return previous
    result = await svc.create_upload(
        session,
        get_database(request),
        request.app.state.object_store,
        principal,
        document["kb_id"],
        meta,
        file.filename,
        data,
        mime,
        document_id,
    )
    return await svc.remember(session, principal, route, key, digest, result)


async def document_access(session, principal, document_id):
    document = await get_row(session, t.documents, document_id)
    kb = await get_row(session, t.knowledge_bases, document["kb_id"])
    scope = ResourceScope(document["owning_company_id"], document["owning_department_id"], kb["id"])
    management = await session.scalar(sa.select(rbac(principal, "document.preview", scope)))
    is_owner = document["owner_member_id"] == principal.member_id
    if (
        document["deleted_at"]
        or kb["region"] not in principal.allowed_regions
        or kb["classification_floor"] > principal.clearance_level
    ):
        raise SecurityError("NOT_FOUND", 404)
    if not (is_owner or management):
        normal = (
            await session.execute(
                document_query(principal, "document.metadata").where(
                    t.documents.c.id == document_id
                )
            )
        ).first()
        if normal is None:
            raise SecurityError("NOT_FOUND", 404)
    return document, bool(is_owner or management)


@router.get("/knowledge-bases/{kb_id}/documents")
async def list_documents(
    kb_id: UUID, ctx: Context, limit: int = Query(50, ge=1, le=200), after: UUID | None = None
):
    session, principal = ctx
    await get_row(session, t.knowledge_bases, kb_id)
    d, v, kb = t.documents, t.versions, t.knowledge_bases
    latest_version = (
        sa.select(v.c.id)
        .where(v.c.document_id == d.c.id)
        .order_by(v.c.version_no.desc())
        .limit(1)
        .correlate(d)
        .scalar_subquery()
    )
    normal = document_query(principal, "document.metadata").with_only_columns(d.c.id).subquery()
    scope = ResourceScope(d.c.owning_company_id, d.c.owning_department_id, d.c.kb_id)
    management = sa.or_(
        d.c.owner_member_id == principal.member_id, rbac(principal, "document.preview", scope)
    )
    display_version = sa.case((management, latest_version), else_=d.c.current_version_id)
    query = (
        sa.select(
            d,
            v.c.id.label("latest_version_id"),
            v.c.version_no,
            v.c.filename,
            v.c.review_status,
            v.c.index_status,
            v.c.error_code,
            v.c.classification,
            v.c.visibility,
            v.c.effective_from,
            v.c.effective_until,
        )
        .select_from(
            d.join(v, sa.and_(v.c.document_id == d.c.id, v.c.id == display_version)).join(
                kb, d.c.kb_id == kb.c.id
            )
        )
        .where(
            d.c.kb_id == kb_id,
            d.c.deleted_at.is_(None),
            kb.c.region.in_(principal.allowed_regions),
            sa.func.greatest(v.c.classification, kb.c.classification_floor)
            <= principal.clearance_level,
            sa.or_(
                d.c.owner_member_id == principal.member_id,
                rbac(principal, "document.preview", scope),
                d.c.id.in_(sa.select(normal.c.id)),
            ),
        )
    )
    if after:
        query = query.where(d.c.id > after)
    return (await session.execute(query.order_by(d.c.id).limit(limit))).mappings().all()


@router.get("/documents/{document_id}/versions")
async def versions(document_id: UUID, ctx: Context, limit: int = Query(50, ge=1, le=200)):
    session, principal = ctx
    document, management = await document_access(session, principal, document_id)
    query = sa.select(t.versions).where(
        t.versions.c.document_id == document_id,
        t.versions.c.classification <= principal.clearance_level,
    )
    if not management:
        query = query.where(t.versions.c.id == document["current_version_id"])
    rows = (
        (await session.execute(query.order_by(t.versions.c.version_no.desc()).limit(limit)))
        .mappings()
        .all()
    )
    # Internal object paths and frozen policy details are not returned by list endpoints.
    allowed = (
        "id",
        "version_no",
        "filename",
        "byte_size",
        "review_status",
        "index_status",
        "error_code",
        "effective_from",
        "effective_until",
        "classification",
        "visibility",
        "external_processing_allowed",
        "access_department_id",
        "include_descendants",
    )
    return [{key: row[key] for key in allowed} for row in rows]


async def transition(request, ctx, key, version_id, operation, payload=None):
    session, principal = ctx
    action = {
        "submit": "document.upload",
        "approve": "document.approve",
        "reject": "document.approve",
        "publish": "document.publish",
        "retry": "document.upload",
    }[operation]
    await svc.version_resource(
        session, principal, version_id, action, owner=operation in {"submit", "retry"}
    )
    route = f"{operation}:{version_id}"
    digest = svc.sha256(svc.canonical(payload or {}))
    previous = await svc.idempotent(session, principal, route, key, digest)
    if previous is not None:
        return previous
    if operation == "submit":
        result = await svc.submit(session, principal, version_id, request.app.state.settings)
    elif operation in {"approve", "reject"}:
        result = await svc.review(
            session, principal, version_id, operation == "approve", payload.reason
        )
    elif operation == "publish":
        result = await svc.publish(
            session,
            principal,
            version_id,
            payload.expected_current_version_id,
            payload.schedule_future,
        )
    else:
        version, document, kb = await svc.version_resource(
            session, principal, version_id, "document.upload", owner=True
        )
        if version["index_status"] != "FAILED" or version["review_status"] not in {
            "SUBMITTED",
            "APPROVED",
        }:
            raise SecurityError("INVALID_RETRY_STATE", 409)
        result = {
            "job_id": await svc.enqueue(session, principal, version, request.app.state.settings)
        }
        await record(
            session,
            principal.tenant_id,
            principal.member_id,
            "ingestion.retry",
            "version",
            version_id,
        )
    return await svc.remember(session, principal, route, key, digest, result)


@router.post("/versions/{version_id}/submit")
async def submit(version_id: UUID, request: Request, ctx: Context, key: Key):
    return await transition(request, ctx, key, version_id, "submit")


@router.post("/versions/{version_id}/approve")
async def approve(version_id: UUID, request: Request, ctx: Context, key: Key, payload: Decision):
    return await transition(request, ctx, key, version_id, "approve", payload)


@router.post("/versions/{version_id}/reject")
async def reject(version_id: UUID, request: Request, ctx: Context, key: Key, payload: Decision):
    if not payload.reason.strip():
        raise SecurityError("REJECTION_REASON_REQUIRED", 422)
    return await transition(request, ctx, key, version_id, "reject", payload)


@router.post("/versions/{version_id}/publish")
async def publish(version_id: UUID, request: Request, ctx: Context, key: Key, payload: Publish):
    return await transition(request, ctx, key, version_id, "publish", payload)


@router.post("/versions/{version_id}/retry")
async def retry(version_id: UUID, request: Request, ctx: Context, key: Key):
    return await transition(request, ctx, key, version_id, "retry")


@router.post("/documents/{document_id}/withdraw")
async def withdraw(document_id: UUID, ctx: Context, key: Key):
    session, principal = ctx
    route = f"withdraw:{document_id}"
    previous = await svc.idempotent(session, principal, route, key, "withdraw")
    if previous is not None:
        return previous
    document = (
        (
            await session.execute(
                sa.select(t.documents).where(t.documents.c.id == document_id).with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if not document:
        raise SecurityError("NOT_FOUND", 404)
    await require(
        session,
        principal,
        "document.withdraw",
        ResourceScope(
            document["owning_company_id"], document["owning_department_id"], document["kb_id"]
        ),
    )
    await session.execute(
        t.documents.update()
        .where(t.documents.c.id == document_id)
        .values(current_version_id=None, policy_revision=t.documents.c.policy_revision + 1)
    )
    await session.execute(
        t.scheduled_publications.update()
        .where(
            t.scheduled_publications.c.version_id.in_(
                sa.select(t.versions.c.id).where(t.versions.c.document_id == document_id)
            ),
            t.scheduled_publications.c.status == "PENDING",
        )
        .values(status="CANCELLED", error_code="DOCUMENT_WITHDRAWN")
    )
    await session.execute(
        t.tenants.update()
        .where(t.tenants.c.id == principal.tenant_id)
        .values(policy_epoch=t.tenants.c.policy_epoch + 1)
    )
    await session.execute(
        t.publication_events.insert().values(
            tenant_id=principal.tenant_id,
            document_id=document_id,
            from_version_id=document["current_version_id"],
            actor_id=principal.member_id,
            action="WITHDRAW",
        )
    )
    await record(
        session,
        principal.tenant_id,
        principal.member_id,
        "document.withdraw",
        "document",
        document_id,
    )
    return await svc.remember(session, principal, route, key, "withdraw", {"status": "WITHDRAWN"})


@router.get("/jobs/{job_id}")
async def job(job_id: UUID, ctx: Context):
    session, principal = ctx
    row = await get_row(session, t.jobs, job_id)
    run = await get_row(session, t.ingestion_runs, row["run_id"])
    version = await get_row(session, t.versions, run["version_id"])
    await document_access(session, principal, version["document_id"])
    return {
        key: row[key]
        for key in ("id", "status", "attempts", "progress", "error_code", "next_retry_at")
    }


async def source_access(session, principal, version, document):
    version_id = version["id"]
    normal = (
        await session.execute(
            document_query(principal, "document.download").where(t.versions.c.id == version_id)
        )
    ).first()
    if normal:
        return True
    history = (await session.execute(document_query(principal, "document.history.read")
               .where(t.versions.c.id == version_id))).first()
    if history and version["review_status"] == "APPROVED":
        allowed = (await session.execute(document_query(principal, "document.download",
                    unpublished=True).where(t.versions.c.id == version_id))).first()
        if allowed:
            return False
    owner = document["owner_member_id"] == principal.member_id
    if owner:
        await svc.version_resource(session, principal, version_id, "document.upload", owner=True)
        query = document_query(principal, "document.download", unpublished=True)
    else:
        if version["review_status"] not in {"SUBMITTED", "APPROVED"}:
            raise SecurityError("NOT_FOUND", 404)
        await svc.version_resource(session, principal, version_id, "document.approve")
        query = document_query(principal, "document.preview", review=True)
    # Review visibility is explicit, but ABAC, KB gate, clearance and DENY still apply.
    if (await session.execute(query.where(t.versions.c.id == version_id))).first() is None:
        raise SecurityError("NOT_FOUND", 404)
    return False


@router.get("/versions/{version_id}/download")
async def download(version_id: UUID, request: Request, ctx: Context):
    session, principal = ctx
    version = await get_row(session, t.versions, version_id)
    document, management = await document_access(session, principal, version["document_id"])
    normal = await source_access(session, principal, version, document)
    source = await get_row(session, t.storage_objects, version["source_object_id"])
    store = request.app.state.object_store
    if not store or source["bucket"] != store.bucket:
        raise SecurityError("STORAGE_UNAVAILABLE", 503)
    data = await run_in_threadpool(
        store.get,
        source["object_key"],
        request.app.state.settings.upload_max_bytes,
        source["object_version_id"],
    )
    if svc.sha256(data) != source["sha256"]:
        raise SecurityError("SOURCE_INTEGRITY_FAILED", 503)
    # A slow object download must not bypass a concurrent logout, revocation or expiry.
    principal = await authenticated(
        session,
        request.headers["authorization"].split(" ", 1)[1],
        request.app.state.settings,
        principal.tenant_id,
    )
    version = await get_row(session, t.versions, version_id)
    normal = await source_access(session, principal, version, document)
    await record(
        session,
        principal.tenant_id,
        principal.member_id,
        "document.download" if normal else "document.preview",
        "version",
        version_id,
    )
    return Response(
        data, media_type=source["mime_type"], headers={"Content-Disposition": "attachment"}
    )
