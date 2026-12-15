# ruff: noqa: F811
from types import SimpleNamespace

import sqlalchemy as sa
import test_p4_retrieval as p4

from app.infrastructure import tables as t
from app.modules.retrieval import service

pytestmark = p4.pytestmark
pg, world, env, rag = p4.pg, p4.world, p4.env, p4.rag


def test_embedding_outage_preserves_native_bm25_candidates(rag, monkeypatch):
    result = p4.publish(rag)

    async def ids():
        async with rag["pg"][0].transaction(rag["world"]["a"]["tenant_id"]) as session:
            return list(
                await session.scalars(
                    sa.select(t.chunks.c.id).where(t.chunks.c.version_id == result["version_id"])
                )
            )

    chunk_ids = p4.run(ids())

    def unavailable(*args):
        raise RuntimeError("embedding unavailable")

    class Index:
        closed = False

        def __init__(self, settings):
            pass

        def search(self, vector, tenant, versions, limit, *, query):
            assert vector is None and query == "制度审核"
            assert str(versions[0]) == result["version_id"]
            return [{"chunk_id": str(value), "score": 0.01} for value in chunk_ids]

        def close(self):
            Index.closed = True

    monkeypatch.setattr(service, "embed", unavailable)
    monkeypatch.setattr(service, "VectorIndex", Index)
    found = p4.run(
        service.vector_candidates(
            rag["pg"][0],
            rag["settings"],
            SimpleNamespace(tenant_id=rag["world"]["a"]["tenant_id"]),
            "制度审核",
            [result["version_id"]],
        )
    )
    assert found == chunk_ids and found.sparse_only and Index.closed


def test_sparse_only_warning_and_empty_hybrid_do_not_use_substring_ranking(rag):
    p4.publish(rag)
    original = rag["client"].app.state.rag_vectors

    async def sparse(*args):
        return service.HybridCandidates(await original(*args), sparse_only=True)

    rag["client"].app.state.rag_vectors = sparse
    response = p4.query(rag)
    assert response.status_code == 200 and response.json()["citations"]
    assert "DENSE_SEARCH_UNAVAILABLE" in response.json()["warnings"]
    assert "KEYWORD_FALLBACK_NOT_BM25" not in response.json()["warnings"]

    async def empty(*args):
        return []

    rag["client"].app.state.rag_vectors = empty
    response = p4.query(rag)
    assert response.status_code == 200 and response.json()["citations"] == []
    assert "KEYWORD_FALLBACK_NOT_BM25" not in response.json()["warnings"]
