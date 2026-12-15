"""Create a dedicated development namespace without changing the source .env."""

import argparse
import asyncio
import json
import secrets
from uuid import uuid4

import sqlalchemy as sa
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy.dialects.postgresql import insert

from app.core.config import PROJECT_ROOT, ConfigurationError, load_settings
from app.infrastructure import tables as t
from app.infrastructure.database import Database
from app.manage import alembic_upgrade, bootstrap_tenant, provision_runtime
from app.modules.identity.security import hasher
from app.modules.organization.service import rebuild_closure


async def setup(allow_plaintext=False):
    source = load_settings()
    runtime_file = PROJECT_ROOT / ".env.local"
    access_file = PROJECT_ROOT / "runtime/dev-access.json"
    access_file.parent.mkdir(parents=True, exist_ok=True)
    credentials = (
        json.loads(access_file.read_text())
        if access_file.exists()
        else {
            "admin": {"login_name": "admin", "password": secrets.token_urlsafe(18)},
            "employee": {"login_name": "employee", "password": secrets.token_urlsafe(18)},
        }
    )
    access_file.write_text(json.dumps(credentials, indent=2), encoding="utf-8")
    admin_settings = source.model_copy(
        update={
            "postgres_schema": "jwm_local",
            "postgres_ssl": "disable" if allow_plaintext else source.postgres_ssl,
        }
    )
    maintenance = Database(
        admin_settings.model_copy(update={"postgres_db": "postgres"}), migration=True
    )
    try:
        async with maintenance.engine.connect() as connection:
            exists = await connection.scalar(
                sa.text("SELECT 1 FROM pg_database WHERE datname=:name"),
                {"name": source.postgres_db},
            )
        if not exists:
            async with maintenance.engine.connect() as connection:
                connection = await connection.execution_options(isolation_level="AUTOCOMMIT")
                identifier = connection.dialect.identifier_preparer.quote(source.postgres_db)
                await connection.exec_driver_sql(f"CREATE DATABASE {identifier}")
    finally:
        await maintenance.close()
    admin = Database(admin_settings, migration=True)
    try:
        async with admin.engine.begin() as connection:
            await connection.execute(sa.schema.CreateSchema("jwm_local", if_not_exists=True))
            await connection.run_sync(alembic_upgrade)
            await connection.execute(
                insert(t.permissions).values(code="audit.evidence.read").on_conflict_do_nothing()
            )
        if runtime_file.exists():
            runtime = load_settings(runtime_file)
        else:
            runtime = source.model_copy(
                update={
                    "postgres_schema": "jwm_local",
                    "postgres_ssl": admin_settings.postgres_ssl,
                    "postgres_user": "jwm_local_app",
                    "postgres_password": SecretStr(secrets.token_hex(24)),
                    "database_enabled": True,
                    "minio_bucket": "jwm-local-documents",
                    "storage_enabled": True,
                    "minio_secure": source.minio_endpoint.startswith("https://")
                    if source.minio_endpoint
                    else True,
                    "milvus_collection": "jwm_local_chunks_v1",
                }
            )
            await provision_runtime(
                admin, runtime.postgres_user, runtime.postgres_password.get_secret_value()
            )
            lines = []
            for key, value in runtime.__dict__.items():
                if value is None or key.startswith("postgres_migration_"):
                    continue
                if isinstance(value, SecretStr):
                    value = value.get_secret_value()
                elif isinstance(value, bool):
                    value = str(value).lower()
                else:
                    value = str(value)
                lines.append(key.upper() + "=" + json.dumps(value))
            runtime_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        if runtime.audit_encryption_key is None:
            runtime.audit_encryption_key = SecretStr(Fernet.generate_key().decode())
            with runtime_file.open("a", encoding="utf-8") as file:
                file.write(
                    "AUDIT_ENCRYPTION_KEY="
                    + json.dumps(runtime.audit_encryption_key.get_secret_value())
                    + "\n"
                )
        async with admin.engine.begin() as connection:
            role = connection.dialect.identifier_preparer.quote(runtime.postgres_user)
            await connection.execute(
                sa.text(f"GRANT SELECT,INSERT ON embedding_profiles TO {role}")
            )
            names = ",".join(
                '"' + table.name + '"'
                for table in t.TENANT_TABLES
                if table.name not in {"audit_events", "review_events", "publication_events"}
            )
            await connection.execute(
                sa.text(f"GRANT SELECT,INSERT,UPDATE,DELETE ON {names} TO {role}")
            )
            await connection.execute(
                sa.text(f"GRANT SELECT,INSERT ON review_events,publication_events TO {role}")
            )
        async with admin.transaction() as session:
            tenant_id = await session.scalar(
                sa.select(t.tenants.c.id).where(t.tenants.c.code == "localgroup")
            )
        if tenant_id is None:
            created = await bootstrap_tenant(
                admin, "localgroup", "JWM 开发集团", "cn", "admin", credentials["admin"]["password"]
            )
            tenant_id = created["tenant_id"]
        async with admin.transaction(tenant_id) as session:
            admin_role = await session.scalar(
                sa.select(t.roles.c.id).where(
                    t.roles.c.code == "tenant-admin", t.roles.c.system_managed.is_(True)
                )
            )
            existing_permission = await session.scalar(
                sa.select(t.role_permissions.c.id).where(
                    t.role_permissions.c.role_id == admin_role,
                    t.role_permissions.c.permission_code == "audit.evidence.read",
                )
            )
            if admin_role and existing_permission is None:
                await session.execute(
                    t.role_permissions.insert().values(
                        tenant_id=tenant_id,
                        role_id=admin_role,
                        permission_code="audit.evidence.read",
                    )
                )
            admin_member = await session.scalar(
                sa.select(t.members.c.id)
                .select_from(t.members.join(t.users, t.members.c.user_id == t.users.c.id))
                .where(t.users.c.login_name == "admin")
            )
            company_id = await session.scalar(
                sa.select(t.companies.c.id).where(t.companies.c.code == "headquarters")
            )
            if company_id is None:
                company_id, department_id = uuid4(), uuid4()
                await session.execute(
                    t.companies.insert().values(
                        id=company_id,
                        tenant_id=tenant_id,
                        code="headquarters",
                        name="集团总部",
                        country_code="CN",
                        data_region="cn",
                    )
                )
                await session.execute(
                    t.departments.insert().values(
                        id=department_id,
                        tenant_id=tenant_id,
                        company_id=company_id,
                        code="knowledge",
                        name="知识管理部",
                    )
                )
                await rebuild_closure(session, t.companies, t.company_closure, tenant_id)
                await rebuild_closure(session, t.departments, t.department_closure, tenant_id)
            else:
                department_id = await session.scalar(
                    sa.select(t.departments.c.id)
                    .where(t.departments.c.company_id == company_id)
                    .limit(1)
                )
            employee = await session.scalar(
                sa.select(t.members.c.id)
                .select_from(t.members.join(t.users, t.users.c.id == t.members.c.user_id))
                .where(t.users.c.login_name == "employee")
            )
            if employee is None:
                user_id, employee = uuid4(), uuid4()
                await session.execute(
                    t.users.insert().values(
                        id=user_id,
                        login_name="employee",
                        password_hash=hasher.hash(credentials["employee"]["password"]),
                    )
                )
                await session.execute(
                    t.members.insert().values(
                        id=employee,
                        tenant_id=tenant_id,
                        user_id=user_id,
                        clearance_level=1,
                        allowed_regions=["cn"],
                    )
                )
                employee_role = await session.scalar(
                    sa.select(t.roles.c.id).where(t.roles.c.code == "employee")
                )
                await session.execute(
                    t.role_bindings.insert().values(
                        tenant_id=tenant_id,
                        member_id=employee,
                        role_id=employee_role,
                        scope_type="TENANT",
                    )
                )
                await session.execute(
                    t.assignments.insert().values(
                        tenant_id=tenant_id,
                        member_id=employee,
                        company_id=company_id,
                        department_id=department_id,
                    )
                )
            kb_id = await session.scalar(sa.select(t.knowledge_bases.c.id).limit(1))
            if kb_id is None:
                kb_id = uuid4()
                await session.execute(
                    t.knowledge_bases.insert().values(
                        id=kb_id,
                        tenant_id=tenant_id,
                        company_id=company_id,
                        owner_member_id=admin_member,
                        name="集团共享知识库",
                        region="cn",
                    )
                )
                for member_id in (admin_member, employee):
                    await session.execute(
                        t.kb_grants.insert().values(
                            tenant_id=tenant_id,
                            kb_id=kb_id,
                            member_id=member_id,
                            action="kb.read",
                            effect="ALLOW",
                        )
                    )
        credentials.update(
            tenant_id=str(tenant_id),
            company_id=str(company_id),
            department_id=str(department_id),
            kb_id=str(kb_id),
        )
        access_file.write_text(
            json.dumps(credentials, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        print(
            "Development database and restricted role ready. Credentials: runtime/dev-access.json"
        )
    finally:
        await admin.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--allow-plaintext", action="store_true")
    args = parser.parse_args()
    try:
        asyncio.run(setup(args.allow_plaintext))
    except Exception as exc:
        if isinstance(exc, ConfigurationError):
            raise SystemExit(str(exc)) from None
        raise SystemExit("Development setup failed: " + type(exc).__name__) from None
