"""JSON logging with process-specific rotation and conservative redaction."""

import json
import logging
import os
import re
import sys
import traceback
from contextvars import ContextVar
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from typing import Any

from app.core.config import Settings

trace_id_var: ContextVar[str | None] = ContextVar("trace_id", default=None)
_SENSITIVE = re.compile(
    r"password|secret|token|authorization|cookie|api.?key|access.?key|"
    r"connection|dsn|prompt|query|content|body|headers",
    re.I,
)


class JsonFormatter(logging.Formatter):
    def __init__(self, settings: Settings):
        super().__init__()
        self.service = settings.service_name
        self.environment = settings.app_env
        self.secrets = sorted(settings.secret_values(), key=len, reverse=True)

    def clean(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {
                str(key): "[REDACTED]" if _SENSITIVE.search(str(key)) else self.clean(item)
                for key, item in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [self.clean(item) for item in value]
        if not isinstance(value, (str, int, float, bool, type(None))):
            return "[OBJECT]"
        if not isinstance(value, str):
            return value
        for secret in self.secrets:
            value = value.replace(secret, "[REDACTED]")
        value = re.sub(r"(?i)bearer\s+\S+", "Bearer [REDACTED]", value)
        value = re.sub(r"(\w+://)[^\s/@]+:[^\s/@]+@", r"\1[REDACTED]@", value)
        value = re.sub(
            r"(?i)((?:password|secret|token|api_key)\s*[=:]\s*)[^\s,;&]+",
            r"\1[REDACTED]",
            value,
        )
        return value

    def format(self, record: logging.LogRecord) -> str:
        data = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "service": self.service,
            "environment": self.environment,
            "logger": record.name,
            "trace_id": trace_id_var.get(),
            "request_id": trace_id_var.get(),
            "event": record.getMessage(),
        }
        # Only explicitly structured fields are accepted; never dump a LogRecord/request.
        data["fields"] = self.clean(getattr(record, "fields", {}))
        if record.exc_info and record.exc_info[0]:
            data["error_type"] = record.exc_info[0].__name__
            # Exclude exception messages, source code and local variables (may contain secrets).
            data["stacktrace"] = [
                {"file": frame.filename, "line": frame.lineno, "function": frame.name}
                for frame in traceback.extract_tb(record.exc_info[2])
            ]
        return json.dumps(self.clean(data), ensure_ascii=False, allow_nan=False)


def configure_logging(settings: Settings) -> tuple[logging.Handler, ...]:
    directory = settings.log_dir / settings.service_name
    directory.mkdir(parents=True, exist_ok=True)
    formatter = JsonFormatter(settings)
    file_handler = RotatingFileHandler(
        directory / f"{settings.service_name}-{os.getpid()}.jsonl",
        maxBytes=settings.log_max_bytes,
        backupCount=settings.log_backup_count,
        encoding="utf-8",
        delay=True,
    )
    console = logging.StreamHandler(sys.stderr)
    handlers = (file_handler, console)
    logger = logging.getLogger("jwm")
    logger.setLevel(settings.log_level)
    logger.propagate = False
    for old in list(logger.handlers):
        logger.removeHandler(old)
        old.close()
    for handler in handlers:
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    return handlers


def close_logging(handlers: tuple[logging.Handler, ...]) -> None:
    logger = logging.getLogger("jwm")
    for handler in handlers:
        logger.removeHandler(handler)
        handler.close()
