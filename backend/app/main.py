"""Application factory. Importing this module has no configuration or I/O side effects."""

import logging
from contextlib import asynccontextmanager
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app.core.config import Settings, load_settings
from app.core.logging import close_logging, configure_logging, trace_id_var

logger = logging.getLogger("jwm.api")


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings if settings is not None else load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        handlers = configure_logging(config)
        app.state.bootstrap_ready = True
        logger.info("application.started")
        try:
            yield
        finally:
            app.state.bootstrap_ready = False
            logger.info("application.stopped")
            close_logging(handlers)

    app = FastAPI(
        title="JWM Knowledge Base API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if config.is_production else "/docs",
        redoc_url=None,
        openapi_url=None if config.is_production else "/openapi.json",
    )
    app.state.settings = config
    app.state.bootstrap_ready = False

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        # Generate server-side IDs; never trust client-supplied trace/tenant/actor headers.
        trace_id = uuid4().hex
        token = trace_id_var.set(trace_id)
        started = perf_counter()
        try:
            try:
                response = await call_next(request)
            except Exception:
                logger.exception(
                    "request.failed", extra={"fields": {"error_code": "INTERNAL_ERROR"}}
                )
                response = JSONResponse(
                    status_code=500,
                    content={
                        "code": "INTERNAL_ERROR",
                        "message": "服务暂时不可用",
                        "trace_id": trace_id,
                    },
                )
            response.headers["X-Trace-ID"] = trace_id
            route = request.scope.get("route")
            logger.info(
                "request.completed",
                extra={
                    "fields": {
                        "method": request.method,
                        "route": getattr(route, "path", "unmatched"),
                        "status_code": response.status_code,
                        "duration_ms": round((perf_counter() - started) * 1000, 2),
                    }
                },
            )
            return response
        finally:
            trace_id_var.reset(token)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={
                "code": "VALIDATION_ERROR",
                "message": "请求参数不合法",
                "trace_id": trace_id_var.get(),
            },
        )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            headers=exc.headers,
            content={
                "code": f"HTTP_{exc.status_code}",
                "message": "请求无法处理",
                "trace_id": trace_id_var.get(),
            },
        )

    @app.get("/api/v1/health/live", tags=["health"])
    async def live():
        return {"status": "alive"}

    @app.get("/api/v1/health/ready", tags=["health"])
    async def ready():
        # P1 readiness only covers local bootstrap. Production stays closed until P2 probes exist.
        is_ready = app.state.bootstrap_ready and not config.is_production
        return JSONResponse(
            status_code=200 if is_ready else 503,
            content={
                "status": "ready" if is_ready else "not_ready",
                "scope": "bootstrap",
                "dependencies": "not_checked",
            },
        )

    return app
