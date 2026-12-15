import hashlib
import json
import unicodedata
from datetime import timedelta
from uuid import uuid4

import sqlalchemy as sa
from fastapi.encoders import jsonable_encoder
from starlette.concurrency import run_in_threadpool

from app.core.errors import SecurityError
from app.infrastructure import tables as t
from app.infrastructure.database import tenant_now
from app.modules.audit.service import record
from app.modules.authorization.policy import (
    ResourceScope,
    active_assignment,
    kb_gate,
    rbac,
    require,
)
from app.modules.organization.service import get_row


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(
        jsonable_encoder(value), sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode()


async def idempotent(session, principal, route, key, request_hash):
    if not key or len(key) > 128 or not key.isascii() or not key.isprintable():
        raise SecurityError("INVALID_IDEMPOTENCY_KEY", 422)
    lock = int.from_bytes(
        hashlib.sha256(
            f"{principal.tenant_id}:{principal.member_id}:{route}:{key}".encode()
        ).digest()[:8],
        "big",
        signed=True,
    )
    await session.execute(sa.text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": lock})
    row = (
        (
            await session.execute(
                sa.select(t.idempotency_records).where(
                    t.idempotency_records.c.member_id == principal.member_id,
                    t.idempotency_records.c.route == route,
                    t.idempotency_records.c.key == key,
                )
            )
        )
        .mappings()
        .first()
    )
    if row:
        if row["request_hash"] != request_hash:
            raise SecurityError("IDEMPOTENCY_CONFLICT", 409)
        return row["response"]
    return None


async def remember(session, principal, route, key, request_hash, response):
    encoded = jsonable_encoder(response)
    await session.execute(
        t.idempotency_records.insert().values(
            tenant_id=principal.tenant_id,
            member_id=principal.member_id,
            route=route,
            key=key,
            request_hash=request_hash,
            response=encoded,
            expires_at=await tenant_now(session) + timedelta(days=7),
        )
    )
    return encoded


async def store_object(database, store, principal, key, data, mime, region):
    if store is None:
        raise SecurityError("STORAGE_UNAVAILABLE", 503)
    object_id = uuid4()
    # Reservation survives a later business rollback and permits deterministic orphan cleanup.
    async with database.transaction(principal.tenant_id) as session:
        await session.execute(
            t.storage_objects.insert().values(
                id=object_id,
                tenant_id=principal.tenant_id,
                bucket=store.bucket,
                object_key=key,
                sha256=sha256(data),
                byte_size=len(data),
                mime_type=mime,
                region=region,
                state="UPLOADING",
            )
        )
        await record(
            session,
            principal.tenant_id,
            principal.member_id,
            "storage.reserve",
            "object",
            object_id,
        )
    version_id = await run_in_threadpool(store.put, key, data, mime)
    async with database.transaction(principal.tenant_id) as session:
        await session.execute(
            t.storage_objects.update()
            .where(t.storage_objects.c.id == object_id)
            .values(object_version_id=version_id, state="STORED")
        )
    return object_id


async def kb_for_upload(session, principal, kb_id, metadata):
    kb = await get_row(session, t.knowledge_bases, kb_id)
    if kb["status"] != "ACTIVE" or kb["region"] not in principal.allowed_regions:
        raise SecurityError(tenant_id=principal.tenant_id, actor_id=principal.member_id)
    await require(
        session,
        principal,
        "document.upload",
        ResourceScope(metadata.owning_company_id, metadata.owning_department_id, kb_id),
    )
    has_gate = await session.scalar(
        sa.select(t.knowledge_bases.c.id).where(t.knowledge_bases.c.id == kb_id, kb_gate(principal))
    )
    if (
        not has_gate
        or not kb["classification_floor"] <= metadata.classification <= principal.clearance_level
    ):
        raise SecurityError(tenant_id=principal.tenant_id, actor_id=principal.member_id)
    company = await get_row(session, t.companies, metadata.owning_company_id)
    scope = ResourceScope(metadata.owning_company_id, metadata.owning_department_id, kb_id)
    if not await session.scalar(sa.select(rbac(principal, "kb.manage", scope))):
        conditions = [t.assignments.c.company_id == metadata.owning_company_id]
        if metadata.owning_department_id:
            conditions.append(t.assignments.c.department_id == metadata.owning_department_id)
        if not await session.scalar(sa.select(active_assignment(principal, *conditions))):
            raise SecurityError(tenant_id=principal.tenant_id, actor_id=principal.member_id)
    if company["data_region"] != kb["region"]:
        raise SecurityError("DATA_REGION_MISMATCH", 409)
    if metadata.owning_department_id:
        department = await get_row(session, t.departments, metadata.owning_department_id)
        if department["company_id"] != company["id"]:
            raise SecurityError("INVALID_DEPARTMENT", 409)
    if metadata.access_department_id:
        target = await get_row(session, t.departments, metadata.access_department_id)
        if target["company_id"] != metadata.owning_company_id:
            raise SecurityError("INVALID_DEPARTMENT", 422)
    return kb


async def create_upload(
    session, database, store, principal, kb_id, metadata, filename, data, mime, document_id=None
):
    kb = await kb_for_upload(session, principal, kb_id, metadata)
    version_id = uuid4()
    # Serialize duplicate detection for this owner's library; no other owner's identity is exposed.
    if document_id is None:
        await session.execute(
            sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
            {"key": f"upload:{principal.tenant_id}:{kb_id}:{principal.member_id}"},
        )
        normalized = unicodedata.normalize("NFKC", filename).lower()
        document_id = await session.scalar(
            sa.select(t.documents.c.id)
            .join(t.versions, t.versions.c.document_id == t.documents.c.id)
            .where(
                t.documents.c.kb_id == kb_id,
                t.documents.c.owner_member_id == principal.member_id,
                t.documents.c.deleted_at.is_(None),
                t.documents.c.owning_company_id == metadata.owning_company_id,
                t.documents.c.owning_department_id == metadata.owning_department_id,
                sa.or_(
                    sa.func.lower(t.versions.c.filename) == normalized,
                    t.versions.c.content_sha256 == sha256(data),
                ),
            )
            .order_by(t.documents.c.created_at, t.documents.c.id)
            .limit(1)
        )
    if document_id:
        document = (
            (
                await session.execute(
                    sa.select(t.documents).where(t.documents.c.id == document_id).with_for_update()
                )
            )
            .mappings()
            .first()
        )
        if not document or document["deleted_at"]:
            raise SecurityError("NOT_FOUND", 404)
        if document["owner_member_id"] != principal.member_id:
            raise SecurityError(tenant_id=principal.tenant_id, actor_id=principal.member_id)
        number = 1 + (
            await session.scalar(
                sa.select(sa.func.max(t.versions.c.version_no)).where(
                    t.versions.c.document_id == document_id
                )
            )
            or 0
        )
    else:
        document_id, number = uuid4(), 1
        await session.execute(
            t.documents.insert().values(
                id=document_id,
                tenant_id=principal.tenant_id,
                kb_id=kb_id,
                owner_member_id=principal.member_id,
                title=metadata.title,
                owning_company_id=metadata.owning_company_id,
                owning_department_id=metadata.owning_department_id,
            )
        )
    prefix = f"{kb['region']}/{principal.tenant_id}/{kb_id}/{document_id}/{version_id}"
    key = f"{prefix}/source/{uuid4().hex}"
    object_id = await store_object(database, store, principal, key, data, mime, kb["region"])
    access = {
        key: value
        for key, value in metadata.model_dump().items()
        if key
        in {
            "classification",
            "visibility",
            "effective_from",
            "effective_until",
            "external_processing_allowed",
            "access_department_id",
            "include_descendants",
        }
    }
    await session.execute(
        t.versions.insert().values(
            id=version_id,
            tenant_id=principal.tenant_id,
            document_id=document_id,
            version_no=number,
            source_object_id=object_id,
            filename=filename,
            byte_size=len(data),
            mime_type=mime,
            content_sha256=sha256(data),
            **access,
        )
    )
    # A new version carries the previous version's explicit ACL/ABAC, but never its review state.
    if number > 1:
        previous = (
            (
                await session.execute(
                    sa.select(t.versions).where(
                        t.versions.c.document_id == document_id,
                        t.versions.c.version_no == number - 1,
                    )
                )
            )
            .mappings()
            .one()
        )
        await session.execute(
            t.versions.update()
            .where(t.versions.c.id == version_id)
            .values(
                abac_rules=previous["abac_rules"],
            )
        )
        grants = (
            (
                await session.execute(
                    sa.select(t.version_grants).where(
                        t.version_grants.c.version_id == previous["id"]
                    )
                )
            )
            .mappings()
            .all()
        )
        for grant in grants:
            fields = {
                key: grant[key]
                for key in (
                    "effect",
                    "action",
                    "member_id",
                    "company_id",
                    "department_id",
                    "position_id",
                    "role_id",
                    "include_descendants",
                )
            }
            await session.execute(
                t.version_grants.insert().values(
                    tenant_id=principal.tenant_id, version_id=version_id, **fields
                )
            )
    await record(
        session, principal.tenant_id, principal.member_id, "document.upload", "version", version_id
    )
    return {
        "document_id": document_id,
        "version_id": version_id,
        "version_no": number,
        "review_status": "DRAFT",
        "index_status": "PENDING",
    }


async def version_resource(session, principal, version_id, action, *, owner=False):
    version = await get_row(session, t.versions, version_id)
    document = (
        (
            await session.execute(
                sa.select(t.documents)
                .where(t.documents.c.id == version["document_id"])
                .with_for_update()
            )
        )
        .mappings()
        .one()
    )
    kb = await get_row(session, t.knowledge_bases, document["kb_id"])
    scope = ResourceScope(document["owning_company_id"], document["owning_department_id"], kb["id"])
    await require(session, principal, action, scope)
    if (
        document["deleted_at"]
        or kb["status"] != "ACTIVE"
        or kb["region"] not in principal.allowed_regions
        or max(version["classification"], kb["classification_floor"]) > principal.clearance_level
    ):
        raise SecurityError(tenant_id=principal.tenant_id, actor_id=principal.member_id)
    if owner and document["owner_member_id"] != principal.member_id:
        raise SecurityError(tenant_id=principal.tenant_id, actor_id=principal.member_id)
    return version, document, kb


async def frozen_digest(session, version):
    grants = (
        (
            await session.execute(
                sa.select(t.version_grants)
                .where(t.version_grants.c.version_id == version["id"])
                .order_by(t.version_grants.c.id)
            )
        )
        .mappings()
        .all()
    )
    attributes = {
        key: version[key]
        for key in (
            "id",
            "source_object_id",
            "content_sha256",
            "classification",
            "visibility",
            "include_descendants",
            "effective_from",
            "effective_until",
            "abac_rules",
        )
    }
    if version["access_department_id"]:
        attributes["access_department_id"] = version["access_department_id"]
    return sha256(canonical({"attributes": attributes, "grants": [dict(g) for g in grants]}))


async def enqueue(session, principal, version, settings):
    generation = 1 + (
        await session.scalar(
            sa.select(sa.func.max(t.ingestion_runs.c.generation)).where(
                t.ingestion_runs.c.version_id == version["id"]
            )
        )
        or 0
    )
    run_id, job_id = uuid4(), uuid4()
    await session.execute(
        t.ingestion_runs.insert().values(
            id=run_id,
            tenant_id=principal.tenant_id,
            version_id=version["id"],
            generation=generation,
            chunker_config={
                "size": settings.chunk_size,
                "overlap": settings.chunk_overlap,
                "provider_fingerprint": sha256(
                    canonical(
                        [
                            settings.embedding_url,
                            settings.embedding_port,
                            settings.embedding_model,
                            settings.embedding_dimension,
                        ]
                    )
                ),
            },
            embedding_model=settings.embedding_model,
            collection_name=settings.milvus_collection,
        )
    )
    await session.execute(
        t.jobs.insert().values(id=job_id, tenant_id=principal.tenant_id, run_id=run_id)
    )
    await session.execute(
        t.outbox_events.insert().values(tenant_id=principal.tenant_id, job_id=job_id)
    )
    await session.execute(
        t.versions.update()
        .where(t.versions.c.id == version["id"])
        .values(current_ingestion_run_id=run_id, index_status="PENDING", error_code=None)
    )
    return job_id


async def submit(session, principal, version_id, settings):
    version, document, kb = await version_resource(
        session, principal, version_id, "document.upload", owner=True
    )
    if version["review_status"] != "DRAFT" or not version["source_object_id"]:
        raise SecurityError("INVALID_REVIEW_STATE", 409)
    digest = await frozen_digest(session, version)
    request_id = uuid4()
    await session.execute(
        t.review_requests.insert().values(
            id=request_id,
            tenant_id=principal.tenant_id,
            version_id=version_id,
            submitted_by=principal.member_id,
        )
    )
    await session.execute(
        t.versions.update()
        .where(t.versions.c.id == version_id)
        .values(review_status="SUBMITTED", frozen_hash=digest)
    )
    await session.execute(
        t.review_events.insert().values(
            tenant_id=principal.tenant_id,
            review_request_id=request_id,
            actor_id=principal.member_id,
            action="SUBMITTED",
            snapshot_hash=digest,
        )
    )
    job_id = await enqueue(session, principal, version, settings)
    await record(
        session, principal.tenant_id, principal.member_id, "document.submit", "version", version_id
    )
    return {"review_request_id": request_id, "job_id": job_id, "review_status": "SUBMITTED"}


async def review(session, principal, version_id, approved, reason):
    version, document, kb = await version_resource(
        session, principal, version_id, "document.approve"
    )
    request = (
        (
            await session.execute(
                sa.select(t.review_requests)
                .where(t.review_requests.c.version_id == version_id)
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if not request or request["status"] != "SUBMITTED":
        raise SecurityError("INVALID_REVIEW_STATE", 409)
    if principal.member_id in {request["submitted_by"], document["owner_member_id"]}:
        raise SecurityError("SELF_REVIEW_FORBIDDEN", 403)
    if version["frozen_hash"] != await frozen_digest(session, version):
        raise SecurityError("REVIEW_SNAPSHOT_MISMATCH", 409)
    status = "APPROVED" if approved else "REJECTED"
    await session.execute(
        t.review_requests.update()
        .where(t.review_requests.c.id == request["id"])
        .values(
            status=status,
            decided_by=principal.member_id,
            decided_at=await tenant_now(session),
            reason=reason,
        )
    )
    await session.execute(
        t.versions.update().where(t.versions.c.id == version_id).values(review_status=status)
    )
    await session.execute(
        t.review_events.insert().values(
            tenant_id=principal.tenant_id,
            review_request_id=request["id"],
            actor_id=principal.member_id,
            action=status,
            reason=reason,
            snapshot_hash=version["frozen_hash"],
        )
    )
    await record(
        session, principal.tenant_id, principal.member_id, "document.review", "version", version_id
    )
    return {"review_status": status}


async def publish(session, principal, version_id, expected_current, schedule_future=False):
    version, document, kb = await version_resource(
        session, principal, version_id, "document.publish"
    )
    now = await tenant_now(session)
    run = (
        await get_row(session, t.ingestion_runs, version["current_ingestion_run_id"])
        if version["current_ingestion_run_id"]
        else None
    )
    if (
        version["review_status"] != "APPROVED"
        or version["index_status"] != "READY"
        or not run
        or run["state"] != "READY"
        or version["frozen_hash"] != await frozen_digest(session, version)
    ):
        raise SecurityError("VERSION_NOT_PUBLISHABLE", 409)
    if version["effective_until"] and now >= version["effective_until"]:
        raise SecurityError("VERSION_EXPIRED", 409)
    if document["current_version_id"] != expected_current:
        raise SecurityError("PUBLICATION_CONFLICT", 409)
    if version["effective_from"] and now < version["effective_from"]:
        if schedule_future:
            existing = (
                (
                    await session.execute(
                        sa.select(t.scheduled_publications).where(
                            t.scheduled_publications.c.version_id == version_id
                        )
                    )
                )
                .mappings()
                .first()
            )
            if existing:
                if existing["status"] != "PENDING":
                    raise SecurityError("SCHEDULE_ALREADY_FINISHED", 409)
                return {
                    "status": "SCHEDULED",
                    "schedule_id": existing["id"],
                    "due_at": existing["due_at"],
                }
            schedule_id = uuid4()
            await session.execute(
                t.scheduled_publications.insert().values(
                    id=schedule_id,
                    tenant_id=principal.tenant_id,
                    version_id=version_id,
                    actor_id=principal.member_id,
                    expected_current_version_id=expected_current,
                    due_at=version["effective_from"],
                )
            )
            await record(
                session,
                principal.tenant_id,
                principal.member_id,
                "document.schedule",
                "version",
                version_id,
            )
            return {
                "status": "SCHEDULED",
                "schedule_id": schedule_id,
                "due_at": version["effective_from"],
            }
        raise SecurityError("VERSION_NOT_YET_EFFECTIVE", 409)
    if document["current_version_id"]:
        old_number = await session.scalar(
            sa.select(t.versions.c.version_no).where(
                t.versions.c.id == document["current_version_id"]
            )
        )
        if old_number >= version["version_no"] and document["current_version_id"] != version_id:
            raise SecurityError("VERSION_ROLLBACK_REQUIRES_NEW_VERSION", 409)
    await session.execute(
        t.documents.update()
        .where(t.documents.c.id == document["id"])
        .values(current_version_id=version_id, policy_revision=t.documents.c.policy_revision + 1)
    )
    await session.execute(
        t.publication_events.insert().values(
            tenant_id=principal.tenant_id,
            document_id=document["id"],
            from_version_id=document["current_version_id"],
            to_version_id=version_id,
            actor_id=principal.member_id,
            action="PUBLISH",
        )
    )
    await session.execute(
        t.tenants.update()
        .where(t.tenants.c.id == principal.tenant_id)
        .values(policy_epoch=t.tenants.c.policy_epoch + 1)
    )
    await record(
        session, principal.tenant_id, principal.member_id, "document.publish", "version", version_id
    )
    return {"current_version_id": version_id}
