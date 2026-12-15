"""Opt-in PostgreSQL integration isolation; no credentials enter test reports."""

import asyncio
import os
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa
from alembic.config import Config
from dotenv import dotenv_values
from pydantic import SecretStr

from alembic import command
from app.core.config import PROJECT_ROOT, Settings
from app.infrastructure.database import Database


def admin_settings(schema):
    # Select only PG keys. Unrelated conflicting provider keys do not affect isolated DB tests.
    values = dotenv_values(PROJECT_ROOT / ".env")
    selected = {
        key.lower(): value
        for key, value in values.items()
        if key.lower()
        in {
            "postgres_host",
            "postgres_port",
            "postgres_db",
            "postgres_user",
            "postgres_password",
            "postgres_ssl",
        }
    }
    if os.getenv("JWM_TEST_PG_SSL"):
        selected["postgres_ssl"] = os.environ["JWM_TEST_PG_SSL"]
    if os.getenv("JWM_TEST_PG_DATABASE"):
        selected["postgres_db"] = os.environ["JWM_TEST_PG_DATABASE"]
    return Settings(
        _env_file=None,
        **selected,
        postgres_schema=schema,
        jwt_secret=SecretStr("integration-only-" + "x" * 40),
        database_enabled=True,
    )


def run_migrations(connection):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.attributes["connection"] = connection
    command.upgrade(config, "head")


async def prepare():
    suffix = uuid4().hex[:16]
    schema, role = f"jwm_test_{suffix}", f"jwm_test_{suffix}_app"
    settings = admin_settings(schema)
    admin = Database(settings, migration=True)
    try:
        async with admin.engine.begin() as connection:
            await connection.execute(sa.schema.CreateSchema(schema))
            await connection.execute(
                sa.text(
                    f'CREATE ROLE "{role}" NOLOGIN NOSUPERUSER '
                    "NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT"
                )
            )
            await connection.run_sync(run_migrations)
            await grant_runtime(connection, schema, role)
    except Exception as exc:
        original = getattr(exc, "orig", exc)
        diagnostic = str(original)
        for value in dotenv_values(PROJECT_ROOT / ".env").values():
            if value and len(value) >= 4:
                diagnostic = diagnostic.replace(value, "[CONFIGURED]")
        print("Isolated setup diagnostic:", type(original).__name__, diagnostic[:600])
        await cleanup(admin, schema, role)
        raise RuntimeError(
            "PostgreSQL integration setup failed; inspect safe server diagnostics"
        ) from None
    return admin, Database(settings, test_role=role), schema, role


async def grant_runtime(connection, schema, role):
    await connection.execute(sa.text(f'GRANT USAGE ON SCHEMA "{schema}" TO "{role}"'))
    await connection.execute(
        sa.text(f'GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA "{schema}" TO "{role}"')
    )
    await connection.execute(sa.text(f'REVOKE UPDATE,DELETE ON audit_events FROM "{role}"'))
    await connection.execute(
        sa.text(f'REVOKE INSERT,UPDATE,DELETE ON tenants,permissions,alembic_version FROM "{role}"')
    )
    # Runtime may advance policy_epoch but cannot change tenant identity or status.
    await connection.execute(sa.text(f'GRANT UPDATE(policy_epoch) ON tenants TO "{role}"'))


async def cleanup(admin, schema, role):
    if not schema.startswith("jwm_test_") or not role.startswith("jwm_test_"):
        raise RuntimeError("Refusing unsafe test cleanup")
    async with admin.engine.begin() as connection:
        await connection.execute(sa.schema.DropSchema(schema, cascade=True, if_exists=True))
        await connection.execute(sa.text(f'DROP ROLE IF EXISTS "{role}"'))
    await admin.close()


if __name__ == "__main__":

    async def probe():
        admin = Database(admin_settings("jwm_probe"), migration=True)
        try:
            async with admin.engine.connect() as connection:
                row = (
                    (
                        await connection.execute(
                            sa.text(
                                "SELECT current_setting('server_version_num') AS version, "
                                "rolsuper, rolcreaterole FROM pg_roles WHERE rolname=current_user"
                            )
                        )
                    )
                    .mappings()
                    .one()
                )
                print(dict(row))
        except Exception as exc:
            message = str(exc).lower()
            print(
                "PostgreSQL probe failed:",
                type(exc).__name__,
                "ssl_related=" + str("ssl" in message),
                "refused=" + str("refused" in message),
                "timeout=" + str("timeout" in message),
            )
        finally:
            await admin.close()

    asyncio.run(probe())
