"""Explicit orphan-object reconciliation. Dry-run by default; retain audit metadata."""

import argparse
import asyncio
from datetime import timedelta
from pathlib import Path

import sqlalchemy as sa
from starlette.concurrency import run_in_threadpool

from app.core.config import PROJECT_ROOT, load_settings
from app.infrastructure import tables as t
from app.infrastructure.database import Database, tenant_now
from app.infrastructure.storage import ObjectStore
from app.modules.audit.service import record


async def reconcile(database, store, *, apply=False, minimum_age_hours=24):
    if minimum_age_hours < 24:
        raise ValueError("Orphan retention must be at least 24 hours")
    count = 0
    async with database.transaction() as session:
        tenants = (await session.scalars(sa.select(t.tenants.c.id))).all()
    for tenant_id in tenants:
        async with database.transaction(tenant_id) as session:
            obj = t.storage_objects
            rows = (
                (
                    await session.execute(
                        sa.select(obj)
                        .where(
                            obj.c.created_at
                            < await tenant_now(session) - timedelta(hours=minimum_age_hours),
                            obj.c.state != "DELETED",
                            obj.c.bucket == store.bucket,
                            ~sa.exists(
                                sa.select(1).where(t.versions.c.source_object_id == obj.c.id)
                            ),
                            ~sa.exists(
                                sa.select(1).where(
                                    t.ingestion_runs.c.manifest_object_id == obj.c.id
                                )
                            ),
                        )
                        .with_for_update(skip_locked=True)
                        .limit(100)
                    )
                )
                .mappings()
                .all()
            )
            count += len(rows)
            if apply:
                for row in rows:
                    await run_in_threadpool(
                        store.remove, row["object_key"], row["object_version_id"]
                    )
                    await session.execute(
                        obj.update().where(obj.c.id == row["id"]).values(state="DELETED")
                    )
                    await record(
                        session, tenant_id, None, "storage.orphan_cleanup", "object", row["id"]
                    )
    return count


async def main(args):
    settings = load_settings(args.env_file)
    database = Database(settings)
    try:
        await database.check_runtime()
        count = await reconcile(database, ObjectStore(settings), apply=args.apply)
        print("Eligible orphan objects:", count, "Mode:", "apply" if args.apply else "dry-run")
    finally:
        await database.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path, default=PROJECT_ROOT / ".env.local")
    parser.add_argument("--apply", action="store_true")
    asyncio.run(main(parser.parse_args()))
