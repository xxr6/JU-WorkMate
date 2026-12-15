"""Offline, resumable copy into a NEW hybrid collection; never delete the source."""

import argparse
import asyncio
from pathlib import Path
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from starlette.concurrency import run_in_threadpool

from app.core.config import load_settings
from app.infrastructure import tables as t
from app.infrastructure.database import Database
from app.infrastructure.vector_index import VectorIndex
from app.modules.audit.service import record
from app.modules.knowledge.service import canonical, sha256


async def backfill(settings, target_name, tenant_ids):
    target_settings = settings.model_copy(update={"milvus_collection": target_name})
    # Validate names through Settings; model_copy itself deliberately skips validation.
    target_settings = type(settings).model_validate(target_settings.model_dump())
    if target_name == settings.milvus_collection:
        raise ValueError("TARGET_MUST_BE_A_NEW_COLLECTION")
    if not tenant_ids:
        raise ValueError("TENANT_SCOPE_REQUIRED")
    database = Database(settings)
    source = target = None
    counts = {}
    try:
        async with database.transaction() as session:
            profile = (
                (
                    await session.execute(
                        sa.select(t.embedding_profiles).where(
                            t.embedding_profiles.c.collection_name == settings.milvus_collection
                        )
                    )
                )
                .mappings()
                .one()
            )
            fingerprint = sha256(
                canonical(
                    [
                        settings.embedding_url,
                        settings.embedding_port,
                        settings.embedding_model,
                        settings.embedding_dimension,
                    ]
                )
            )
            if profile["provider_fingerprint"] != fingerprint:
                raise ValueError("SOURCE_PROFILE_MISMATCH")
            existing = (
                (
                    await session.execute(
                        sa.select(t.embedding_profiles).where(
                            t.embedding_profiles.c.collection_name == target_name
                        )
                    )
                )
                .mappings()
                .first()
            )
            if existing and any(
                existing[key] != profile[key]
                for key in ("provider_fingerprint", "embedding_model", "dimension", "region")
            ):
                raise ValueError("TARGET_PROFILE_MISMATCH")
        source = await run_in_threadpool(VectorIndex, settings)
        target = await run_in_threadpool(VectorIndex, target_settings)
        await run_in_threadpool(target.ensure, profile["dimension"])
        for tenant_id in dict.fromkeys(tenant_ids):
            async with database.transaction(tenant_id) as session:
                pending = await session.scalar(
                    sa.select(sa.func.count())
                    .select_from(t.jobs)
                    .where(t.jobs.c.status.in_(["PENDING", "RETRYING", "RUNNING"]))
                )
                if pending:
                    raise ValueError("DRAIN_INGESTION_JOBS_BEFORE_BACKFILL")
            cursor, count = None, 0
            while True:
                async with database.transaction(tenant_id) as session:
                    query = (
                        sa.select(t.chunks)
                        .join(t.versions, t.chunks.c.version_id == t.versions.c.id)
                        .where(
                            t.chunks.c.tenant_id == tenant_id,
                            t.chunks.c.ingestion_run_id == t.versions.c.current_ingestion_run_id,
                            t.versions.c.index_status == "READY",
                        )
                        .order_by(t.chunks.c.id)
                        .limit(100)
                    )
                    if cursor:
                        query = query.where(t.chunks.c.id > cursor)
                    batch = (await session.execute(query)).mappings().all()
                if not batch:
                    break
                old = await run_in_threadpool(
                    source.client.get,
                    source.collection,
                    ids=[str(row["id"]) for row in batch],
                    output_fields=["vector", "tenant_id", "version_id", "ingestion_run_id"],
                    consistency_level="Strong",
                    timeout=30,
                )
                mapping = {row["chunk_id"]: row for row in old}
                rows = []
                for chunk in batch:
                    row = mapping.get(str(chunk["id"]))
                    if not row or any(
                        str(chunk[key]) != row[key]
                        for key in ("tenant_id", "version_id", "ingestion_run_id")
                    ):
                        raise ValueError("SOURCE_CHUNK_MISSING_OR_SCOPE_MISMATCH")
                    rows.append({**row, "text": chunk["text_body"]})
                await run_in_threadpool(target.upsert, rows)
                count += len(rows)
                cursor = batch[-1]["id"]
            counts[str(tenant_id)] = count
        async with database.transaction() as session:
            values = {
                key: profile[key]
                for key in ("provider_fingerprint", "embedding_model", "dimension", "region")
            }
            await session.execute(
                insert(t.embedding_profiles)
                .values(collection_name=target_name, **values)
                .on_conflict_do_nothing(index_elements=[t.embedding_profiles.c.collection_name])
            )
            actual = (
                (
                    await session.execute(
                        sa.select(t.embedding_profiles).where(
                            t.embedding_profiles.c.collection_name == target_name
                        )
                    )
                )
                .mappings()
                .one()
            )
            if any(actual[key] != value for key, value in values.items()):
                raise ValueError("TARGET_PROFILE_MISMATCH")
        for tenant_id in dict.fromkeys(tenant_ids):
            async with database.transaction(tenant_id) as session:
                await record(
                    session,
                    tenant_id,
                    None,
                    "index.hybrid.backfill",
                    "collection",
                    actual["id"],
                    reason_code="BM25_HYBRID",
                )
        return counts
    finally:
        for index in (source, target):
            if index:
                await run_in_threadpool(index.close)
        await database.engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--target-collection", required=True)
    parser.add_argument("--tenant-id", type=UUID, action="append", required=True)
    args = parser.parse_args()
    result = asyncio.run(
        backfill(load_settings(args.env_file), args.target_collection, args.tenant_id)
    )
    print("Hybrid backfill verified:", result)
    print("Source retained. Switch MILVUS_COLLECTION only after all tenants are copied.")


if __name__ == "__main__":
    main()
