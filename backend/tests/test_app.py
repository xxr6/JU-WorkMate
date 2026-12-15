import json

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.main import create_app


def test_lifespan_health_and_trace_isolation(settings):
    app = create_app(settings)
    with TestClient(app) as client:
        first = client.get("/api/v1/health/live", headers={"X-Trace-ID": "untrusted"})
        second = client.get("/api/v1/health/ready")
        assert first.json() == {"status": "alive"}
        assert first.headers["X-Trace-ID"] != "untrusted"
        assert first.headers["X-Trace-ID"] != second.headers["X-Trace-ID"]
        assert second.status_code == 200
        assert second.json()["dependencies"] == "not_checked"
    assert app.state.bootstrap_ready is False


def test_errors_and_access_logs_never_include_request_values(settings):
    app = create_app(settings)

    @app.get("/failure")
    async def failure():
        raise RuntimeError("private-error-body")

    @app.get("/numbers")
    async def numbers(value: int):
        return {"value": value}

    @app.get("/denied")
    async def denied():
        raise HTTPException(403, "private-denial-detail")

    with TestClient(app) as client:
        for url, expected in [
            ("/failure?token=private-query-token", 500),
            ("/numbers?value=private-invalid-value", 422),
            ("/denied", 403),
            ("/missing-private-path", 404),
        ]:
            response = client.get(url, headers={"Authorization": "Bearer private-header"})
            assert response.status_code == expected
            assert response.json()["trace_id"] == response.headers["X-Trace-ID"]
            assert "private" not in response.text
    text = next(settings.log_dir.rglob("*.jsonl")).read_text(encoding="utf-8")
    assert "private" not in text
    for line in text.splitlines():
        json.loads(line)


def test_production_docs_disabled_and_dependency_readiness_closed(settings):
    settings.app_env = "production"
    with TestClient(create_app(settings)) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404
        assert client.get("/api/v1/health/live").status_code == 200
        assert client.get("/api/v1/health/ready").status_code == 503
