import asyncio
import os

import httpx
import pytest

from app.core.config import Settings
from app.modules.console import monitoring as m


def config(**kwargs):
    return Settings(_env_file=None, jwt_secret="x" * 40, **kwargs)


def test_addresses_remove_credentials_and_queries_and_reject_unsafe_links():
    assert m.safe_url("https://user:secret@host:9000/path?token=secret#secret") == (
        "https://host:9000/path"
    )
    assert m.http_link("javascript://alert(1)") is None
    assert m.http_link("tcp://host:5432") is None
    assert m.safe_url("http://host:invalid") is None
    assert m.safe_url("http://[::1]:9000/") == "http://[::1]:9000/"


def test_host_metrics_are_current_process_and_real_units():
    host = m.host_snapshot()
    assert host["process"]["pid"] == os.getpid()
    assert host["process"]["rss"] > 0 and host["memory"]["total"] > 0
    assert 0 <= host["cpu_percent"] <= 100
    assert host["logical_cores"] == len(host["cpu_cores"])


def test_probe_failure_is_partial_redacted_and_cached_for_concurrent_readers(monkeypatch):
    monitor = m.Monitor(config(redis_host="redis", milvus_uri="http://milvus:19530"))
    calls = []

    def check(key):
        calls.append(key)
        if key == "redis":
            raise ValueError("credential=private-password")
        return "read-only check passed"

    monkeypatch.setattr(monitor, "check", check)
    monkeypatch.setattr(m, "host_snapshot", lambda: {"hostname": "fixture"})

    async def run():
        return await asyncio.gather(monitor.snapshot(), monitor.snapshot())

    a, b = asyncio.run(run())
    assert a is b and sorted(calls) == ["milvus", "redis"]
    rows = {row["key"]: row for row in a["services"]}
    assert rows["redis"]["status"] == "down"
    assert rows["milvus"]["status"] == "up"
    assert rows["embedding"]["status"] == "unconfigured"
    assert rows["deepseek"]["status"] == "disabled"
    assert "private-password" not in str(a)


def test_bad_embedding_config_does_not_break_other_service_results(monkeypatch):
    monitor = m.Monitor(config(embedding_url="ftp://bad", embedding_model="model"))
    monkeypatch.setattr(m, "host_snapshot", lambda: {})
    result = asyncio.run(monitor.snapshot())
    assert len(result["services"]) == 6
    assert next(r for r in result["services"] if r["key"] == "embedding")["status"] == "down"


def test_tei_health_and_model_info_are_supported_without_embedding_calls(monkeypatch):
    requests = []

    def respond(request):
        requests.append(request.url.path)
        assert request.method == "GET"
        if request.url.path == "/v1/models":
            return httpx.Response(404)
        if request.url.path == "/health":
            return httpx.Response(200)
        return httpx.Response(200, json={"model_id": "/models/bge-large-zh-v1.5"})

    client_type = httpx.Client
    monkeypatch.setattr(
        m.httpx, "Client", lambda **kw: client_type(transport=httpx.MockTransport(respond), **kw)
    )
    monitor = m.Monitor(
        config(embedding_url="http://embedding:8081", embedding_model="BAAI/bge-large-zh-v1.5")
    )
    assert "TEI" in monitor.check("embedding")
    assert requests == ["/v1/models", "/health", "/info"]
    monitor.settings.embedding_model = "different-model"
    with pytest.raises(ValueError, match="MODEL_NOT_AVAILABLE"):
        monitor.check("embedding")


def test_host_collection_failure_does_not_hide_service_checks(monkeypatch):
    def fail():
        raise OSError("host inaccessible")

    monkeypatch.setattr(m, "host_snapshot", fail)
    result = asyncio.run(m.Monitor(config()).snapshot())
    assert result["host"] is None and len(result["services"]) == 6


def test_probe_deadline_is_reported_as_failure(monkeypatch):
    monitor = m.Monitor(config(redis_host="redis"))

    async def timeout(task, timeout):
        task.close()
        raise TimeoutError()

    monkeypatch.setattr(m.asyncio, "wait_for", timeout)
    row = asyncio.run(monitor.probe(monitor.definitions()[0]))
    assert row["status"] == "down" and row["latency_ms"] is not None
