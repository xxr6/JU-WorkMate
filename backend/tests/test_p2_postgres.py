"""Real PostgreSQL tests, opt in with JWM_TEST_POSTGRES=1."""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from pg_support import cleanup, prepare
from sqlalchemy.exc import DBAPIError

from app.infrastructure import tables as t
from app.main import create_app
from app.manage import bootstrap_tenant
from app.modules.authorization.policy import document_query
from app.modules.identity.service import Principal

pytestmark = pytest.mark.skipif(
    os.getenv("JWM_TEST_POSTGRES") != "1",
    reason="Set JWM_TEST_POSTGRES=1 for isolated real PostgreSQL tests",
)
PASSWORD = "P2-integration-password!"


def run(awaitable):
    return asyncio.run(awaitable)


@pytest.fixture(scope="module")
def pg():
    admin, runtime, schema, role = run(prepare())
    try:
        yield admin, runtime
    finally:
        run(runtime.close())
        run(cleanup(admin, schema, role))


@pytest.fixture
def world(pg):
    admin, runtime = pg

    async def seed():
        suffix = uuid4().hex[:10]
        a = await bootstrap_tenant(admin, "a" + suffix, "Group A", "cn", "a" + suffix, PASSWORD)
        b = await bootstrap_tenant(admin, "b" + suffix, "Group B", "cn", "b" + suffix, PASSWORD)
        a["login"] = "a" + suffix
        b["login"] = "b" + suffix
        company, department, child, position, kb, doc, version = [uuid4() for _ in range(7)]
        async with admin.transaction(a["tenant_id"]) as session:
            await session.execute(
                t.companies.insert().values(
                    id=company,
                    tenant_id=a["tenant_id"],
                    code="co",
                    name="Company",
                    country_code="CN",
                    data_region="cn",
                )
            )
            for node, parent, code in [(department, None, "dep"), (child, department, "child")]:
                await session.execute(
                    t.departments.insert().values(
                        id=node,
                        tenant_id=a["tenant_id"],
                        company_id=company,
                        parent_id=parent,
                        code=code,
                        name=code,
                    )
                )
            await session.execute(
                t.company_closure.insert().values(
                    tenant_id=a["tenant_id"], ancestor_id=company, descendant_id=company, depth=0
                )
            )
            await session.execute(
                t.department_closure.insert(),
                [
                    {"tenant_id": a["tenant_id"], "ancestor_id": x, "descendant_id": y, "depth": z}
                    for x, y, z in [
                        (department, department, 0),
                        (child, child, 0),
                        (department, child, 1),
                    ]
                ],
            )
            await session.execute(
                t.positions.insert().values(
                    id=position,
                    tenant_id=a["tenant_id"],
                    company_id=company,
                    code="executive",
                    name="Executive",
                )
            )
            await session.execute(
                t.assignments.insert().values(
                    tenant_id=a["tenant_id"],
                    member_id=a["member_id"],
                    company_id=company,
                    department_id=child,
                    position_id=position,
                )
            )
            await session.execute(
                t.knowledge_bases.insert().values(
                    id=kb,
                    tenant_id=a["tenant_id"],
                    company_id=company,
                    owner_member_id=a["member_id"],
                    name="KB",
                    region="cn",
                )
            )
            await session.execute(
                t.kb_grants.insert().values(
                    tenant_id=a["tenant_id"],
                    kb_id=kb,
                    member_id=a["member_id"],
                    effect="ALLOW",
                    action="kb.read",
                )
            )
            await session.execute(
                t.documents.insert().values(
                    id=doc,
                    tenant_id=a["tenant_id"],
                    kb_id=kb,
                    owner_member_id=a["member_id"],
                    owning_company_id=company,
                    owning_department_id=department,
                    title="protected",
                )
            )
            await session.execute(
                t.versions.insert().values(
                    id=version,
                    tenant_id=a["tenant_id"],
                    document_id=doc,
                    version_no=1,
                    classification=0,
                    visibility="TENANT",
                    review_status="APPROVED",
                    index_status="READY",
                )
            )
            run_id = uuid4()
            await session.execute(
                t.ingestion_runs.insert().values(
                    id=run_id,
                    tenant_id=a["tenant_id"],
                    version_id=version,
                    generation=1,
                    state="READY",
                    chunker_config={"size": 1600, "overlap": 150},
                )
            )
            await session.execute(
                t.versions.update()
                .where(t.versions.c.id == version)
                .values(current_ingestion_run_id=run_id)
            )
            await session.execute(
                t.documents.update()
                .where(t.documents.c.id == doc)
                .values(current_version_id=version)
            )
        return {
            "a": a,
            "b": b,
            "company": company,
            "department": department,
            "child": child,
            "position": position,
            "kb": kb,
            "doc": doc,
            "version": version,
        }

    return run(seed())


def client_for(pg, world):
    runtime = pg[1]
    settings = runtime.settings.model_copy(update={"log_dir": runtime.settings.log_dir / "p2-test"})
    return TestClient(create_app(settings, database=runtime))


def login(client, world, group="a"):
    identity = world[group]
    response = client.post(
        "/api/v1/auth/login",
        json={
            "tenant_id": str(identity["tenant_id"]),
            "login_name": identity["login"],
            "password": PASSWORD,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def auth(pair, revision=None):
    result = {"Authorization": "Bearer " + pair["access_token"]}
    if revision is not None:
        result["If-Match"] = str(revision)
    return result


def test_runtime_role_and_rls_no_context_cross_tenant_and_fk(pg, world):
    _, runtime = pg
    run(runtime.check_runtime())

    async def assertions():
        async with runtime.transaction() as session:
            assert (await session.scalars(sa.select(t.companies.c.id))).all() == []
        async with runtime.transaction(world["b"]["tenant_id"]) as session:
            assert (await session.scalars(sa.select(t.companies.c.id))).all() == []
        with pytest.raises(DBAPIError):
            async with runtime.transaction(world["a"]["tenant_id"]) as session:
                await session.execute(
                    t.positions.insert().values(
                        tenant_id=world["b"]["tenant_id"],
                        company_id=world["company"],
                        code="bad",
                        name="bad",
                    )
                )
        with pytest.raises(DBAPIError):
            async with runtime.transaction(world["b"]["tenant_id"]) as session:
                await session.execute(
                    t.positions.insert().values(
                        tenant_id=world["b"]["tenant_id"],
                        company_id=world["company"],
                        code="bad",
                        name="bad",
                    )
                )
        # A subsequent connection/transaction receives no tenant context from prior work.
        async with runtime.transaction() as session:
            assert await session.scalar(sa.select(sa.func.count()).select_from(t.positions)) == 0

    run(assertions())


def test_login_refresh_replay_logout_and_tenant_header(pg, world):
    with client_for(pg, world) as client:
        pair = login(client, world)
        assert client.get("/api/v1/me", headers=auth(pair)).status_code == 200
        wrong = auth(pair) | {"X-Tenant-ID": str(world["b"]["tenant_id"])}
        assert client.get("/api/v1/me", headers=wrong).status_code == 401
        refreshed = client.post(
            "/api/v1/auth/refresh", json={"refresh_token": pair["refresh_token"]}
        )
        assert refreshed.status_code == 200
        assert client.get("/api/v1/me", headers=auth(pair)).status_code == 401
        new_pair = refreshed.json()
        assert client.get("/api/v1/me", headers=auth(new_pair)).status_code == 200
        assert (
            client.post(
                "/api/v1/auth/refresh", json={"refresh_token": pair["refresh_token"]}
            ).status_code
            == 401
        )
        assert client.get("/api/v1/me", headers=auth(new_pair)).status_code == 401
        pair = login(client, world)
        assert client.post("/api/v1/auth/logout", headers=auth(pair)).status_code == 200
        assert client.get("/api/v1/me", headers=auth(pair)).status_code == 401
        assert (
            client.post(
                "/api/v1/auth/refresh", json={"refresh_token": pair["refresh_token"]}
            ).status_code
            == 401
        )


def test_unknown_refresh_secret_does_not_revoke_valid_session(pg, world):
    with client_for(pg, world) as client:
        pair = login(client, world)
        tenant, sid, _ = pair["refresh_token"].split(".")
        forged = f"{tenant}.{sid}." + "x" * 64
        assert (
            client.post("/api/v1/auth/refresh", json={"refresh_token": forged}).status_code == 401
        )
        assert client.get("/api/v1/me", headers=auth(pair)).status_code == 200


def test_jwt_algorithm_claims_and_expiry(pg, world):
    settings = pg[1].settings
    with client_for(pg, world) as client:
        pair = login(client, world)
        claims = jwt.decode(
            pair["access_token"],
            settings.jwt_secret.get_secret_value(),
            algorithms=["HS256"],
            audience=settings.jwt_audience,
        )
        variants = [
            claims | {"exp": 1},
            claims | {"aud": "wrong"},
            claims | {"typ": "refresh"},
            {key: value for key, value in claims.items() if key != "sid"},
        ]
        for payload in variants:
            encoded = jwt.encode(payload, settings.jwt_secret.get_secret_value(), algorithm="HS256")
            assert (
                client.get("/api/v1/me", headers={"Authorization": "Bearer " + encoded}).status_code
                == 401
            )
        assert (
            client.get(
                "/api/v1/me",
                headers={"Authorization": "Bearer " + jwt.encode(claims, "", algorithm="none")},
            ).status_code
            == 401
        )


@pytest.mark.parametrize(
    "update,allowed",
    [
        ({"visibility": "TENANT"}, True),
        ({"visibility": "PRIVATE"}, True),
        ({"visibility": "TARGETED"}, False),
        ({"visibility": "DEPARTMENT", "include_descendants": False}, False),
        ({"visibility": "DEPARTMENT", "include_descendants": True}, True),
        ({"review_status": "SUBMITTED"}, False),
        ({"index_status": "PENDING"}, False),
        ({"effective_until": datetime.now(UTC) - timedelta(minutes=1)}, False),
        ({"effective_from": datetime.now(UTC) + timedelta(days=1)}, False),
        ({"abac_rules": {"allowed_regions": ["eu"]}}, False),
        ({"abac_rules": {"required_position_ids": [str(uuid4())]}}, False),
        ({"abac_rules": {"unexpected": True}}, False),
    ],
)
def test_document_policy_matrix(pg, world, update, allowed):
    async def change():
        async with pg[0].transaction(world["a"]["tenant_id"]) as session:
            await session.execute(
                t.versions.update().where(t.versions.c.id == world["version"]).values(**update)
            )

    run(change())
    with client_for(pg, world) as client:
        pair = login(client, world)
        response = client.post(
            "/api/v1/authorization/check",
            headers=auth(pair),
            json={"document_id": str(world["doc"])},
        )
        assert response.status_code == 200, response.text
        assert response.json() == {"allowed": allowed}
        other = login(client, world, "b")
        assert client.post(
            "/api/v1/authorization/check",
            headers=auth(other),
            json={"document_id": str(world["doc"])},
        ).json() == {"allowed": False}


def test_acl_deny_overrides_allow_and_kb_gate(pg, world):
    async def add(effect, table=t.version_grants):
        async with pg[0].transaction(world["a"]["tenant_id"]) as session:
            resource = (
                {"version_id": world["version"]}
                if table is t.version_grants
                else {"kb_id": world["kb"]}
            )
            await session.execute(
                table.insert().values(
                    tenant_id=world["a"]["tenant_id"],
                    member_id=world["a"]["member_id"],
                    effect=effect,
                    action="document.read" if table is t.version_grants else "kb.read",
                    **resource,
                )
            )

    run(add("ALLOW"))
    run(add("DENY"))
    with client_for(pg, world) as client:
        pair = login(client, world)
        assert client.post(
            "/api/v1/authorization/check",
            headers=auth(pair),
            json={"document_id": str(world["doc"])},
        ).json() == {"allowed": False}

    async def clear_version():
        async with pg[0].transaction(world["a"]["tenant_id"]) as session:
            await session.execute(t.version_grants.delete())

    run(clear_version())
    run(add("DENY", t.kb_grants))
    with client_for(pg, world) as client:
        pair = login(client, world)
        assert client.post(
            "/api/v1/authorization/check",
            headers=auth(pair),
            json={"document_id": str(world["doc"])},
        ).json() == {"allowed": False}


def test_organization_mutations_cycle_cas_and_last_admin(pg, world):
    with client_for(pg, world) as client:
        pair = login(client, world)
        assert client.get("/api/v1/health/ready").json()["scope"] == "identity_database"
        response = client.post(
            "/api/v1/departments",
            headers=auth(pair, 1),
            json={
                "company_id": str(world["company"]),
                "parent_id": str(world["child"]),
                "code": "grandchild",
                "name": "Grandchild",
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["revision"] == 2
        stale = client.post(
            "/api/v1/departments",
            headers=auth(pair, 1),
            json={"company_id": str(world["company"]), "code": "stale", "name": "Stale"},
        )
        assert stale.status_code == 409
        cycle = client.post(
            f"/api/v1/departments/{world['department']}/move",
            headers=auth(pair, 2),
            json={"parent_id": str(world["child"])},
        )
        assert cycle.status_code == 409
        disable = client.put(
            f"/api/v1/members/{world['a']['member_id']}",
            headers=auth(pair, 2),
            json={"status": "DISABLED", "clearance_level": 3, "allowed_regions": ["cn"]},
        )
        assert disable.status_code == 409
        assert client.get("/api/v1/me", headers=auth(pair)).status_code == 200


def test_audit_append_only_and_lists_match_point_check(pg, world):
    principal = Principal(
        world["a"]["tenant_id"], world["a"]["member_id"], world["a"]["user_id"], uuid4(), 3, ("cn",)
    )

    async def assertions():
        async with pg[1].transaction(principal.tenant_id) as session:
            ids = (await session.scalars(document_query(principal))).all()
            assert ids == [world["doc"]]
        with pytest.raises(DBAPIError):
            async with pg[1].transaction(principal.tenant_id) as session:
                await session.execute(t.audit_events.delete())

    run(assertions())


@pytest.mark.parametrize(
    "restriction",
    [
        "clearance",
        "region",
        "no_rbac",
        "expired_assignment",
        "private_nonowner",
        "withdrawn",
        "no_kb_grant",
    ],
)
def test_mandatory_gates_cannot_be_bypassed_by_document_acl(pg, world, restriction):
    async def change():
        async with pg[0].transaction(world["a"]["tenant_id"]) as session:
            await session.execute(
                t.version_grants.insert().values(
                    tenant_id=world["a"]["tenant_id"],
                    version_id=world["version"],
                    member_id=world["a"]["member_id"],
                    action="document.read",
                    effect="ALLOW",
                )
            )
            if restriction == "clearance":
                await session.execute(
                    t.members.update()
                    .where(t.members.c.id == world["a"]["member_id"])
                    .values(clearance_level=0)
                )
                await session.execute(
                    t.versions.update()
                    .where(t.versions.c.id == world["version"])
                    .values(classification=3)
                )
            elif restriction == "region":
                await session.execute(
                    t.members.update()
                    .where(t.members.c.id == world["a"]["member_id"])
                    .values(allowed_regions=["eu"])
                )
            elif restriction == "no_rbac":
                await session.execute(t.role_bindings.delete())
            elif restriction == "expired_assignment":
                await session.execute(
                    t.assignments.update().values(ends_at=datetime.now(UTC) - timedelta(minutes=1))
                )
                await session.execute(
                    t.versions.update()
                    .where(t.versions.c.id == world["version"])
                    .values(abac_rules={"required_position_ids": [str(world["position"])]})
                )
            elif restriction == "private_nonowner":
                await session.execute(
                    t.versions.update()
                    .where(t.versions.c.id == world["version"])
                    .values(visibility="PRIVATE")
                )
                # Another valid member owns it; PRIVATE ignores an ACL ALLOW to the caller.
                new_member, new_user = uuid4(), uuid4()
                await session.execute(
                    t.users.insert().values(
                        id=new_user, login_name="other" + uuid4().hex, password_hash="not-loginable"
                    )
                )
                await session.execute(
                    t.members.insert().values(
                        id=new_member,
                        tenant_id=world["a"]["tenant_id"],
                        user_id=new_user,
                        allowed_regions=["cn"],
                    )
                )
                await session.execute(
                    t.documents.update()
                    .where(t.documents.c.id == world["doc"])
                    .values(owner_member_id=new_member)
                )
            elif restriction == "withdrawn":
                await session.execute(
                    t.documents.update()
                    .where(t.documents.c.id == world["doc"])
                    .values(current_version_id=None)
                )
            else:
                await session.execute(t.kb_grants.delete())

    run(change())
    with client_for(pg, world) as client:
        pair = login(client, world)
        response = client.post(
            "/api/v1/authorization/check",
            headers=auth(pair),
            json={"document_id": str(world["doc"])},
        )
        assert response.status_code == 200, response.text
        assert response.json() == {"allowed": False}


def test_end_to_end_employee_role_acl_and_draft_policy_management(pg, world):
    with client_for(pg, world) as client:
        admin = login(client, world)
        employee_name = "employee" + uuid4().hex[:10]
        response = client.post(
            "/api/v1/members",
            headers=auth(admin, 1),
            json={
                "login_name": employee_name,
                "password": PASSWORD,
                "clearance_level": 0,
                "allowed_regions": ["cn"],
            },
        )
        assert response.status_code == 200, response.text
        member_id = response.json()["id"]
        pair_response = client.post(
            "/api/v1/auth/login",
            json={
                "tenant_id": str(world["a"]["tenant_id"]),
                "login_name": employee_name,
                "password": PASSWORD,
            },
        )
        assert pair_response.status_code == 200
        employee = pair_response.json()
        assert (
            client.post(
                "/api/v1/roles",
                headers=auth(employee, 2),
                json={"code": "escalation", "name": "Escalation", "permissions": ["role.manage"]},
            ).status_code
            == 403
        )
        response = client.post(
            "/api/v1/role-bindings",
            headers=auth(admin, 2),
            json={
                "member_id": member_id,
                "role_id": str(world["a"]["roles"]["employee"]),
                "scope_type": "TENANT",
            },
        )
        assert response.status_code == 200, response.text
        # Existing access token sees new role immediately, but KB ACL still blocks the document.
        assert client.post(
            "/api/v1/authorization/check",
            headers=auth(employee),
            json={"document_id": str(world["doc"])},
        ).json() == {"allowed": False}
        response = client.post(
            f"/api/v1/knowledge-bases/{world['kb']}/grants",
            headers=auth(admin, 3),
            json={"member_id": member_id, "effect": "ALLOW"},
        )
        assert response.status_code == 200, response.text
        assert client.post(
            "/api/v1/authorization/check",
            headers=auth(employee),
            json={"document_id": str(world["doc"])},
        ).json() == {"allowed": True}
        assert client.get("/api/v1/companies", headers=auth(employee)).json() == []
        payload = {
            "classification": 0,
            "visibility": "TARGETED",
            "abac_rules": {"allowed_regions": ["cn"]},
            "grants": [{"member_id": member_id, "action": "document.read", "effect": "ALLOW"}],
        }
        assert (
            client.put(
                f"/api/v1/versions/{world['version']}/access", headers=auth(admin, 4), json=payload
            ).status_code
            == 409
        )

        async def draft():
            async with pg[0].transaction(world["a"]["tenant_id"]) as session:
                await session.execute(
                    t.versions.update()
                    .where(t.versions.c.id == world["version"])
                    .values(review_status="DRAFT")
                )

        run(draft())
        response = client.put(
            f"/api/v1/versions/{world['version']}/access", headers=auth(admin, 4), json=payload
        )
        assert response.status_code == 200, response.text
        payload["abac_rules"] = {"execute": "untrusted"}
        assert (
            client.put(
                f"/api/v1/versions/{world['version']}/access", headers=auth(admin, 5), json=payload
            ).status_code
            == 422
        )
        # Removing member access invalidates existing tokens without waiting for JWT expiry.
        response = client.put(
            f"/api/v1/members/{member_id}",
            headers=auth(admin, 5),
            json={"status": "DISABLED", "clearance_level": 0, "allowed_regions": ["cn"]},
        )
        assert response.status_code == 200, response.text
        assert client.get("/api/v1/me", headers=auth(employee)).status_code == 401


def test_login_rate_limit_commits_failed_attempts(pg, world):
    settings = pg[1].settings.model_copy(update={"login_attempt_limit": 1})
    from app.core.errors import SecurityError
    from app.modules.identity.service import login as login_service

    async def assertions():
        for expected in (401, 429):
            with pytest.raises(SecurityError) as failure:
                await login_service(
                    pg[1],
                    settings,
                    world["a"]["tenant_id"],
                    world["a"]["login"],
                    "wrong-password",
                    uuid4().hex,
                )
            assert failure.value.status == expected

    run(assertions())


def test_runtime_refuses_privileged_database_role(pg, world):
    with TestClient(create_app(pg[0].settings, database=pg[0])) as client:
        assert client.get("/api/v1/health/ready").status_code == 503
        response = client.post(
            "/api/v1/auth/login",
            json={
                "tenant_id": str(world["a"]["tenant_id"]),
                "login_name": world["a"]["login"],
                "password": PASSWORD,
            },
        )
        assert response.status_code == 503


def test_same_physical_connection_does_not_retain_tenant_context(pg, world):
    runtime = pg[1]

    async def assertions():
        async with runtime.engine.connect() as connection:
            async with connection.begin():
                await connection.execute(sa.text(f'SET LOCAL ROLE "{runtime.test_role}"'))
                await connection.execute(
                    sa.text("SELECT set_config('app.tenant_id',:tenant,true)"),
                    {"tenant": str(world["a"]["tenant_id"])},
                )
                assert (
                    await connection.scalar(sa.select(sa.func.count()).select_from(t.companies))
                    == 1
                )
            async with connection.begin():
                await connection.execute(sa.text(f'SET LOCAL ROLE "{runtime.test_role}"'))
                assert (
                    await connection.scalar(sa.select(sa.func.count()).select_from(t.companies))
                    == 0
                )
            async with connection.begin():
                await connection.execute(sa.text(f'SET LOCAL ROLE "{runtime.test_role}"'))
                await connection.execute(
                    sa.text("SELECT set_config('app.tenant_id',:tenant,true)"),
                    {"tenant": str(world["b"]["tenant_id"])},
                )
                assert (
                    await connection.scalar(sa.select(sa.func.count()).select_from(t.companies))
                    == 0
                )

    run(assertions())


def test_parallel_refresh_serializes_and_detects_replay(pg, world):
    from app.core.errors import SecurityError
    from app.modules.identity.service import refresh as refresh_service

    with client_for(pg, world) as client:
        pair = login(client, world)

        async def race():
            return await asyncio.gather(
                refresh_service(pg[1], pg[1].settings, pair["refresh_token"]),
                refresh_service(pg[1], pg[1].settings, pair["refresh_token"]),
                return_exceptions=True,
            )

        outcomes = run(race())
        assert sum(isinstance(value, dict) for value in outcomes) == 1
        assert sum(isinstance(value, SecurityError) for value in outcomes) == 1
        success = next(value for value in outcomes if isinstance(value, dict))
        assert client.get("/api/v1/me", headers=auth(success)).status_code == 401


def test_provisioned_login_role_has_only_runtime_privileges(pg):
    from pydantic import SecretStr

    from app.infrastructure.database import Database
    from app.manage import provision_runtime

    admin = pg[0]
    role = "jwm_test_login_" + uuid4().hex[:16]
    password = "test-only:with'quote-" + uuid4().hex

    async def assertions():
        runtime = None
        try:
            await provision_runtime(admin, role, password)
            settings = admin.settings.model_copy(
                update={"postgres_user": role, "postgres_password": SecretStr(password)}
            )
            runtime = Database(settings)
            await runtime.check_runtime()
            async with runtime.transaction() as session:
                assert await session.scalar(sa.select(sa.func.count()).select_from(t.members)) == 0
            with pytest.raises(DBAPIError):
                async with runtime.transaction() as session:
                    await session.execute(t.tenants.delete())
        finally:
            if runtime:
                await runtime.close()
            async with admin.engine.begin() as connection:
                await connection.execute(sa.text(f'DROP OWNED BY "{role}"'))
                await connection.execute(sa.text(f'DROP ROLE "{role}"'))

    run(assertions())


def test_identity_can_join_multiple_tenants_without_copying_roles(pg, world):
    async def link():
        async with pg[0].transaction(world["b"]["tenant_id"]) as session:
            await session.execute(
                t.members.insert().values(
                    tenant_id=world["b"]["tenant_id"],
                    user_id=world["a"]["user_id"],
                    allowed_regions=["cn"],
                )
            )

    run(link())
    with client_for(pg, world) as client:
        first = login(client, world)
        response = client.post(
            "/api/v1/auth/login",
            json={
                "tenant_id": str(world["b"]["tenant_id"]),
                "login_name": world["a"]["login"],
                "password": PASSWORD,
            },
        )
        assert response.status_code == 200
        second = response.json()
        assert client.get("/api/v1/me", headers=auth(second)).json()["tenant_id"] == str(
            world["b"]["tenant_id"]
        )
        assert (
            client.get("/api/v1/me/permissions", headers=auth(second)).json()["permissions"] == []
        )
        assert client.get("/api/v1/me/permissions", headers=auth(first)).json()["permissions"]


def test_audit_failure_rolls_back_authenticated_mutation(pg, world, monkeypatch):
    from app.modules.organization import service as organization

    async def unavailable(*args, **kwargs):
        raise RuntimeError("private-audit-error")

    monkeypatch.setattr(organization, "record", unavailable)
    with client_for(pg, world) as client:
        pair = login(client, world)
        response = client.post(
            "/api/v1/departments",
            headers=auth(pair, 1),
            json={"company_id": str(world["company"]), "code": "must-rollback", "name": "Rollback"},
        )
        assert response.status_code == 500
        assert "private" not in response.text
        assert client.get("/api/v1/me", headers=auth(pair)).json()["revision"] == 1
        departments = client.get("/api/v1/departments", headers=auth(pair)).json()
        assert all(row["code"] != "must-rollback" for row in departments)


def test_parallel_organization_mutations_use_compare_and_swap(pg, world):
    from app.core.errors import SecurityError
    from app.modules.organization import service as organization
    from app.modules.organization.schemas import Department

    principal = Principal(
        world["a"]["tenant_id"], world["a"]["member_id"], world["a"]["user_id"], uuid4(), 3, ("cn",)
    )

    async def attempt(code):
        async with pg[1].transaction(principal.tenant_id) as session:
            current = await organization.mutation(session, principal, 1)
            return await organization.create_node(
                session,
                current,
                "departments",
                Department(company_id=world["company"], code=code, name=code),
            )

    async def race():
        return await asyncio.gather(
            attempt("race-one"), attempt("race-two"), return_exceptions=True
        )

    outcomes = run(race())
    assert sum(isinstance(value, dict) for value in outcomes) == 1
    errors = [value for value in outcomes if isinstance(value, SecurityError)]
    assert len(errors) == 1 and errors[0].code == "REVISION_CONFLICT"


def test_frozen_migration_upgrade_downgrade_cycle():
    from pathlib import Path

    from alembic.config import Config
    from pg_support import grant_runtime

    from alembic import command

    async def assertions():
        admin, runtime, schema, role = await prepare()
        try:

            def cycle(connection):
                config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
                config.attributes["connection"] = connection
                command.downgrade(config, "base")
                command.upgrade(config, "head")
                command.upgrade(config, "head")

            async with admin.engine.begin() as connection:
                await connection.run_sync(cycle)
                await grant_runtime(connection, schema, role)
            await runtime.check_runtime()
        finally:
            await runtime.close()
            await cleanup(admin, schema, role)

    run(assertions())


def test_organization_edit_and_referenced_delete_are_transactional(pg, world):
    with client_for(pg, world) as client:
        pair = login(client, world)
        response = client.put(
            f"/api/v1/departments/{world['department']}",
            headers=auth(pair, 1),
            json={
                "company_id": str(world["company"]),
                "parent_id": None,
                "code": "renamed",
                "name": "Renamed Department",
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["revision"] == 2
        assert any(
            row["name"] == "Renamed Department"
            for row in client.get("/api/v1/departments", headers=auth(pair)).json()
        )
        referenced = client.delete(f"/api/v1/positions/{world['position']}", headers=auth(pair, 2))
        assert referenced.status_code == 409
        assert client.get("/api/v1/me", headers=auth(pair)).json()["revision"] == 2
        assert client.get("/api/v1/knowledge-bases", headers=auth(pair)).json()[0]["id"] == str(
            world["kb"]
        )
