# Shared PostgreSQL fixtures are intentionally exposed under their pytest names.
# ruff: noqa: F811
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
import sqlalchemy as sa
import test_p3_workflow as workflow

from app.infrastructure import tables as t

pytestmark = workflow.pytestmark
env, pg, world = workflow.env, workflow.pg, workflow.world
run, post, upload = workflow.run, workflow.post, workflow.upload
submitted, processed, auth = workflow.submitted, workflow.processed, workflow.auth


@pytest.mark.parametrize("disabled", [False, True])
def test_scheduled_publication_rechecks_current_actor_and_does_not_publish_early(
    env, monkeypatch, disabled
):
    from app.modules.knowledge import service
    from app.workers import schedules

    response = upload(
        env, extra={"effective_from": (datetime.now(UTC) + timedelta(days=1)).isoformat()}
    )
    version = response.json()
    assert post(env, f"/versions/{version['version_id']}/submit").status_code == 200
    processed(env, version)
    assert post(env, f"/versions/{version['version_id']}/approve", role="admin").status_code == 200
    response = post(
        env,
        f"/versions/{version['version_id']}/publish",
        role="admin",
        body={"expected_current_version_id": None, "schedule_future": True},
    )
    assert response.status_code == 200 and response.json()["status"] == "SCHEDULED"
    tenant_id = env["world"]["a"]["tenant_id"]
    schedule_id = UUID(response.json()["schedule_id"])
    run(schedules.process_schedules(env["pg"][1], tenant_id))

    async def snapshot():
        async with env["pg"][1].transaction(tenant_id) as session:
            pointer = await session.scalar(
                sa.select(t.documents.c.current_version_id).where(
                    t.documents.c.id == UUID(version["document_id"])
                )
            )
            state = await session.scalar(
                sa.select(t.scheduled_publications.c.status).where(
                    t.scheduled_publications.c.id == schedule_id
                )
            )
            return pointer, state

    assert run(snapshot()) == (None, "PENDING")
    if disabled:

        async def revoke():
            async with env["pg"][0].transaction(tenant_id) as session:
                await session.execute(
                    t.members.update()
                    .where(t.members.c.id == env["world"]["a"]["member_id"])
                    .values(status="DISABLED")
                )

        run(revoke())

    async def future_clock(session):
        return datetime.now(UTC) + timedelta(days=2)

    monkeypatch.setattr(schedules, "tenant_now", future_clock)
    monkeypatch.setattr(service, "tenant_now", future_clock)
    run(schedules.process_schedules(env["pg"][1], tenant_id))
    pointer, status = run(snapshot())
    assert status == ("FAILED" if disabled else "SUCCEEDED")
    assert pointer == (None if disabled else UUID(version["version_id"]))


def test_download_revalidates_member_after_storage_io(env):
    version, _ = submitted(env)
    processed(env, version)
    assert post(env, f"/versions/{version['version_id']}/approve", role="admin").status_code == 200
    assert (
        post(
            env,
            f"/versions/{version['version_id']}/publish",
            role="admin",
            body={"expected_current_version_id": None},
        ).status_code
        == 200
    )
    original = env["store"].get

    def revoked_during_read(*args, **kwargs):
        async def revoke():
            async with env["pg"][0].transaction(env["world"]["a"]["tenant_id"]) as session:
                await session.execute(
                    t.members.update()
                    .where(t.members.c.id == env["identities"]["reader"]["member_id"])
                    .values(status="DISABLED")
                )

        run(revoke())
        return original(*args, **kwargs)

    env["store"].get = revoked_during_read
    response = env["client"].get(
        f"/api/v1/versions/{version['version_id']}/download", headers=auth(env["tokens"]["reader"])
    )
    assert response.status_code == 401


def test_embedding_config_change_is_rejected_without_mixing_collection(env):
    version, submission = submitted(env)
    env["worker"].settings = env["settings"].model_copy(update={"embedding_model": "changed-model"})
    assert run(env["worker"].process(env["world"]["a"]["tenant_id"]))
    job = (
        env["client"]
        .get(f"/api/v1/jobs/{submission['job_id']}", headers=auth(env["tokens"]["employee"]))
        .json()
    )
    assert job["status"] == "FAILED" and job["error_code"] == "INGESTION_CONFIG_CHANGED"


@pytest.mark.parametrize("restriction", ["DENY", "ABAC"])
def test_reviewer_source_preview_respects_deny_and_abac(env, restriction):
    version = upload(env).json()

    async def restrict():
        async with env["pg"][0].transaction(env["world"]["a"]["tenant_id"]) as session:
            if restriction == "DENY":
                await session.execute(
                    t.version_grants.insert().values(
                        tenant_id=env["world"]["a"]["tenant_id"],
                        version_id=UUID(version["version_id"]),
                        member_id=env["world"]["a"]["member_id"],
                        action="document.preview",
                        effect="DENY",
                    )
                )
            else:
                await session.execute(
                    t.versions.update()
                    .where(t.versions.c.id == UUID(version["version_id"]))
                    .values(abac_rules={"allowed_regions": ["eu"]})
                )

    run(restrict())
    assert post(env, f"/versions/{version['version_id']}/submit").status_code == 200
    response = env["client"].get(
        f"/api/v1/versions/{version['version_id']}/download", headers=auth(env["tokens"]["admin"])
    )
    assert response.status_code == 404


def test_orphan_cleanup_keeps_referenced_sources_and_is_dry_run_by_default(env):
    from app.workers.maintenance import reconcile

    upload(env)
    orphan = UUID("a95ce61b-1b89-4c68-9f87-520b17f07bcd")
    tenant_id = env["world"]["a"]["tenant_id"]
    env["store"].objects["orphan-key"] = b"orphan"

    async def prepare():
        async with env["pg"][0].transaction(tenant_id) as session:
            await session.execute(
                t.storage_objects.update().values(
                    created_at=datetime.now(UTC) - timedelta(hours=25)
                )
            )
            await session.execute(
                t.storage_objects.insert().values(
                    id=orphan,
                    tenant_id=tenant_id,
                    bucket=env["store"].bucket,
                    object_key="orphan-key",
                    sha256="0" * 64,
                    byte_size=6,
                    mime_type="text/plain",
                    region="cn",
                    created_at=datetime.now(UTC) - timedelta(hours=25),
                )
            )

    run(prepare())
    assert run(reconcile(env["pg"][1], env["store"])) == 1
    assert "orphan-key" in env["store"].objects
    assert run(reconcile(env["pg"][1], env["store"], apply=True)) == 1
    assert "orphan-key" not in env["store"].objects
    assert len(env["store"].objects) == 1
