# Shared PostgreSQL fixtures keep their injection names.
# ruff: noqa: F811
import json
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
import test_p3_workflow as workflow
from cryptography.fernet import Fernet
from pydantic import SecretStr

from app.infrastructure import tables as t

pytestmark = workflow.pytestmark
pg, world, env = workflow.pg, workflow.world, workflow.env
run, post, upload, processed, auth = (
    workflow.run,
    workflow.post,
    workflow.upload,
    workflow.processed,
    workflow.auth,
)


class Gateway:
    def __init__(self):
        self.calls = []
        self.after_generate = None

    async def rerank(self, query, hits):
        self.calls.append(("rerank", query, hits))
        return hits, {"request_id": "fake-rerank", "usage": {"tokens": 1}}

    async def generate(self, query, hits):
        self.calls.append(("generate", query, hits))
        if self.after_generate:
            await self.after_generate()
        return "内容需要审核后使用。[S1]", {"request_id": "fake-chat", "usage": {"tokens": 2}}


@pytest.fixture
def rag(env):
    env["settings"].audit_encryption_key = SecretStr(Fernet.generate_key().decode())
    env["settings"].external_processing_enabled = True
    env["settings"].deepseek_model = "test-chat"
    env["settings"].rerank_model = "test-rerank"
    env["gateway"] = Gateway()
    env["client"].app.state.rag_gateway = env["gateway"]
    env["extra_ids"] = []

    async def vectors(database, settings, principal, query, versions):
        async with database.transaction(principal.tenant_id) as session:
            return (
                list(
                    (
                        await session.scalars(
                            sa.select(t.chunks.c.id).where(t.chunks.c.version_id.in_(versions))
                        )
                    ).all()
                )
                + env["extra_ids"]
            )

    env["client"].app.state.rag_vectors = vectors
    return env


def publish(rag, cloud=False):
    result = upload(rag, extra={"external_processing_allowed": cloud}).json()
    assert post(rag, f"/versions/{result['version_id']}/submit").status_code == 200
    processed(rag, result)
    assert post(rag, f"/versions/{result['version_id']}/approve", role="admin").status_code == 200
    assert (
        post(
            rag,
            f"/versions/{result['version_id']}/publish",
            role="admin",
            body={"expected_current_version_id": None},
        ).status_code
        == 200
    )
    return result


def query(rag, **extra):
    return post(
        rag,
        "/chat",
        role="reader",
        body={
            "query": "制度如何审核？",
            "use_external": True,
            "query_classification": 0,
            "kb_ids": [str(rag["world"]["kb"])],
            **extra,
        },
    )


def enable_cloud(rag):
    async def seed():
        async with rag["pg"][0].transaction(rag["world"]["a"]["tenant_id"]) as session:
            values = {
                "tenant_id": rag["world"]["a"]["tenant_id"],
                "enabled": True,
                "providers": ["deepseek", "dashscope"],
                "regions": ["cn"],
                "max_classification": 0,
            }
            await session.execute(t.tenant_model_policies.insert().values(**values))
            await session.execute(
                t.company_model_policies.insert().values(
                    **values, company_id=rag["world"]["company"]
                )
            )

    run(seed())


def test_extractive_search_ciphertext_history_and_citations(rag):
    version = publish(rag)
    response = query(rag)
    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["mode"] == "extractive" and answer["citations"]
    assert rag["gateway"].calls == []
    citation = answer["citations"][0]
    assert (
        rag["client"]
        .get("/api/v1/citations/" + citation["id"], headers=auth(rag["tokens"]["reader"]))
        .status_code
        == 200
    )
    history = rag["client"].get(
        "/api/v1/conversations/" + answer["conversation_id"], headers=auth(rag["tokens"]["reader"])
    )
    assert history.status_code == 200 and len(history.json()["messages"]) == 2
    assert (
        rag["client"]
        .get(
            "/api/v1/conversations/" + answer["conversation_id"],
            headers=auth(rag["tokens"]["employee"]),
        )
        .status_code
        == 404
    )

    async def inspect():
        async with rag["pg"][1].transaction(rag["world"]["a"]["tenant_id"]) as session:
            row = (
                (
                    await session.execute(
                        sa.select(t.query_runs).where(t.query_runs.c.id == UUID(answer["run_id"]))
                    )
                )
                .mappings()
                .one()
            )
            assert b"\xe5\x88\xb6\xe5\xba\xa6" not in row["query_ciphertext"]
            assert row["status"] == "COMPLETE"

    run(inspect())
    assert (
        post(rag, f"/documents/{version['document_id']}/withdraw", role="admin").status_code == 200
    )
    history = rag["client"].get(
        "/api/v1/conversations/" + answer["conversation_id"], headers=auth(rag["tokens"]["reader"])
    )
    assert all(row["status"] == "REDACTED" for row in history.json()["messages"])
    assert (
        rag["client"]
        .get("/api/v1/citations/" + citation["id"], headers=auth(rag["tokens"]["reader"]))
        .status_code
        == 404
    )


def test_cloud_requires_tenant_company_document_and_query_policy(rag):
    publish(rag, cloud=True)
    enable_cloud(rag)
    response = query(rag)
    assert response.status_code == 200, response.text
    assert response.json()["mode"] == "generated"
    assert [call[0] for call in rag["gateway"].calls] == ["rerank", "generate"]
    assert query(rag, query_classification=3).json()["mode"] == "extractive"
    assert len(rag["gateway"].calls) == 2


@pytest.mark.parametrize("gate", ["tenant", "company", "document", "runtime"])
def test_each_closed_outbound_gate_prevents_all_cloud_calls(rag, gate):
    publish(rag, cloud=gate != "document")
    enable_cloud(rag)
    if gate == "runtime":
        rag["settings"].external_processing_enabled = False
    elif gate in {"tenant", "company"}:

        async def disable():
            table = t.tenant_model_policies if gate == "tenant" else t.company_model_policies
            async with rag["pg"][0].transaction(rag["world"]["a"]["tenant_id"]) as session:
                await session.execute(table.update().values(enabled=False))

        run(disable())
    assert query(rag).json()["mode"] == "extractive"
    assert rag["gateway"].calls == []


def test_answer_is_discarded_if_source_changes_during_generation(rag):
    version = publish(rag, cloud=True)
    enable_cloud(rag)

    async def revoke():
        async with rag["pg"][0].transaction(rag["world"]["a"]["tenant_id"]) as session:
            await session.execute(
                t.documents.update()
                .where(t.documents.c.id == UUID(version["document_id"]))
                .values(current_version_id=None)
            )

    rag["gateway"].after_generate = revoke
    response = query(rag)
    assert response.status_code == 409, response.text
    assert "内容需要审核" not in response.text
    assert response.json()["code"] == "EVIDENCE_CHANGED"


def test_no_evidence_no_model_calls_and_sse_is_buffered(rag):
    response = query(rag)
    assert response.status_code == 200 and response.json()["mode"] == "no_evidence"
    assert rag["gateway"].calls == []
    publish(rag)
    response = post(
        rag, "/chat/stream", role="reader", body={"query": "制度审核", "use_external": False}
    )
    assert response.status_code == 200
    assert "event: progress" in response.text and "event: answer" in response.text
    assert response.text.index("event: progress") < response.text.index("event: answer")


def test_vector_candidates_not_authorized_are_filtered_before_models(rag):
    publish(rag, cloud=True)
    enable_cloud(rag)
    rag["extra_ids"] = [uuid4()]
    response = query(rag)
    assert response.status_code == 200
    assert all(
        str(rag["extra_ids"][0]) not in json.dumps(call[2], default=str)
        for call in rag["gateway"].calls
    )

    async def inspect():
        async with rag["pg"][1].transaction(rag["world"]["a"]["tenant_id"]) as session:
            count = await session.scalar(
                sa.select(sa.func.count())
                .select_from(t.audit_events)
                .where(t.audit_events.c.action == "retrieval.filtered")
            )
            assert count >= 1

    run(inspect())


def test_old_unpublished_versions_are_excluded_and_audit_body_has_separate_permission(rag):
    version = publish(rag)
    upload(rag, document_id=version["document_id"], data=b"# secret draft", name="secret.md")
    response = query(rag)
    assert response.status_code == 200
    assert "secret draft" not in response.text
    run_id = response.json()["run_id"]
    assert (
        rag["client"]
        .get("/api/v1/query-runs/" + run_id, headers=auth(rag["tokens"]["reader"]))
        .status_code
        == 403
    )
    detail = rag["client"].get("/api/v1/query-runs/" + run_id, headers=auth(rag["tokens"]["admin"]))
    assert detail.status_code == 200 and "query_ciphertext" not in detail.text
