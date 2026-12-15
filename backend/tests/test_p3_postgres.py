# Reuse the real PostgreSQL fixture names through pytest injection.
# ruff: noqa: F811
import os
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import DBAPIError
from test_p2_postgres import PASSWORD, auth, login, pg, run, world  # noqa: F401
from test_p3_parsing import word_bytes

from app.infrastructure import tables as t
from app.main import create_app
from app.modules.identity.security import hasher
from app.workers.ingestion import IngestionWorker, dispatch

pytestmark = pytest.mark.skipif(
    os.getenv("JWM_TEST_POSTGRES") != "1", reason="Opt in to isolated PostgreSQL integration tests"
)


class MemoryStore:
    bucket = "isolated-test-bucket"

    def __init__(self):
        self.objects = {}

    def put(self, key, data, mime):
        self.objects[key] = data
        return None

    def get(self, key, max_bytes, version_id=None):
        return self.objects[key]

    def remove(self, key, version_id=None):
        self.objects.pop(key, None)


class MemoryIndex:
    def __init__(self, settings):
        self.rows = {}

    def ensure(self, dimension):
        assert dimension == 3

    def upsert(self, rows):
        for row in rows:
            self.rows[row["chunk_id"]] = row

    def close(self):
        pass


@pytest.fixture
def scenario(pg, world):
    store = MemoryStore()
    employee_name = "uploader" + uuid4().hex[:10]

    async def seed():
        member_id, user_id = uuid4(), uuid4()
        async with pg[0].transaction(world["a"]["tenant_id"]) as session:
            await session.execute(
                t.users.insert().values(
                    id=user_id, login_name=employee_name, password_hash=hasher.hash(PASSWORD)
                )
            )
            await session.execute(
                t.members.insert().values(
                    id=member_id,
                    tenant_id=world["a"]["tenant_id"],
                    user_id=user_id,
                    clearance_level=1,
                    allowed_regions=["cn"],
                )
            )
            await session.execute(
                t.assignments.insert().values(
                    tenant_id=world["a"]["tenant_id"],
                    member_id=member_id,
                    company_id=world["company"],
                    department_id=world["child"],
                )
            )
            await session.execute(
                t.role_bindings.insert().values(
                    tenant_id=world["a"]["tenant_id"],
                    member_id=member_id,
                    role_id=world["a"]["roles"]["employee"],
                    scope_type="TENANT",
                )
            )
            await session.execute(
                t.kb_grants.insert().values(
                    tenant_id=world["a"]["tenant_id"],
                    kb_id=world["kb"],
                    member_id=member_id,
                    action="kb.read",
                    effect="ALLOW",
                )
            )
        return member_id

    member_id = run(seed())
    settings = pg[1].settings.model_copy(update={"log_dir": pg[1].settings.log_dir / "p3-test"})
    worker = IngestionWorker(
        pg[1],
        store,
        settings,
        embedder=lambda settings, texts: [[1.0, 0.2, 0.3] for _ in texts],
        index_factory=MemoryIndex,
    )
    with TestClient(create_app(settings, database=pg[1], object_store=store)) as client:
        admin, other = login(client, world), login(client, world, "b")
        response = client.post(
            "/api/v1/auth/login",
            json={
                "tenant_id": str(world["a"]["tenant_id"]),
                "login_name": employee_name,
                "password": PASSWORD,
            },
        )
        assert response.status_code == 200
        yield {
            "client": client,
            "admin": admin,
            "employee": response.json(),
            "other": other,
            "world": world,
            "store": store,
            "worker": worker,
            "member_id": member_id,
            "settings": settings,
        }


def post(s, path, who="employee", body=None, key=None):
    return s["client"].post(
        "/api/v1" + path,
        headers=auth(s[who]) | {"Idempotency-Key": key or str(uuid4())},
        json=body or {},
    )


def upload(
    s, filename="guide.md", data=b"# Guide\n\nApproval required before publication.", key=None
):
    import json

    world = s["world"]
    return s["client"].post(
        f"/api/v1/knowledge-bases/{world['kb']}/documents",
        headers=auth(s["employee"]) | {"Idempotency-Key": key or str(uuid4())},
        data={
            "metadata": json.dumps(
                {
                    "title": "Test guide",
                    "owning_company_id": str(world["company"]),
                    "owning_department_id": str(world["child"]),
                    "classification": 0,
                    "visibility": "TENANT",
                }
            )
        },
        files={"file": (filename, data, "application/octet-stream")},
    )


def submit(s, version_id):
    response = post(s, f"/versions/{version_id}/submit")
    assert response.status_code == 200, response.text
    return response.json()


def process(s):
    assert run(s["worker"].process(s["world"]["a"]["tenant_id"]))


@pytest.mark.parametrize("kind", ["markdown", "word"])
def test_complete_workflow_only_published_latest_is_readable(scenario, kind):
    s = scenario
    response = upload(s) if kind == "markdown" else upload(s, "guide.docx", word_bytes())
    assert response.status_code == 202, response.text
    result = response.json()
    vid, doc = result["version_id"], result["document_id"]
    assert post(s, "/authorization/check", body={"document_id": doc}).json() == {"allowed": False}
    queued = submit(s, vid)
    process(s)
    assert (
        s["client"]
        .get("/api/v1/jobs/" + queued["job_id"], headers=auth(s["employee"]))
        .json()["status"]
        == "SUCCEEDED"
    )
    assert post(s, "/authorization/check", body={"document_id": doc}).json() == {"allowed": False}
    assert post(s, f"/versions/{vid}/approve", "admin").status_code == 200
    assert (
        post(
            s, f"/versions/{vid}/publish", "admin", {"expected_current_version_id": None}
        ).status_code
        == 200
    )
    assert post(s, "/authorization/check", body={"document_id": doc}).json() == {"allowed": True}
    assert post(s, "/authorization/check", "other", {"document_id": doc}).json() == {
        "allowed": False
    }
    assert (
        s["client"].get(f"/api/v1/versions/{vid}/download", headers=auth(s["other"])).status_code
        == 404
    )
    assert (
        s["client"].get(f"/api/v1/versions/{vid}/download", headers=auth(s["employee"])).status_code
        == 200
    )
    assert all(str(s["world"]["a"]["tenant_id"]) in key for key in s["store"].objects)
    assert all("guide.md" not in key and "guide.docx" not in key for key in s["store"].objects)


def test_upload_idempotency_and_changed_payload_rejection(scenario):
    s = scenario
    key = str(uuid4())
    first, second = upload(s, key=key), upload(s, key=key)
    assert first.status_code == 202
    assert second.json() == first.json()
    assert len(s["store"].objects) == 1
    assert upload(s, data=b"different", key=key).status_code == 409


def test_self_review_freeze_and_publish_requires_both_gates(scenario, pg):
    s = scenario
    response = upload(s).json()
    vid = response["version_id"]
    submit(s, vid)
    assert post(s, f"/versions/{vid}/approve").status_code == 403
    assert (
        post(
            s, f"/versions/{vid}/publish", "admin", {"expected_current_version_id": None}
        ).status_code
        == 409
    )
    assert post(s, f"/versions/{vid}/approve", "admin").status_code == 200
    assert (
        post(
            s, f"/versions/{vid}/publish", "admin", {"expected_current_version_id": None}
        ).status_code
        == 409
    )

    async def immutable():
        with pytest.raises(DBAPIError):
            async with pg[1].transaction(s["world"]["a"]["tenant_id"]) as session:
                await session.execute(
                    t.versions.update().where(t.versions.c.id == UUID(vid)).values(classification=1)
                )
        with pytest.raises(DBAPIError):
            async with pg[1].transaction(s["world"]["a"]["tenant_id"]) as session:
                await session.execute(
                    t.version_grants.insert().values(
                        tenant_id=s["world"]["a"]["tenant_id"],
                        version_id=UUID(vid),
                        member_id=s["member_id"],
                        action="document.read",
                        effect="ALLOW",
                    )
                )

    run(immutable())


def test_source_integrity_failure_is_not_retried_or_publishable(scenario):
    s = scenario
    result = upload(s).json()
    queued = submit(s, result["version_id"])
    key = next(iter(s["store"].objects))
    s["store"].objects[key] = b"tampered"
    process(s)
    row = s["client"].get("/api/v1/jobs/" + queued["job_id"], headers=auth(s["employee"])).json()
    assert row["status"] == "FAILED" and row["error_code"] == "SOURCE_INTEGRITY_FAILED"


def test_failed_provider_retry_is_generation_fenced_and_duplicates_are_noop(scenario):
    s = scenario
    result = upload(s).json()
    queued = submit(s, result["version_id"])
    original = s["worker"].embedder

    def failed(*args):
        raise ConnectionError("private-provider-error")

    s["worker"].embedder = failed
    process(s)
    row = s["client"].get("/api/v1/jobs/" + queued["job_id"], headers=auth(s["employee"])).json()
    assert row["status"] == "RETRYING" and row["error_code"] == "INGESTION_DEPENDENCY_FAILED"
    response = post(s, f"/versions/{result['version_id']}/retry")
    assert response.status_code == 200
    s["worker"].embedder = original
    # The expired generation may be skipped; drain at most three jobs.
    for _ in range(3):
        run(s["worker"].process(s["world"]["a"]["tenant_id"]))
    new_job = (
        s["client"]
        .get("/api/v1/jobs/" + response.json()["job_id"], headers=auth(s["employee"]))
        .json()
    )
    assert new_job["status"] == "SUCCEEDED"
    assert not run(
        s["worker"].process(s["world"]["a"]["tenant_id"], UUID(response.json()["job_id"]))
    )


def test_new_version_keeps_old_published_pointer_and_withdraw_blocks_reads(scenario):
    s = scenario
    result = upload(s).json()
    vid, doc = result["version_id"], result["document_id"]
    submit(s, vid)
    process(s)
    assert post(s, f"/versions/{vid}/approve", "admin").status_code == 200
    assert (
        post(
            s, f"/versions/{vid}/publish", "admin", {"expected_current_version_id": None}
        ).status_code
        == 200
    )
    newer = s["client"].post(
        f"/api/v1/documents/{doc}/versions",
        headers=auth(s["employee"]) | {"Idempotency-Key": str(uuid4())},
        files={"file": ("next.md", b"# Updated knowledge")},
    )
    assert newer.status_code == 202, newer.text
    assert newer.json()["version_no"] == 2
    assert post(s, "/authorization/check", body={"document_id": doc}).json() == {"allowed": True}
    assert post(s, f"/documents/{doc}/withdraw", "admin").status_code == 200
    assert post(s, "/authorization/check", body={"document_id": doc}).json() == {"allowed": False}


def test_unsafe_uploads_and_cross_tenant_metadata_do_not_create_objects(scenario):
    s = scenario
    assert upload(s, "bad.doc", b"legacy").status_code == 415
    assert upload(s, "../escape.md").status_code == 422
    s["settings"].upload_max_bytes = 1024
    assert upload(s, "too-large.md", b"x" * 1025).status_code == 413
    assert not s["store"].objects


def test_outbox_dispatch_is_durable_and_contains_identifiers_only(scenario, pg):
    s = scenario
    result = upload(s).json()
    submit(s, result["version_id"])

    class Broker:
        def __init__(self):
            self.calls = []

        def send_task(self, name, args, queue):
            self.calls.append((name, args, queue))

    broker = Broker()
    run(dispatch(pg[1], s["settings"], celery_app=broker))
    own_calls = [call for call in broker.calls if call[1][0] == str(s["world"]["a"]["tenant_id"])]
    assert len(own_calls) == 1
    assert own_calls[0][0] == "jwm.ingest"
    assert all(UUID(value) for value in own_calls[0][1])
