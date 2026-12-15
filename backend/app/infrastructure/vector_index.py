import logging
import math
import os
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.core.config import ConfigurationError


def embedding_endpoint(settings):
    if not settings.embedding_url or not settings.embedding_model:
        raise ConfigurationError("Embedding settings are incomplete")
    endpoint = settings.embedding_url
    if "://" not in endpoint:
        endpoint = "http://" + endpoint
    parsed = urlsplit(endpoint)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username:
        raise ConfigurationError("Invalid EMBEDDING_URL")
    netloc = parsed.netloc
    if settings.embedding_port and not parsed.port:
        netloc += ":" + str(settings.embedding_port)
    path = parsed.path.rstrip("/")
    if not path.endswith("/embeddings"):
        path += "/embeddings" if path.endswith("/v1") else "/v1/embeddings"
    return urlunsplit((parsed.scheme, netloc, path, "", ""))


def embed(settings, texts):
    with httpx.Client(timeout=45, trust_env=False) as client:
        response = client.post(
            embedding_endpoint(settings),
            json={"model": settings.embedding_model, "input": texts, "encoding_format": "float"},
        )
        response.raise_for_status()
        data = sorted(response.json()["data"], key=lambda row: row["index"])
        if [row["index"] for row in data] != list(range(len(texts))):
            raise ValueError("EMBEDDING_RESPONSE_MISMATCH")
        vectors = [row["embedding"] for row in data]
        dimension = settings.embedding_dimension or (len(vectors[0]) if vectors else 0)
        if not dimension or any(
            len(v) != dimension
            or any(type(x) not in (float, int) or not math.isfinite(x) for x in v)
            for v in vectors
        ):
            raise ValueError("EMBEDDING_DIMENSION_MISMATCH")
        return vectors


class VectorIndex:
    def __init__(self, settings, *, timeout=15):
        # pymilvus.settings calls load_dotenv() at import. Never let it import unrelated
        # migration credentials into the process environment or override explicit settings.
        previous = os.environ.get("PYTHON_DOTENV_DISABLED")
        os.environ["PYTHON_DOTENV_DISABLED"] = "1"
        try:
            from pymilvus import MilvusClient
        finally:
            if previous is None:
                os.environ.pop("PYTHON_DOTENV_DISABLED", None)
            else:
                os.environ["PYTHON_DOTENV_DISABLED"] = previous
        logging.getLogger("pymilvus").setLevel(logging.CRITICAL + 1)
        self.settings = settings
        self.collection = settings.milvus_collection
        self.client = MilvusClient(
            uri=settings.milvus_uri,
            user=settings.milvus_user or "",
            password=settings.milvus_password.get_secret_value()
            if settings.milvus_password
            else "",
            db_name=settings.milvus_db or "default",
            timeout=timeout,
            grpc_options={"grpc.enable_http_proxy": 0},
        )

    def ensure(self, dimension):
        from pymilvus import DataType

        if self.client.has_collection(self.collection):
            description = self.client.describe_collection(self.collection)
            field = next(f for f in description["fields"] if f["name"] == "vector")
            if int(field["params"]["dim"]) != dimension:
                raise ValueError("COLLECTION_DIMENSION_MISMATCH")
            return
        schema = self.client.create_schema(auto_id=False, enable_dynamic_field=False)
        for name in ("chunk_id", "tenant_id", "version_id", "ingestion_run_id"):
            schema.add_field(name, DataType.VARCHAR, max_length=36, is_primary=name == "chunk_id")
        schema.add_field("vector", DataType.FLOAT_VECTOR, dim=dimension)
        index = self.client.prepare_index_params()
        index.add_index(
            field_name="vector",
            index_type="HNSW",
            metric_type="COSINE",
            params={"M": 16, "efConstruction": 128},
        )
        self.client.create_collection(
            self.collection, schema=schema, index_params=index, consistency_level="Strong"
        )

    def upsert(self, rows):
        self.client.upsert(self.collection, rows, timeout=30)
        ids = [row["chunk_id"] for row in rows]
        found = self.client.get(
            self.collection,
            ids=ids,
            output_fields=["chunk_id"],
            consistency_level="Strong",
            timeout=30,
        )
        if {row["chunk_id"] for row in found} != set(ids):
            raise ValueError("INDEX_NOT_VISIBLE")

    def close(self):
        self.client.close()

    def search(self, vector, tenant_id, version_ids, limit=80):
        # Values are UUIDs resolved by the server, never arbitrary client filter strings.
        import json
        from uuid import UUID

        tenant = str(UUID(str(tenant_id)))
        versions = [str(UUID(str(value))) for value in version_ids]
        expression = f'tenant_id == "{tenant}" and version_id in {json.dumps(versions)}'
        results = self.client.search(
            self.collection,
            [vector],
            filter=expression,
            limit=limit,
            output_fields=["chunk_id"],
            consistency_level="Strong",
            search_params={"metric_type": "COSINE", "params": {"ef": max(128, limit)}},
            timeout=20,
        )
        rows = []
        for row in results[0]:
            key = row.get("id") or row.get("chunk_id") or row.get("entity", {}).get("chunk_id")
            if key is None:
                raise ValueError("VECTOR_PRIMARY_KEY_MISSING")
            rows.append({"chunk_id": key, "score": row["distance"]})
        return rows
