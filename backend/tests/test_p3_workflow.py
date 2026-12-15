import json
import os
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
import test_p2_postgres as p2
from fastapi.testclient import TestClient
from sqlalchemy.exc import DBAPIError
from test_p3_parsing import word_bytes

from app.infrastructure import tables as t
from app.main import create_app
from app.modules.identity.security import hasher
from app.workers.ingestion import IngestionWorker, dispatch

pytestmark = pytest.mark.skipif(
    os.getenv("JWM_TEST_POSTGRES") != "1", reason="Real PostgreSQL opt-in"
)
PASSWORD, auth, pg, run, world = p2.PASSWORD, p2.auth, p2.pg, p2.run, p2.world


class MemoryStore:
    bucket = "isolated-p3-fixture"

    def __init__(self):
        self.objects = {}

    def put(self, key, data, mime):
        self.objects[key] = data

    def get(self, key, max_bytes, version_id=None):
        data = self.objects[key]
        if len(data) > max_bytes:
            raise ValueError("too large")
        return data

    def remove(self, key, version_id=None):
        self.objects.pop(key, None)


class MemoryIndex:
    def __init__(self, settings):
        self.rows = {}

    def ensure(self, dimension):
        assert dimension == 3

    def upsert(self, rows):
        assert all(row["text"] and "sparse" not in row for row in rows)
        self.rows.update({row["chunk_id"]: row for row in rows})

    def close(self):
        pass


def embedding(settings, texts):
    return [[1.0, 0.2, 0.3] for _ in texts]


@pytest.fixture
def env(pg, world):
    async def seed():
        identities = {}
        async with pg[0].transaction(world["a"]["tenant_id"]) as session:
            for kind in ("employee", "reader"):
                user, member = uuid4(), uuid4()
                login = kind + uuid4().hex[:12]
                await session.execute(
                    t.users.insert().values(
                        id=user, login_name=login, password_hash=hasher.hash(PASSWORD)
                    )
                )
                await session.execute(
                    t.members.insert().values(
                        id=member,
                        tenant_id=world["a"]["tenant_id"],
                        user_id=user,
                        clearance_level=1,
                        allowed_regions=["cn"],
                    )
                )
                await session.execute(
                    t.role_bindings.insert().values(
                        tenant_id=world["a"]["tenant_id"],
                        member_id=member,
                        role_id=world["a"]["roles"]["employee"],
                        scope_type="TENANT",
                    )
                )
                await session.execute(
                    t.assignments.insert().values(
                        tenant_id=world["a"]["tenant_id"],
                        member_id=member,
                        company_id=world["company"],
                        department_id=world["child"],
                    )
                )
                await session.execute(
                    t.kb_grants.insert().values(
                        tenant_id=world["a"]["tenant_id"],
                        kb_id=world["kb"],
                        member_id=member,
                        effect="ALLOW",
                        action="kb.read",
                    )
                )
                identities[kind] = {"login": login, "member_id": member}
        return identities

    identities = run(seed())
    settings = pg[1].settings.model_copy(update={"login_attempt_limit": 100})
    store = MemoryStore()
    with TestClient(create_app(settings, database=pg[1], object_store=store)) as client:
        tokens = {}
        for kind, login_name in {
            "employee": identities["employee"]["login"],
            "reader": identities["reader"]["login"],
            "admin": world["a"]["login"],
        }.items():
            response = client.post(
                "/api/v1/auth/login",
                json={
                    "tenant_id": str(world["a"]["tenant_id"]),
                    "login_name": login_name,
                    "password": PASSWORD,
                },
            )
            assert response.status_code == 200
            tokens[kind] = response.json()
        worker = IngestionWorker(pg[1], store, settings, embedding, MemoryIndex)
        yield {
            "client": client,
            "world": world,
            "tokens": tokens,
            "store": store,
            "worker": worker,
            "pg": pg,
            "identities": identities,
            "settings": settings,
        }


def post(env, path, role="employee", body=None, key=None):
    return env["client"].post(
        "/api/v1" + path,
        headers=auth(env["tokens"][role]) | {"Idempotency-Key": key or str(uuid4())},
        json=body or {},
    )


def upload(env, *, name="policy.md", data=None, key=None, extra=None, document_id=None):
    world = env["world"]
    meta = {
        "title": "Test policy",
        "owning_company_id": str(world["company"]),
        "owning_department_id": str(world["child"]),
        "classification": 0,
        "visibility": "TENANT",
        **(extra or {}),
    }
    path = (
        f"/documents/{document_id}/versions"
        if document_id
        else f"/knowledge-bases/{world['kb']}/documents"
    )
    response = env["client"].post(
        "/api/v1" + path,
        headers=auth(env["tokens"]["employee"]) | {"Idempotency-Key": key or str(uuid4())},
        data={"metadata": json.dumps(meta)},
        files={
            "file": (
                name,
                data if data is not None else "# 制度\n\n内容经过审核后才可使用。".encode(),
                "application/octet-stream",
            )
        },
    )
    return response


def submitted(env):
    response = upload(env)
    assert response.status_code == 202, response.text
    version = response.json()
    response = post(env, f"/versions/{version['version_id']}/submit")
    assert response.status_code == 200, response.text
    return version, response.json()


def processed(env, version):
    assert run(env["worker"].process(env["world"]["a"]["tenant_id"]))
    rows = (
        env["client"]
        .get(
            f"/api/v1/documents/{version['document_id']}/versions",
            headers=auth(env["tokens"]["employee"]),
        )
        .json()
    )
    assert (
        next(row for row in rows if row["id"] == version["version_id"])["index_status"] == "READY"
    )


@pytest.mark.parametrize("word", [False, True])
def test_upload_review_ingestion_publish_download_and_withdraw(env, word):
    response = upload(
        env, name="policy.docx" if word else "policy.md", data=word_bytes() if word else None
    )
    assert response.status_code == 202, response.text
    version = response.json()
    assert post(
        env, "/authorization/check", body={"document_id": version["document_id"]}
    ).json() == {"allowed": False}
    response = post(env, f"/versions/{version['version_id']}/submit")
    assert response.status_code == 200, response.text
    processed(env, version)
    # READY alone is insufficient: review and publication are still absent.
    assert post(
        env, "/authorization/check", body={"document_id": version["document_id"]}
    ).json() == {"allowed": False}
    assert post(env, f"/versions/{version['version_id']}/approve").status_code == 403
    assert post(env, f"/versions/{version['version_id']}/approve", role="admin").status_code == 200
    response = post(
        env,
        f"/versions/{version['version_id']}/publish",
        role="admin",
        body={"expected_current_version_id": None},
    )
    assert response.status_code == 200, response.text
    assert post(
        env, "/authorization/check", role="reader", body={"document_id": version["document_id"]}
    ).json() == {"allowed": True}
    response = env["client"].get(
        f"/api/v1/versions/{version['version_id']}/download", headers=auth(env["tokens"]["reader"])
    )
    assert response.status_code == 200
    assert response.content.startswith(b"PK") if word else response.content.startswith(b"#")
    assert (
        post(env, f"/documents/{version['document_id']}/withdraw", role="admin").status_code == 200
    )
    assert post(
        env, "/authorization/check", role="reader", body={"document_id": version["document_id"]}
    ).json() == {"allowed": False}


def test_idempotent_upload_and_conflicting_payload(env):
    key = str(uuid4())
    first = upload(env, key=key)
    second = upload(env, key=key)
    assert first.status_code == second.status_code == 202
    assert first.json() == second.json()
    assert len(env["store"].objects) == 1
    assert upload(env, key=key, data=b"different").status_code == 409


def test_latest_draft_does_not_replace_or_leak_to_normal_reader(env):
    first, _ = submitted(env)
    processed(env, first)
    assert post(env, f"/versions/{first['version_id']}/approve", role="admin").status_code == 200
    assert (
        post(
            env,
            f"/versions/{first['version_id']}/publish",
            role="admin",
            body={"expected_current_version_id": None},
        ).status_code
        == 200
    )
    second = upload(env, name="unapproved-private-name.md", document_id=first["document_id"])
    assert second.status_code == 202, second.text
    rows = env["client"].get(
        f"/api/v1/knowledge-bases/{env['world']['kb']}/documents",
        headers=auth(env["tokens"]["reader"]),
    )
    assert rows.status_code == 200, rows.text
    row = next(row for row in rows.json() if row["id"] == first["document_id"])
    assert row["filename"] == "policy.md" and row["version_no"] == 1
    assert "unapproved-private-name" not in rows.text
    history = env["client"].get(
        f"/api/v1/documents/{first['document_id']}/versions", headers=auth(env["tokens"]["reader"])
    )
    assert len(history.json()) == 1


def test_submitted_content_and_acl_are_database_immutable(env):
    version, _ = submitted(env)

    async def attempts():
        for table, values in [
            (t.versions, {"visibility": "PRIVATE"}),
            (t.versions, {"content_sha256": "0" * 64}),
        ]:
            with pytest.raises(DBAPIError):
                async with env["pg"][1].transaction(env["world"]["a"]["tenant_id"]) as session:
                    await session.execute(
                        table.update()
                        .where(table.c.id == UUID(version["version_id"]))
                        .values(**values)
                    )
        with pytest.raises(DBAPIError):
            async with env["pg"][1].transaction(env["world"]["a"]["tenant_id"]) as session:
                await session.execute(
                    t.version_grants.insert().values(
                        tenant_id=env["world"]["a"]["tenant_id"],
                        version_id=UUID(version["version_id"]),
                        member_id=env["identities"]["reader"]["member_id"],
                        action="document.read",
                        effect="ALLOW",
                    )
                )

    run(attempts())


def test_rejection_and_self_review_are_blocked(env):
    # Give uploader approve action to prove self-review is blocked independently of RBAC.
    async def elevate():
        async with env["pg"][0].transaction(env["world"]["a"]["tenant_id"]) as session:
            await session.execute(
                t.role_bindings.insert().values(
                    tenant_id=env["world"]["a"]["tenant_id"],
                    member_id=env["identities"]["employee"]["member_id"],
                    role_id=env["world"]["a"]["roles"]["tenant-admin"],
                    scope_type="TENANT",
                )
            )

    run(elevate())
    version, _ = submitted(env)
    response = post(env, f"/versions/{version['version_id']}/approve")
    assert response.status_code == 403 and response.json()["code"] == "SELF_REVIEW_FORBIDDEN"
    assert (
        post(
            env,
            f"/versions/{version['version_id']}/reject",
            role="admin",
            body={"reason": "需要修订"},
        ).status_code
        == 200
    )
    assert run(env["worker"].process(env["world"]["a"]["tenant_id"])) is False
    assert (
        post(
            env,
            f"/versions/{version['version_id']}/publish",
            role="admin",
            body={"expected_current_version_id": None},
        ).status_code
        == 409
    )


def test_source_integrity_failure_and_explicit_retry_new_generation(env):
    version, submission = submitted(env)
    key = next(iter(env["store"].objects))
    original = env["store"].objects[key]
    env["store"].objects[key] = b"tampered"
    assert run(env["worker"].process(env["world"]["a"]["tenant_id"]))
    job = (
        env["client"]
        .get(f"/api/v1/jobs/{submission['job_id']}", headers=auth(env["tokens"]["employee"]))
        .json()
    )
    assert job["status"] == "FAILED" and job["error_code"] == "SOURCE_INTEGRITY_FAILED"
    env["store"].objects[key] = original
    response = post(env, f"/versions/{version['version_id']}/retry")
    assert response.status_code == 200, response.text
    assert response.json()["job_id"] != submission["job_id"]
    processed(env, version)


def test_expired_and_future_versions_cannot_publish(env):
    for extra, code in [
        (
            {"effective_until": (datetime.now(UTC) - timedelta(days=1)).isoformat()},
            "VERSION_EXPIRED",
        ),
        (
            {"effective_from": (datetime.now(UTC) + timedelta(days=1)).isoformat()},
            "VERSION_NOT_YET_EFFECTIVE",
        ),
    ]:
        version = upload(env, extra=extra).json()
        assert post(env, f"/versions/{version['version_id']}/submit").status_code == 200
        processed(env, version)
        assert (
            post(env, f"/versions/{version['version_id']}/approve", role="admin").status_code == 200
        )
        response = post(
            env,
            f"/versions/{version['version_id']}/publish",
            role="admin",
            body={"expected_current_version_id": None},
        )
        assert response.status_code == 409, response.text
        assert response.json()["code"] == code


def test_worker_redelivery_is_idempotent_and_outbox_is_durable(env):
    version, submission = submitted(env)
    run(dispatch(env["pg"][1], env["settings"]))
    processed(env, version)
    assert (
        run(env["worker"].process(env["world"]["a"]["tenant_id"], UUID(submission["job_id"])))
        is False
    )

    async def check():
        async with env["pg"][1].transaction(env["world"]["a"]["tenant_id"]) as session:
            assert (
                await session.scalar(sa.select(sa.func.count()).select_from(t.outbox_events)) == 1
            )
            assert (
                await session.scalar(
                    sa.select(sa.func.count())
                    .select_from(t.chunks)
                    .where(t.chunks.c.version_id == UUID(version["version_id"]))
                )
                > 0
            )

    run(check())


def test_other_tenant_cannot_access_versions_sources_or_jobs(env):
    version, submission = submitted(env)
    world = env["world"]
    response = env["client"].post(
        "/api/v1/auth/login",
        json={
            "tenant_id": str(world["b"]["tenant_id"]),
            "login_name": world["b"]["login"],
            "password": PASSWORD,
        },
    )
    assert response.status_code == 200
    headers = auth(response.json())
    for path in (
        f"/documents/{version['document_id']}/versions",
        f"/versions/{version['version_id']}/download",
        f"/jobs/{submission['job_id']}",
        f"/knowledge-bases/{world['kb']}/documents",
    ):
        assert env["client"].get("/api/v1" + path, headers=headers).status_code == 404


def test_broker_failure_does_not_drop_outbox_and_success_can_retry(env):
    submitted(env)

    class Broker:
        def __init__(self, fail):
            self.fail = fail
            self.calls = []

        def send_task(self, *args, **kwargs):
            if self.fail:
                raise ConnectionError("broker offline")
            self.calls.append((args, kwargs))

    async def assertions():
        with pytest.raises(ConnectionError):
            await dispatch(env["pg"][1], env["settings"], celery_app=Broker(True))
        async with env["pg"][1].transaction(env["world"]["a"]["tenant_id"]) as session:
            assert await session.scalar(sa.select(t.outbox_events.c.dispatched_at)) is None
        broker = Broker(False)
        await dispatch(env["pg"][1], env["settings"], celery_app=broker)
        own_calls = [
            call
            for call in broker.calls
            if call[1]["args"][0] == str(env["world"]["a"]["tenant_id"])
        ]
        assert len(own_calls) == 1
        assert broker.calls[0][0] == ("jwm.ingest",)

    run(assertions())


def test_expired_lease_can_be_recovered_and_old_owner_is_fenced(env):
    version, submission = submitted(env)

    async def assertions():
        tenant_id = env["world"]["a"]["tenant_id"]
        work = await env["worker"].claim(tenant_id)
        async with env["pg"][1].transaction(tenant_id) as session:
            await session.execute(
                t.jobs.update()
                .where(t.jobs.c.id == UUID(submission["job_id"]))
                # The lease is defined by PG time, not the workstation clock.
                .values(lease_until=sa.text("clock_timestamp() - interval '1 second'"))
            )
        replacement = await env["worker"].claim(tenant_id)
        assert replacement["token"] != work["token"]
        from app.workers.ingestion import LostLease

        with pytest.raises(LostLease):
            await env["worker"].step(tenant_id, work, "PARSING", 10)

    run(assertions())


def test_oversize_upload_is_rejected_before_object_write(env):
    env["client"].app.state.settings.upload_max_bytes = 1024
    assert upload(env, data=b"x" * 1025).status_code == 413
    assert not env["store"].objects


def test_milvus_visibility_failure_prevents_ready_and_publication(env):
    version, submission = submitted(env)

    class InvisibleIndex(MemoryIndex):
        def upsert(self, rows):
            raise ConnectionError("index writes not visible")

    worker = IngestionWorker(env["pg"][1], env["store"], env["settings"], embedding, InvisibleIndex)
    assert run(worker.process(env["world"]["a"]["tenant_id"]))
    job = (
        env["client"]
        .get(f"/api/v1/jobs/{submission['job_id']}", headers=auth(env["tokens"]["employee"]))
        .json()
    )
    assert job["status"] == "RETRYING"
    assert post(env, f"/versions/{version['version_id']}/approve", role="admin").status_code == 200
    assert (
        post(
            env,
            f"/versions/{version['version_id']}/publish",
            role="admin",
            body={"expected_current_version_id": None},
        ).status_code
        == 409
    )
