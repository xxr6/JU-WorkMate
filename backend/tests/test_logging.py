import json
import logging

from app.core.logging import close_logging, configure_logging, trace_id_var


def test_nested_redaction_exception_and_trace(settings):
    handlers = configure_logging(settings)
    token = trace_id_var.set("test-trace")
    try:
        logger = logging.getLogger("jwm.test")
        logger.info(
            "safe.event",
            extra={
                "fields": {
                    "nested": [{"password": "unknown-password", "authorization": "Bearer unknown"}],
                    "note": settings.jwt_secret.get_secret_value(),
                    "prompt": "confidential document",
                    "dsn_example": "postgresql://user:password@host/db",
                    "job_id": "job-1",
                }
            },
        )
        try:
            raise RuntimeError("secret-exception-with-private-body")
        except RuntimeError:
            logger.exception("worker.failed")
    finally:
        trace_id_var.reset(token)
        close_logging(handlers)
    text = next(settings.log_dir.rglob("*.jsonl")).read_text(encoding="utf-8")
    for secret in [
        "unknown-password",
        "Bearer unknown",
        "confidential document",
        "secret-exception-with-private-body",
        settings.jwt_secret.get_secret_value(),
    ]:
        assert secret not in text
    records = [json.loads(line) for line in text.splitlines()]
    assert records[0]["trace_id"] == "test-trace"
    assert records[0]["fields"]["job_id"] == "job-1"
    assert records[1]["error_type"] == "RuntimeError"
    assert records[1]["stacktrace"]


def test_rotation_and_reconfiguration_dont_duplicate_handlers(settings):
    settings.log_max_bytes = 1024
    settings.log_backup_count = 2
    configure_logging(settings)
    handlers = configure_logging(settings)
    try:
        logger = logging.getLogger("jwm")
        assert len(logger.handlers) == 2
        for _ in range(25):
            logger.info("rotation.event", extra={"fields": {"padding": "x" * 300}})
    finally:
        close_logging(handlers)
    files = list(settings.log_dir.rglob("*.jsonl*"))
    assert len(files) == 3
    for file in files:
        for line in file.read_text(encoding="utf-8").splitlines():
            assert json.loads(line)["event"] == "rotation.event"
