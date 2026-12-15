import json
from uuid import uuid4

import pytest

from app.infrastructure.vector_index import VectorIndex


@pytest.fixture
def sdk(monkeypatch):
    # SDK import must never load the developer's root .env.
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    import pymilvus

    return pymilvus


def test_hybrid_requests_share_authorized_scope_and_use_bm25_and_rrf(sdk):
    class Client:
        def hybrid_search(self, collection, requests, **kwargs):
            self.requests, self.kwargs = requests, kwargs
            return [[{"id": str(uuid4()), "distance": 0.03}]]

    index = VectorIndex.__new__(VectorIndex)
    index.client, index.collection = Client(), "hybrid_test"
    tenant, version = uuid4(), uuid4()
    hits = index.search([1.0, 0.0], tenant, [version], limit=20, query="Redis 故障回滚")
    dense, sparse = index.client.requests
    assert dense.anns_field == "vector" and sparse.anns_field == "sparse"
    assert dense.expr == sparse.expr and str(tenant) in dense.expr and str(version) in dense.expr
    assert sparse.data == ["Redis 故障回滚"] and sparse.param["metric_type"] == "BM25"
    assert index.client.kwargs["ranker"].dict()["strategy"] == "rrf"
    assert len(hits) == 1
    assert index.search(None, tenant, [version], query="BM25 only")
    assert len(index.client.requests) == 1
    assert index.client.requests[0].anns_field == "sparse"
    with pytest.raises(ValueError):
        index.search([1.0], '" or true', [version], query="unsafe")
    with pytest.raises(ValueError):
        index.search([1.0], tenant, [version] * 601, query="too broad")
    assert index.search([1.0], tenant, [], query="empty") == []


def test_schema_builds_native_bm25_and_rejects_legacy_dense_collection(sdk):
    class Client:
        exists = False

        def has_collection(self, name):
            return self.exists

        def create_schema(self, **kwargs):
            self.schema = sdk.MilvusClient.create_schema(**kwargs)
            return self.schema

        def prepare_index_params(self):
            self.indexes = sdk.MilvusClient.prepare_index_params()
            return self.indexes

        def create_collection(self, *args, **kwargs):
            self.created = kwargs

        def describe_collection(self, name):
            return {"fields": [{"name": "vector", "params": {"dim": 2}}]}

    index = VectorIndex.__new__(VectorIndex)
    index.client, index.collection = Client(), "hybrid_test"
    index.ensure(2)
    schema = index.client.schema.to_dict()
    fields = {f["name"]: f for f in schema["fields"]}
    assert fields["sparse"]["type"] == sdk.DataType.SPARSE_FLOAT_VECTOR
    assert json.loads(fields["text"]["params"]["analyzer_params"])["tokenizer"] == "jieba"
    assert schema["functions"][0]["type"] == sdk.FunctionType.BM25
    assert schema["functions"][0]["output_field_names"] == ["sparse"]
    assert any(v.to_dict()["metric_type"] == "BM25" for v in index.client.indexes)
    index.client.exists = True
    with pytest.raises(ValueError, match="COLLECTION_REQUIRES_HYBRID_REINDEX"):
        index.ensure(2)
    with pytest.raises(ValueError, match="COLLECTION_DIMENSION_MISMATCH"):
        index.ensure(3)
