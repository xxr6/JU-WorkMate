"""Provision an empty second tenant in the dedicated local schema for browser isolation QA."""

import asyncio
import json
import secrets

import sqlalchemy as sa

from app.core.config import PROJECT_ROOT, load_settings
from app.infrastructure import tables as t
from app.infrastructure.database import Database
from app.manage import bootstrap_tenant


async def main():
    runtime = load_settings(PROJECT_ROOT / ".env.local")
    if runtime.postgres_schema != "jwm_local" or runtime.is_production:
        raise SystemExit("Only the isolated local development schema is supported")
    source = load_settings()
    settings = source.model_copy(
        update={"postgres_schema": runtime.postgres_schema, "postgres_ssl": runtime.postgres_ssl}
    )
    database = Database(settings, migration=True)
    path = PROJECT_ROOT / "runtime/tenant-switch-access.json"
    try:
        async with database.transaction() as session:
            existing = await session.scalar(
                sa.select(t.tenants.c.id).where(t.tenants.c.code == "local-ui-isolation")
            )
        if existing:
            if not path.exists():
                raise SystemExit("Fixture exists but its credential file is missing")
            print("Local isolation tenant already provisioned")
            return
        credentials = {
            "login_name": "local-ui-" + secrets.token_hex(5),
            "password": secrets.token_urlsafe(24),
        }
        result = await bootstrap_tenant(
            database,
            "local-ui-isolation",
            "P5 租户隔离验收空间",
            "cn",
            credentials["login_name"],
            credentials["password"],
        )
        path.write_text(
            json.dumps({"tenant_id": str(result["tenant_id"]), **credentials}), encoding="utf-8"
        )
        print("Empty local tenant ready; credentials stored only under ignored runtime/")
    finally:
        await database.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        raise SystemExit("Isolation fixture failed: " + type(exc).__name__) from None
