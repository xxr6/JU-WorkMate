"""Console endpoints exercise the same tenant and policy boundary as core APIs."""

# ruff: noqa: F811
from datetime import UTC, datetime, timedelta

import test_p4_retrieval as p4

pytestmark = p4.pytestmark
pg, world, env, rag = p4.pg, p4.world, p4.env, p4.rag
auth, post, upload = p4.auth, p4.post, p4.upload


def get(env, path, role="admin", **kwargs):
    return env["client"].get("/api/v1" + path, headers=auth(env["tokens"][role]), **kwargs)


def test_operations_guards_infrastructure_metrics_even_after_cached_admin_access(env):
    class FakeMonitor:
        calls = 0

        async def snapshot(self):
            self.calls += 1
            return {
                "host": {"hostname": "test-host"},
                "services": [],
                "checked_at": "2026-12-16T00:00:00+00:00",
                "duration_ms": 1,
            }

    monitor = FakeMonitor()
    env["client"].app.state.operations_monitor = monitor
    assert env["client"].get("/api/v1/operations").status_code == 401
    assert get(env, "/operations", "employee").status_code == 403
    assert monitor.calls == 0
    response = get(env, "/operations")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["host"]["hostname"] == "test-host"
    assert response.json()["summary"] == {"available": 1, "required": 1}
    assert "password" not in response.text
    assert get(env, "/operations", "employee").status_code == 403
    assert monitor.calls == 1


def mutate(env, path, payload, role="admin", method="PUT", revision=None):
    revision = revision or get(env, "/me", role).json()["revision"]
    return env["client"].request(
        method,
        "/api/v1" + path,
        json=payload,
        headers=auth(env["tokens"][role]) | {"If-Match": str(revision)},
    )


def metadata(env):
    return {
        "title": "Test policy",
        "owning_company_id": str(env["world"]["company"]),
        "owning_department_id": str(env["world"]["child"]),
        "classification": 0,
        "visibility": "TENANT",
        "effective_from": None,
        "effective_until": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
    }


def test_navigation_is_only_own_identity_and_admin_read_models_are_guarded(env):
    me = get(env, "/me", "employee").json()
    assert me["login_name"] == env["identities"]["employee"]["login"]
    assert me["tenant_name"] == "Group A" and "password_hash" not in me
    nav = get(env, "/me/navigation", "employee").json()
    assert "document.upload" in nav["permissions"] and "role.manage" not in nav["permissions"]
    assert all(a["member_id"] == me["member_id"] for a in nav["assignments"])
    for path in ("/permissions", "/query-runs", f"/knowledge-bases/{env['world']['kb']}/grants"):
        assert get(env, path, "employee").status_code == 403
    assert "audit.evidence.read" in get(env, "/permissions").json()
    role = env["world"]["a"]["roles"]["employee"]
    assert "document.upload" in get(env, f"/roles/{role}").json()["permissions"]
    assert get(env, f"/roles/{env['world']['b']['roles']['employee']}").status_code == 404


def test_owner_can_edit_draft_time_but_other_employee_cannot_and_submit_freezes(env):
    version = upload(env).json()["version_id"]
    path = f"/versions/{version}/metadata"
    response = mutate(env, path, metadata(env), "reader", "PATCH")
    assert response.status_code == 404 or response.status_code == 403
    assert mutate(env, path, metadata(env), "employee", "PATCH").status_code == 200
    assert post(env, f"/versions/{version}/submit").status_code == 200
    response = mutate(env, path, metadata(env), "employee", "PATCH")
    assert response.status_code == 409 and response.json()["code"] == "VERSION_ACCESS_FROZEN"
    assert get(env, f"/versions/{version}/access").json()["frozen"] is True
    jobs = get(env, f"/versions/{version}/jobs", "employee")
    assert jobs.status_code == 200 and len(jobs.json()) == 1
    assert "claim_token" not in jobs.text and "lease_until" not in jobs.text
    assert get(env, f"/versions/{version}/jobs", "reader").status_code == 404


def test_metadata_cannot_reassign_ownership_or_remove_title(env):
    version = upload(env).json()["version_id"]
    path = f"/versions/{version}/metadata"
    payload = metadata(env) | {"owning_department_id": str(env["world"]["department"])}
    response = mutate(env, path, payload, "employee", "PATCH")
    assert response.status_code == 422 and response.json()["code"] == "OWNERSHIP_IMMUTABLE"
    response = mutate(env, path, metadata(env) | {"title": "replacement"}, "employee", "PATCH")
    assert response.status_code == 422
    response = mutate(
        env, path, metadata(env) | {"effective_until": "2027-01-01T00:00:00"}, "employee", "PATCH"
    )
    assert response.status_code == 422


def test_library_archive_immediately_blocks_retrieval_and_old_history(rag):
    p4.publish(rag)
    result = p4.query(rag).json()
    library = rag["world"]["kb"]
    response = mutate(
        rag,
        f"/knowledge-bases/{library}",
        {"name": "Archived", "classification_floor": 0, "status": "ARCHIVED"},
    )
    assert response.status_code == 200, response.text
    assert p4.query(rag).json()["mode"] == "no_evidence"
    history = get(rag, f"/conversations/{result['conversation_id']}", "reader").json()
    assert all(m["status"] == "REDACTED" for m in history["messages"])


def test_audit_filters_and_chronological_keyset_are_consistent(env):
    upload(env)
    member = str(env["identities"]["employee"]["member_id"])
    path = f"/audit/events?action=document.upload&actor_id={member}"
    # The concrete action is whatever the upload wrote; use a first event to verify all filters.
    all_events = get(env, "/audit/events?limit=2").json()
    assert len(all_events) == 2
    first = all_events[0]
    filtered = get(
        env,
        "/audit/events",
        params={
            "action": first["action"],
            "actor_id": first["actor_id"],
            "trace_id": first["trace_id"],
        },
    ).json()
    assert filtered and all(
        e["action"] == first["action"] and e["trace_id"] == first["trace_id"] for e in filtered
    )
    earlier = get(env, "/audit/events?limit=2&after=" + all_events[-1]["id"]).json()
    assert not ({e["id"] for e in earlier} & {e["id"] for e in all_events})
    assert get(env, "/audit/events?since=2027-01-01T00:00:00").status_code == 422
    assert get(env, path, "employee").status_code == 403


def test_console_writes_use_revision_and_queries_cannot_switch_tenant(env):
    kb_id = env["world"]["kb"]
    old = get(env, "/me").json()["revision"]
    payload = {"name": "First", "classification_floor": 0, "status": "ACTIVE"}
    assert mutate(env, f"/knowledge-bases/{kb_id}", payload, revision=old).status_code == 200
    assert mutate(env, f"/knowledge-bases/{kb_id}", payload, revision=old).status_code == 409
    headers = auth(env["tokens"]["admin"]) | {"X-Tenant-ID": str(env["world"]["b"]["tenant_id"])}
    assert env["client"].get("/api/v1/me/navigation", headers=headers).status_code == 401
