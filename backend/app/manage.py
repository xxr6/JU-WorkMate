"""Offline provisioning only. Run with dedicated migration credentials."""

import argparse
import asyncio
import os
import re
from pathlib import Path
from uuid import UUID, uuid4

import sqlalchemy as sa
from alembic.config import Config
from starlette.concurrency import run_in_threadpool

from alembic import command
from app.core.config import ConfigurationError, load_settings
from app.infrastructure import tables as t
from app.infrastructure.database import Database
from app.modules.audit.service import record
from app.modules.identity.security import hasher


async def bootstrap_tenant(database, code, name, region, login_name, password):
    if len(password) < 12 or len(password) > 1024:
        raise ConfigurationError("Bootstrap password must contain 12–1024 characters")
    tenant_id, user_id, member_id = uuid4(), uuid4(), uuid4()
    encoded = await run_in_threadpool(hasher.hash, password)
    async with database.transaction(tenant_id) as session:
        await session.execute(
            t.tenants.insert().values(id=tenant_id, code=code, name=name, region=region)
        )
        existing = await session.scalar(
            sa.select(t.users.c.id).where(t.users.c.login_name == login_name)
        )
        if existing:
            # Never reset or silently link a global identity from tenant bootstrap.
            raise ConfigurationError("Bootstrap login already exists; no password was changed")
        await session.execute(
            t.users.insert().values(id=user_id, login_name=login_name, password_hash=encoded)
        )
        await session.execute(
            t.members.insert().values(
                id=member_id,
                tenant_id=tenant_id,
                user_id=user_id,
                clearance_level=3,
                allowed_regions=[region],
            )
        )
        seeded = {}
        for role_code, permissions in {
            "tenant-admin": t.PERMISSIONS,
            "employee": {
                "document.read",
                "document.metadata",
                "document.download",
                "document.upload",
                "kb.read",
            },
            "kb-admin": {
                "kb.manage",
                "policy.manage",
                "document.preview",
                "document.approve",
                "document.publish",
                "document.withdraw",
            },
            "auditor": {"audit.read"},
        }.items():
            role_id = uuid4()
            seeded[role_code] = role_id
            await session.execute(
                t.roles.insert().values(
                    id=role_id,
                    tenant_id=tenant_id,
                    code=role_code,
                    name=role_code,
                    system_managed=True,
                )
            )
            await session.execute(
                t.role_permissions.insert(),
                [
                    {"tenant_id": tenant_id, "role_id": role_id, "permission_code": value}
                    for value in sorted(permissions)
                ],
            )
        await session.execute(
            t.role_bindings.insert().values(
                tenant_id=tenant_id,
                member_id=member_id,
                role_id=seeded["tenant-admin"],
                scope_type="TENANT",
            )
        )
        await record(session, tenant_id, member_id, "tenant.bootstrap", "tenant", tenant_id)
    return {"tenant_id": tenant_id, "member_id": member_id, "user_id": user_id, "roles": seeded}


def alembic_upgrade(connection):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.attributes["connection"] = connection
    command.upgrade(config, "head")


async def provision_runtime(database, role, password):
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", role) or len(password) < 32:
        raise ConfigurationError("Invalid runtime role or weak JWM_RUNTIME_PASSWORD")
    schema = database.settings.postgres_schema
    async with database.engine.begin() as connection:
        exists = await connection.scalar(
            sa.text("SELECT 1 FROM pg_roles WHERE rolname=:role"), {"role": role}
        )
        if exists:
            raise ConfigurationError("Runtime role already exists; refusing to change it")
        quoted = await connection.scalar(
            sa.text("SELECT quote_literal(:password)"), {"password": password}
        )
        await connection.exec_driver_sql(
            f'CREATE ROLE "{role}" LOGIN NOSUPERUSER NOBYPASSRLS '
            f"NOCREATEDB NOCREATEROLE NOINHERIT PASSWORD {quoted}"
        )
        await connection.execute(sa.text(f'GRANT USAGE ON SCHEMA "{schema}" TO "{role}"'))
        mutable = [
            table.name
            for table in t.TENANT_TABLES
            if table.name not in {"audit_events", "review_events", "publication_events"}
        ]
        names = ",".join(f'"{name}"' for name in mutable)
        await connection.execute(
            sa.text(
                f'GRANT SELECT,INSERT,UPDATE,DELETE ON {names},users,login_attempts TO "{role}"'
            )
        )
        await connection.execute(
            sa.text(f'GRANT SELECT ON tenants,permissions,alembic_version TO "{role}"')
        )
        await connection.execute(sa.text(f'GRANT UPDATE(policy_epoch) ON tenants TO "{role}"'))
        await connection.execute(sa.text(f'GRANT INSERT,SELECT ON audit_events TO "{role}"'))
        await connection.execute(
            sa.text(
                f"GRANT INSERT,SELECT ON review_events,publication_events,"
                f'embedding_profiles TO "{role}"'
            )
        )


async def execute(args):
    settings = load_settings(args.env_file)
    database = Database(settings, migration=True)
    try:
        if args.command == "migrate":
            async with database.engine.begin() as connection:
                await connection.execute(
                    sa.schema.CreateSchema(settings.postgres_schema, if_not_exists=True)
                )
                await connection.run_sync(alembic_upgrade)
            print("Migration complete.")
        elif args.command == "provision-runtime":
            await provision_runtime(database, args.role, os.environ.get("JWM_RUNTIME_PASSWORD", ""))
            print("Runtime role created. Configure POSTGRES_USER/PASSWORD for the API separately.")
        elif args.command == "link-member":
            async with database.transaction(args.tenant_id) as session:
                tenant = await session.scalar(
                    sa.select(t.tenants.c.id)
                    .where(t.tenants.c.id == args.tenant_id)
                    .with_for_update()
                )
                user = await session.scalar(
                    sa.select(t.users.c.id).where(t.users.c.id == args.user_id)
                )
                if not tenant or not user:
                    raise ConfigurationError("Tenant or global user does not exist")
                member_id = uuid4()
                await session.execute(
                    t.members.insert().values(
                        id=member_id,
                        tenant_id=args.tenant_id,
                        user_id=args.user_id,
                        clearance_level=args.clearance,
                        allowed_regions=args.region,
                    )
                )
                await session.execute(
                    t.tenants.update()
                    .where(t.tenants.c.id == args.tenant_id)
                    .values(policy_epoch=t.tenants.c.policy_epoch + 1)
                )
                await record(
                    session, args.tenant_id, None, "member.offline_link", "member", member_id
                )
            print("Member linked without changing credentials or copying roles:", member_id)
        else:
            if not re.fullmatch(r"[a-z0-9_.@-]{3,128}", args.login):
                raise ConfigurationError("Invalid bootstrap login")
            result = await bootstrap_tenant(
                database,
                args.code,
                args.name,
                args.region,
                args.login,
                os.environ.get("JWM_BOOTSTRAP_PASSWORD", ""),
            )
            print("Tenant created:", result["tenant_id"], "Admin member:", result["member_id"])
    finally:
        await database.close()


def main():
    parser = argparse.ArgumentParser(description="Offline P2 database administration")
    from app.core.config import PROJECT_ROOT

    parser.add_argument("--env-file", type=Path, default=PROJECT_ROOT / ".env")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate")
    role = commands.add_parser("provision-runtime")
    role.add_argument("--role", required=True)
    link = commands.add_parser("link-member")
    link.add_argument("--tenant-id", type=UUID, required=True)
    link.add_argument("--user-id", type=UUID, required=True)
    link.add_argument("--clearance", type=int, choices=range(4), default=0)
    link.add_argument("--region", action="append", required=True)
    bootstrap = commands.add_parser("bootstrap-tenant")
    for flag in ("code", "name", "region", "login"):
        bootstrap.add_argument(f"--{flag}", required=True)
    args = parser.parse_args()
    try:
        asyncio.run(execute(args))
    except ConfigurationError as exc:
        parser.exit(2, f"Configuration error: {exc}\n")
    except Exception:
        # DB driver messages/SQL may contain provisioning secrets. Never print exception details.
        parser.exit(
            2, "Database operation failed; check configuration and migration credentials.\n"
        )


if __name__ == "__main__":
    main()
