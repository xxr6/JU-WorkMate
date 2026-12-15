"""Regression tests for employee provisioning, sharing, archive and delete constraints."""

# ruff: noqa: F811
from uuid import uuid4

import sqlalchemy as sa
import test_p4_retrieval as p4
from test_p5_console import get, mutate

from app.infrastructure import tables as t

pytestmark = p4.pytestmark
pg, world, env, rag = p4.pg, p4.world, p4.env, p4.rag


def test_create_employee_assigns_role_and_department_atomically_without_org_read(rag):
    world = rag["world"]
    name = "business" + uuid4().hex[:8]
    response = mutate(
        rag,
        "/members",
        {
            "login_name": name,
            "password": "Employee-test-123",
            "clearance_level": 1,
            "allowed_regions": ["cn"],
            "company_id": str(world["company"]),
            "department_id": str(world["child"]),
            "position_id": str(world["position"]),
        },
        method="POST",
    )
    assert response.status_code == 200, response.text
    member = response.json()["id"]
    pair = (
        rag["client"]
        .post(
            "/api/v1/auth/login",
            json={
                "tenant_id": str(world["a"]["tenant_id"]),
                "login_name": name,
                "password": "Employee-test-123",
            },
        )
        .json()
    )
    headers = p4.auth(pair)
    nav = rag["client"].get("/api/v1/me/navigation", headers=headers).json()
    assert "document.read" in nav["permissions"] and "organization.read" not in nav["permissions"]
    assert nav["assignments"][0]["department_id"] == str(world["child"])
    # Sharing is derived from department membership, with no manual per-user ACL repair.
    assert (
        mutate(
            rag,
            f"/knowledge-bases/{world['kb']}",
            {
                "name": "Department library",
                "classification_floor": 0,
                "visibility": "DEPARTMENT",
                "access_department_id": str(world["department"]),
                "include_descendants": True,
            },
        ).status_code
        == 200
    )
    p4.publish(rag)
    result = rag["client"].post(
        "/api/v1/chat", headers=headers, json={"query": "制度审核", "kb_ids": [str(world["kb"])]}
    )
    assert result.status_code == 200 and result.json()["citations"]
    assert rag["gateway"].calls == []
    assert (
        rag["client"]
        .get(f"/api/v1/knowledge-bases/{world['kb']}/upload-options", headers=headers)
        .status_code
        == 200
    )
    detail = get(rag, f"/members/{member}").json()
    assert detail["role_ids"] and detail["department_id"] == str(world["child"])
    listed = next(row for row in get(rag, "/members").json() if row["id"] == member)
    assert listed["department_id"] == str(world["child"])
    removal = mutate(rag, f"/positions/{world['position']}", {}, method="DELETE")
    assert removal.status_code == 409
    assert removal.json()["code"] == "ORGANIZATION_HAS_MEMBERS"


def test_invalid_employee_assignment_rolls_back_account(env):
    name = "invalid" + uuid4().hex[:8]
    response = mutate(
        env,
        "/members",
        {
            "login_name": name,
            "password": "Long-test-password",
            "clearance_level": 0,
            "allowed_regions": ["cn"],
            "company_id": str(env["world"]["company"]),
            "department_id": str(uuid4()),
        },
        method="POST",
    )
    assert response.status_code == 404

    async def inspect():
        async with env["pg"][0].transaction(env["world"]["a"]["tenant_id"]) as session:
            assert (
                await session.scalar(sa.select(t.users.c.id).where(t.users.c.login_name == name))
                is None
            )

    p4.run(inspect())


def test_simple_password_and_demo_endpoint_are_disabled_outside_local_demo(env):
    env["settings"].demo_mode = True  # Test schema is never eligible for demo credentials.
    response = mutate(
        env,
        "/members",
        {"login_name": "short" + uuid4().hex[:8], "password": "123456", "allowed_regions": ["cn"]},
        method="POST",
    )
    assert response.status_code == 422 and response.json()["code"] == "PASSWORD_TOO_SHORT"
    assert get(env, "/demo/accounts").status_code == 404


def test_repeated_upload_versions_manual_submit_and_archive_newest_only(rag):
    first = p4.publish(rag)
    duplicate = p4.upload(rag, data="# 制度\n新版要求五分钟内完成审核。".encode()).json()
    assert duplicate["document_id"] == first["document_id"] and duplicate["version_no"] == 2
    assert duplicate["review_status"] == "DRAFT"
    before = p4.query(rag).json()
    assert all(c["version_id"] == first["version_id"] for c in before["citations"])
    assert (
        p4.post(rag, f"/versions/{duplicate['version_id']}/approve", role="admin").status_code
        == 409
    )
    p4.post(rag, f"/versions/{duplicate['version_id']}/submit")
    p4.processed(rag, duplicate)
    p4.post(rag, f"/versions/{duplicate['version_id']}/approve", role="admin")
    response = p4.post(
        rag,
        f"/versions/{duplicate['version_id']}/publish",
        role="admin",
        body={"expected_current_version_id": first["version_id"]},
    )
    assert response.status_code == 200, response.text
    after = p4.query(rag).json()
    assert after["citations"] and all(
        c["version_id"] == duplicate["version_id"] for c in after["citations"]
    )
    archive = get(rag, "/archives", "employee")
    assert archive.status_code == 200, archive.text
    assert first["version_id"] in {v["id"] for v in archive.json()}
    assert duplicate["version_id"] not in {v["id"] for v in archive.json()}
    assert get(rag, "/archives", "reader").json() == []


def test_library_department_scope_deny_precedence_and_soft_delete(rag):
    p4.publish(rag)

    async def remove_grants():
        async with rag["pg"][0].transaction(rag["world"]["a"]["tenant_id"]) as session:
            await session.execute(
                t.kb_grants.delete().where(
                    t.kb_grants.c.member_id == rag["identities"]["reader"]["member_id"]
                )
            )

    p4.run(remove_grants())
    kb = rag["world"]["kb"]
    payload = {
        "name": "Scoped",
        "classification_floor": 0,
        "visibility": "DEPARTMENT",
        "access_department_id": str(rag["world"]["department"]),
        "include_descendants": False,
    }
    assert mutate(rag, f"/knowledge-bases/{kb}", payload).status_code == 200
    assert get(rag, "/knowledge-bases", "reader").json() == []
    assert p4.query(rag).json()["mode"] == "no_evidence"
    assert (
        mutate(rag, f"/knowledge-bases/{kb}", payload | {"include_descendants": True}).status_code
        == 200
    )
    assert p4.query(rag).json()["citations"]
    assert mutate(rag, f"/knowledge-bases/{kb}", {}, method="DELETE").status_code == 200
    assert p4.query(rag).json()["mode"] == "no_evidence"
    assert get(rag, "/knowledge-bases").json() == []
    assert get(rag, f"/knowledge-bases/{kb}/documents").status_code == 404


def test_specified_document_department_is_frozen_and_filters_retrieval(rag):
    first = p4.upload(
        rag,
        extra={
            "visibility": "DEPARTMENT",
            "access_department_id": str(rag["world"]["department"]),
            "include_descendants": False,
        },
    ).json()
    p4.post(rag, f"/versions/{first['version_id']}/submit")
    p4.processed(rag, first)
    p4.post(rag, f"/versions/{first['version_id']}/approve", role="admin")
    p4.post(
        rag,
        f"/versions/{first['version_id']}/publish",
        role="admin",
        body={"expected_current_version_id": None},
    )
    assert p4.query(rag).json()["mode"] == "no_evidence"
    version = p4.upload(
        rag,
        extra={
            "visibility": "DEPARTMENT",
            "access_department_id": str(rag["world"]["department"]),
            "include_descendants": True,
        },
    ).json()
    p4.post(rag, f"/versions/{version['version_id']}/submit")
    p4.processed(rag, version)
    p4.post(rag, f"/versions/{version['version_id']}/approve", role="admin")
    p4.post(
        rag,
        f"/versions/{version['version_id']}/publish",
        role="admin",
        body={"expected_current_version_id": first["version_id"]},
    )
    assert p4.query(rag).json()["citations"]


def test_role_department_position_delete_constraints_and_member_removal(env):
    role = mutate(
        env,
        "/roles",
        {"code": "custom" + uuid4().hex[:6], "name": "QA role", "permissions": ["document.read"]},
        method="POST",
    ).json()["id"]
    binding = mutate(
        env,
        "/role-bindings",
        {
            "role_id": role,
            "member_id": str(env["identities"]["reader"]["member_id"]),
            "scope_type": "TENANT",
        },
        method="POST",
    ).json()["id"]
    response = mutate(env, f"/roles/{role}", {}, method="DELETE")
    assert response.status_code == 409 and response.json()["code"] == "ROLE_IN_USE"
    assert mutate(env, f"/role-bindings/{binding}", {}, method="DELETE").status_code == 200
    assert mutate(env, f"/roles/{role}", {}, method="DELETE").status_code == 200
    response = mutate(env, f"/departments/{env['world']['child']}", {}, method="DELETE")
    assert response.status_code == 409 and response.json()["code"] == "ORGANIZATION_HAS_MEMBERS"
    member = str(env["identities"]["reader"]["member_id"])
    assert mutate(env, f"/members/{member}", {}, method="DELETE").status_code == 200
    assert get(env, "/me", "reader").status_code == 401
    assert member not in {row["id"] for row in get(env, "/members").json()}
    assert get(env, "/dashboard", "employee").status_code == 200
    assert get(env, "/operations", "employee").status_code == 403


def test_including_descendants_never_grants_a_sibling_department(rag):
    from app.modules.organization.service import rebuild_closure

    p4.publish(rag)
    sibling = uuid4()

    async def seed():
        async with rag["pg"][0].transaction(rag["world"]["a"]["tenant_id"]) as session:
            await session.execute(
                t.departments.insert().values(
                    id=sibling,
                    tenant_id=rag["world"]["a"]["tenant_id"],
                    company_id=rag["world"]["company"],
                    code="sibling",
                    name="Other division",
                )
            )
            await rebuild_closure(
                session, t.departments, t.department_closure, rag["world"]["a"]["tenant_id"]
            )
            await session.execute(
                t.kb_grants.delete().where(
                    t.kb_grants.c.member_id == rag["identities"]["reader"]["member_id"]
                )
            )

    p4.run(seed())
    kb = rag["world"]["kb"]
    payload = {
        "name": "Other department",
        "classification_floor": 0,
        "visibility": "DEPARTMENT",
        "access_department_id": str(sibling),
        "include_descendants": True,
    }
    assert mutate(rag, f"/knowledge-bases/{kb}", payload).status_code == 200
    assert get(rag, "/knowledge-bases", "reader").json() == []
    assert p4.query(rag).json()["mode"] == "no_evidence"
    assert (
        mutate(
            rag,
            f"/knowledge-bases/{kb}",
            payload | {"access_department_id": str(rag["world"]["department"])},
        ).status_code
        == 200
    )
    assert p4.query(rag).json()["citations"]
