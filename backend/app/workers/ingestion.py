"""Durable, fenced ingestion. External I/O never holds a database transaction."""

import json
import logging
from datetime import timedelta
from types import SimpleNamespace
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from starlette.concurrency import run_in_threadpool

from app.infrastructure import tables as t
from app.infrastructure.database import tenant_now
from app.infrastructure.vector_index import VectorIndex, embed
from app.modules.audit.service import record
from app.modules.knowledge.parsing import DocumentError, chunk_blocks, parse_document
from app.modules.knowledge.service import canonical, sha256, store_object


class LostLease(Exception):
    pass


class IngestionWorker:
    def __init__(self, database, store, settings, embedder=embed, index_factory=VectorIndex):
        self.database, self.store, self.settings = database, store, settings
        self.embedder, self.index_factory = embedder, index_factory

    async def claim(self, tenant_id, job_id=None):
        async with self.database.transaction(tenant_id) as session:
            now = await tenant_now(session)
            query = sa.select(t.jobs).where(
                sa.or_(
                    sa.and_(
                        t.jobs.c.status.in_(["PENDING", "RETRYING"]), t.jobs.c.next_retry_at <= now
                    ),
                    sa.and_(t.jobs.c.status == "RUNNING", t.jobs.c.lease_until <= now),
                )
            )
            if job_id:
                query = query.where(t.jobs.c.id == job_id)
            job = (
                (
                    await session.execute(
                        query.order_by(t.jobs.c.created_at)
                        .with_for_update(skip_locked=True)
                        .limit(1)
                    )
                )
                .mappings()
                .first()
            )
            if job is None:
                return None
            run = (
                (
                    await session.execute(
                        sa.select(t.ingestion_runs).where(t.ingestion_runs.c.id == job["run_id"])
                    )
                )
                .mappings()
                .one()
            )
            version = (
                (
                    await session.execute(
                        sa.select(t.versions).where(t.versions.c.id == run["version_id"])
                    )
                )
                .mappings()
                .one()
            )
            if (
                version["current_ingestion_run_id"] != run["id"]
                or version["review_status"] not in {"SUBMITTED", "APPROVED"}
                or job["attempts"] >= self.settings.ingestion_max_attempts
            ):
                status = (
                    "FAILED"
                    if job["attempts"] >= self.settings.ingestion_max_attempts
                    else "CANCELLED"
                )
                await session.execute(
                    t.jobs.update()
                    .where(t.jobs.c.id == job["id"])
                    .values(
                        status=status,
                        error_code="ATTEMPTS_EXHAUSTED" if status == "FAILED" else None,
                    )
                )
                if version["current_ingestion_run_id"] == run["id"]:
                    await session.execute(
                        t.versions.update()
                        .where(t.versions.c.id == version["id"])
                        .values(index_status="FAILED", error_code="INGESTION_CANCELLED")
                    )
                return None
            source = (
                (
                    await session.execute(
                        sa.select(t.storage_objects).where(
                            t.storage_objects.c.id == version["source_object_id"]
                        )
                    )
                )
                .mappings()
                .one()
            )
            document = (
                (
                    await session.execute(
                        sa.select(t.documents).where(t.documents.c.id == version["document_id"])
                    )
                )
                .mappings()
                .one()
            )
            kb = (
                (
                    await session.execute(
                        sa.select(t.knowledge_bases).where(
                            t.knowledge_bases.c.id == document["kb_id"]
                        )
                    )
                )
                .mappings()
                .one()
            )
            token = uuid4()
            await session.execute(
                t.jobs.update()
                .where(t.jobs.c.id == job["id"])
                .values(
                    status="RUNNING",
                    attempts=job["attempts"] + 1,
                    claim_token=token,
                    lease_until=now + timedelta(seconds=self.settings.ingestion_lease_seconds),
                )
            )
            return {
                "job": dict(job),
                "run": dict(run),
                "version": dict(version),
                "source": dict(source),
                "document": dict(document),
                "kb": dict(kb),
                "token": token,
            }

    async def step(self, tenant_id, work, state, progress, run_fields=None):
        async with self.database.transaction(tenant_id) as session:
            job = (
                (
                    await session.execute(
                        sa.select(t.jobs).where(t.jobs.c.id == work["job"]["id"]).with_for_update()
                    )
                )
                .mappings()
                .one()
            )
            if job["claim_token"] != work["token"] or job["status"] != "RUNNING":
                raise LostLease
            version = (
                (
                    await session.execute(
                        sa.select(t.versions).where(t.versions.c.id == work["version"]["id"])
                    )
                )
                .mappings()
                .one()
            )
            if version["current_ingestion_run_id"] != work["run"]["id"]:
                raise LostLease
            await session.execute(
                t.jobs.update()
                .where(t.jobs.c.id == job["id"])
                .values(
                    progress=progress,
                    lease_until=await tenant_now(session)
                    + timedelta(seconds=self.settings.ingestion_lease_seconds),
                )
            )
            await session.execute(
                t.ingestion_runs.update()
                .where(t.ingestion_runs.c.id == work["run"]["id"])
                .values(state=state, **(run_fields or {}))
            )
            await session.execute(
                t.versions.update()
                .where(t.versions.c.id == version["id"])
                .values(index_status=state)
            )

    async def process(self, tenant_id: UUID, job_id=None):
        work = await self.claim(tenant_id, job_id)
        if work is None:
            return False
        index = None
        try:
            version, run, source, kb = work["version"], work["run"], work["source"], work["kb"]
            fingerprint = sha256(
                canonical(
                    [
                        self.settings.embedding_url,
                        self.settings.embedding_port,
                        self.settings.embedding_model,
                        self.settings.embedding_dimension,
                    ]
                )
            )
            if (
                run["embedding_model"] != self.settings.embedding_model
                or run["collection_name"] != self.settings.milvus_collection
                or run["chunker_config"].get("provider_fingerprint") != fingerprint
            ):
                raise DocumentError("INGESTION_CONFIG_CHANGED")
            async with self.database.transaction(tenant_id) as session:
                profile = (
                    (
                        await session.execute(
                            sa.select(t.embedding_profiles).where(
                                t.embedding_profiles.c.collection_name
                                == self.settings.milvus_collection
                            )
                        )
                    )
                    .mappings()
                    .first()
                )
                if profile and (
                    profile["provider_fingerprint"] != fingerprint
                    or profile["region"] != kb["region"]
                ):
                    raise DocumentError("COLLECTION_PROFILE_MISMATCH")
                conflicting = await session.scalar(
                    sa.select(t.ingestion_runs.c.id)
                    .where(
                        t.ingestion_runs.c.collection_name == self.settings.milvus_collection,
                        sa.or_(
                            t.ingestion_runs.c.embedding_model != self.settings.embedding_model,
                            sa.and_(
                                t.ingestion_runs.c.chunker_config.has_key("provider_fingerprint"),
                                t.ingestion_runs.c.chunker_config["provider_fingerprint"].astext
                                != fingerprint,
                            ),
                        ),
                    )
                    .limit(1)
                )
                if conflicting:
                    raise DocumentError("COLLECTION_PROFILE_MISMATCH")
            if (
                kb["region"] != self.settings.embedding_region
                or version["classification"] > self.settings.embedding_max_classification
            ):
                raise DocumentError("EMBEDDING_POLICY_DENIED")
            if source["bucket"] != self.store.bucket or source["state"] != "STORED":
                raise DocumentError("SOURCE_STORAGE_MISMATCH")
            await self.step(tenant_id, work, "PARSING", 10)
            data = await run_in_threadpool(
                self.store.get,
                source["object_key"],
                self.settings.upload_max_bytes,
                source["object_version_id"],
            )
            if sha256(data) != version["content_sha256"] or sha256(data) != source["sha256"]:
                raise DocumentError("SOURCE_INTEGRITY_FAILED")
            # Parsing is bounded by ZIP expansion/file and extracted-character limits.
            blocks = await run_in_threadpool(
                parse_document,
                version["filename"],
                data,
                self.settings.upload_max_bytes,
                self.settings.document_max_extracted_chars,
            )
            chunks = chunk_blocks(
                blocks, size=run["chunker_config"]["size"], overlap=run["chunker_config"]["overlap"]
            )
            chunk_rows = [
                {
                    "id": uuid5(
                        NAMESPACE_URL, f"{run['id']}:{number}:{sha256(item['text_body'].encode())}"
                    ),
                    "tenant_id": tenant_id,
                    "version_id": version["id"],
                    "ingestion_run_id": run["id"],
                    "ordinal": number,
                    "text_sha256": sha256(item["text_body"].encode()),
                    **item,
                }
                for number, item in enumerate(chunks)
            ]
            async with self.database.transaction(tenant_id) as session:
                for offset in range(0, len(chunk_rows), 100):
                    statement = insert(t.chunks).values(chunk_rows[offset : offset + 100])
                    await session.execute(
                        statement.on_conflict_do_nothing(
                            index_elements=[
                                t.chunks.c.tenant_id,
                                t.chunks.c.ingestion_run_id,
                                t.chunks.c.ordinal,
                            ]
                        )
                    )
            await self.step(tenant_id, work, "EMBEDDING", 30)
            index = await run_in_threadpool(self.index_factory, self.settings)
            dimension = None
            for offset in range(0, len(chunk_rows), 16):
                batch = chunk_rows[offset : offset + 16]
                await self.step(
                    tenant_id, work, "EMBEDDING", 30 + int(50 * offset / len(chunk_rows))
                )
                vectors = await run_in_threadpool(
                    self.embedder, self.settings, [row["text_body"] for row in batch]
                )
                if dimension is None:
                    dimension = len(vectors[0])
                    async with self.database.transaction(tenant_id) as session:
                        await session.execute(
                            insert(t.embedding_profiles)
                            .values(
                                collection_name=self.settings.milvus_collection,
                                provider_fingerprint=fingerprint,
                                embedding_model=self.settings.embedding_model,
                                dimension=dimension,
                                region=kb["region"],
                            )
                            .on_conflict_do_nothing(
                                index_elements=[t.embedding_profiles.c.collection_name]
                            )
                        )
                        profile = (
                            (
                                await session.execute(
                                    sa.select(t.embedding_profiles).where(
                                        t.embedding_profiles.c.collection_name
                                        == self.settings.milvus_collection
                                    )
                                )
                            )
                            .mappings()
                            .one()
                        )
                        if (
                            profile["provider_fingerprint"] != fingerprint
                            or profile["dimension"] != dimension
                            or profile["region"] != kb["region"]
                        ):
                            raise DocumentError("COLLECTION_PROFILE_MISMATCH")
                    await run_in_threadpool(index.ensure, dimension)
                if len(vectors) != len(batch) or any(
                    len(vector) != dimension for vector in vectors
                ):
                    raise DocumentError("EMBEDDING_DIMENSION_MISMATCH")
                await self.step(tenant_id, work, "INDEXING", 80)
                rows = [
                    {
                        "chunk_id": str(row["id"]),
                        "tenant_id": str(tenant_id),
                        "version_id": str(version["id"]),
                        "ingestion_run_id": str(run["id"]),
                        "vector": vector,
                        "text": row["text_body"],
                    }
                    for row, vector in zip(batch, vectors, strict=True)
                ]
                await run_in_threadpool(index.upsert, rows)
            principal = SimpleNamespace(tenant_id=tenant_id, member_id=None)
            manifest = json.dumps(
                {
                    "parser": run["parser_version"],
                    "run_id": str(run["id"]),
                    "source_sha256": source["sha256"],
                    "chunks": [
                        dict(
                            item,
                            id=str(item["id"]),
                            tenant_id=str(tenant_id),
                            version_id=str(version["id"]),
                            ingestion_run_id=str(run["id"]),
                        )
                        for item in chunk_rows
                    ],
                },
                ensure_ascii=False,
            ).encode()
            prefix = (
                f"{kb['region']}/{tenant_id}/{kb['id']}/{work['document']['id']}/{version['id']}"
            )
            key = f"{prefix}/manifest/{run['id']}/{uuid4().hex}.json"
            manifest_id = await store_object(
                self.database,
                self.store,
                principal,
                key,
                manifest,
                "application/json",
                kb["region"],
            )
            await self.step(
                tenant_id,
                work,
                "INDEXING",
                95,
                {
                    "embedding_model": self.settings.embedding_model,
                    "embedding_dimension": dimension,
                    "collection_name": self.settings.milvus_collection,
                    "manifest_object_id": manifest_id,
                },
            )
            async with self.database.transaction(tenant_id) as session:
                job = (
                    (
                        await session.execute(
                            sa.select(t.jobs)
                            .where(t.jobs.c.id == work["job"]["id"])
                            .with_for_update()
                        )
                    )
                    .mappings()
                    .one()
                )
                version = (
                    (
                        await session.execute(
                            sa.select(t.versions)
                            .where(t.versions.c.id == version["id"])
                            .with_for_update()
                        )
                    )
                    .mappings()
                    .one()
                )
                if (
                    job["claim_token"] != work["token"]
                    or version["current_ingestion_run_id"] != run["id"]
                ):
                    raise LostLease
                status = (
                    "READY"
                    if version["review_status"] in {"SUBMITTED", "APPROVED"}
                    else "CANCELLED"
                )
                await session.execute(
                    t.ingestion_runs.update()
                    .where(t.ingestion_runs.c.id == run["id"])
                    .values(state=status, finished_at=await tenant_now(session))
                )
                await session.execute(
                    t.jobs.update()
                    .where(t.jobs.c.id == job["id"])
                    .values(
                        status="SUCCEEDED" if status == "READY" else "CANCELLED",
                        progress=100,
                        error_code=None,
                    )
                )
                await session.execute(
                    t.versions.update()
                    .where(t.versions.c.id == version["id"])
                    .values(
                        index_status="READY" if status == "READY" else "FAILED", error_code=None
                    )
                )
                await record(
                    session,
                    tenant_id,
                    None,
                    "ingestion.completed",
                    "version",
                    version["id"],
                    outcome=status,
                )
        except LostLease:
            pass
        except Exception as exc:
            logging.getLogger("jwm.worker").exception(
                "ingestion.failed",
                extra={
                    "fields": {
                        "tenant_id": str(tenant_id),
                        "job_id": str(work["job"]["id"]),
                        "error_type": type(exc).__name__,
                    }
                },
            )
            code = str(exc) if isinstance(exc, DocumentError) else "INGESTION_DEPENDENCY_FAILED"
            async with self.database.transaction(tenant_id) as session:
                job = (
                    (
                        await session.execute(
                            sa.select(t.jobs)
                            .where(t.jobs.c.id == work["job"]["id"])
                            .with_for_update()
                        )
                    )
                    .mappings()
                    .one()
                )
                if job["claim_token"] != work["token"]:
                    return True
                retry = (
                    not isinstance(exc, DocumentError)
                    and job["attempts"] < self.settings.ingestion_max_attempts
                )
                await session.execute(
                    t.jobs.update()
                    .where(t.jobs.c.id == job["id"])
                    .values(
                        status="RETRYING" if retry else "FAILED",
                        error_code=code,
                        next_retry_at=await tenant_now(session)
                        + timedelta(seconds=min(60, 2 ** job["attempts"])),
                        lease_until=None,
                    )
                )
                await session.execute(
                    t.ingestion_runs.update()
                    .where(t.ingestion_runs.c.id == work["run"]["id"])
                    .values(state="FAILED")
                )
                await session.execute(
                    t.versions.update()
                    .where(
                        t.versions.c.id == work["version"]["id"],
                        t.versions.c.current_ingestion_run_id == work["run"]["id"],
                    )
                    .values(index_status="FAILED", error_code=code)
                )
                await record(
                    session,
                    tenant_id,
                    None,
                    "ingestion.failed",
                    "version",
                    work["version"]["id"],
                    outcome="FAILED",
                    reason_code=code,
                )
        finally:
            if index:
                await run_in_threadpool(index.close)
        return True


async def dispatch(database, settings, *, celery_app=None):
    async with database.transaction() as session:
        tenant_ids = (
            await session.scalars(sa.select(t.tenants.c.id).where(t.tenants.c.status == "ACTIVE"))
        ).all()
    for tenant_id in tenant_ids:
        async with database.transaction(tenant_id) as session:
            now = await tenant_now(session)
            events = (
                (
                    await session.execute(
                        sa.select(t.outbox_events)
                        .join(t.jobs, t.jobs.c.id == t.outbox_events.c.job_id)
                        .where(
                            sa.or_(
                                sa.and_(
                                    t.jobs.c.status.in_(["PENDING", "RETRYING"]),
                                    t.jobs.c.next_retry_at <= now,
                                ),
                                sa.and_(t.jobs.c.status == "RUNNING", t.jobs.c.lease_until <= now),
                            ),
                            t.outbox_events.c.available_at <= now,
                            sa.or_(
                                t.outbox_events.c.dispatched_at.is_(None),
                                t.outbox_events.c.dispatched_at < now - timedelta(seconds=30),
                            ),
                        )
                        .with_for_update(skip_locked=True, of=t.outbox_events)
                        .limit(20)
                    )
                )
                .mappings()
                .all()
            )
            for event in events:
                job = (
                    (await session.execute(sa.select(t.jobs).where(t.jobs.c.id == event["job_id"])))
                    .mappings()
                    .one()
                )
                if job["status"] in {"SUCCEEDED", "FAILED", "CANCELLED"}:
                    continue
                if celery_app:
                    await run_in_threadpool(
                        celery_app.send_task,
                        "jwm.ingest",
                        args=[str(tenant_id), str(job["id"])],
                        queue=settings.redis_queue_name,
                    )
                await session.execute(
                    t.outbox_events.update()
                    .where(t.outbox_events.c.id == event["id"])
                    .values(dispatched_at=now, attempts=t.outbox_events.c.attempts + 1)
                )
    return tenant_ids
