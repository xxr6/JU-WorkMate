"""Application factory. Importing this module has no configuration or I/O side effects."""

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException

from app.api import router
from app.core.config import PROJECT_ROOT, Settings, load_settings
from app.core.errors import SecurityError
from app.core.logging import close_logging, configure_logging, trace_id_var
from app.core.upload_limit import UploadLimit
from app.infrastructure.database import Database
from app.infrastructure.storage import ObjectStore
from app.modules.audit.service import record
from app.modules.console.routes import router as console_router
from app.modules.knowledge.routes import router as documents_router
from app.modules.retrieval.routes import router as retrieval_router

logger = logging.getLogger("jwm.api")


def create_app(
    settings: Settings | None = None,
    *,
    database: Database | None = None,
    object_store=None,
    rag_gateway=None,
    rag_vectors=None,
) -> FastAPI:
    config = (
        settings
        if settings is not None
        else load_settings(Path(os.environ.get("JWM_ENV_FILE", PROJECT_ROOT / ".env")))
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        handlers = configure_logging(config)
        app.state.database = database or (Database(config) if config.database_enabled else None)
        app.state.database_ready = False
        app.state.object_store = object_store or (
            ObjectStore(config) if config.storage_enabled else None
        )
        if app.state.database is not None:
            try:
                await app.state.database.check_runtime()
                app.state.database_ready = True
            except Exception:
                logger.error("database.not_ready")
        app.state.bootstrap_ready = True
        logger.info("application.started")
        try:
            yield
        finally:
            app.state.bootstrap_ready = False
            if app.state.database is not None:
                await app.state.database.close()
            logger.info("application.stopped")
            close_logging(handlers)

    app = FastAPI(
        title="JWM Knowledge Base API",
        version="0.6.0",
        lifespan=lifespan,
        docs_url=None if config.is_production else "/docs",
        redoc_url=None,
        openapi_url=None if config.is_production else "/openapi.json",
    )
    app.state.settings = config
    app.state.bootstrap_ready = False
    app.state.database = None
    app.state.database_ready = False
    app.state.object_store = None
    app.include_router(router)
    app.include_router(documents_router)
    app.include_router(retrieval_router)
    app.include_router(console_router)
    app.state.rag_gateway = rag_gateway
    app.state.rag_vectors = rag_vectors
    app.add_middleware(UploadLimit, max_bytes=config.upload_max_bytes)

    @app.exception_handler(SecurityError)
    async def security_error(request: Request, exc: SecurityError):
        if exc.tenant_id is not None and app.state.database is not None:
            try:
                async with app.state.database.transaction(exc.tenant_id) as session:
                    await record(
                        session,
                        exc.tenant_id,
                        exc.actor_id,
                        "access.denied",
                        "request",
                        outcome="DENIED",
                        reason_code=exc.code,
                    )
            except Exception:
                logger.error("audit.write_failed")
                return JSONResponse(
                    status_code=503,
                    content={
                        "code": "AUDIT_UNAVAILABLE",
                        "message": "服务暂时不可用",
                        "trace_id": trace_id_var.get(),
                    },
                )
        return JSONResponse(
            status_code=exc.status,
            content={"code": exc.code, "message": "请求无法处理", "trace_id": trace_id_var.get()},
        )

    @app.exception_handler(IntegrityError)
    async def conflict_error(request: Request, exc: IntegrityError):
        principal = getattr(request.state, "principal", None)
        if principal:
            return await security_error(
                request,
                SecurityError(
                    "RESOURCE_CONFLICT",
                    409,
                    tenant_id=principal.tenant_id,
                    actor_id=principal.member_id,
                ),
            )
        return JSONResponse(
            status_code=409,
            content={
                "code": "RESOURCE_CONFLICT",
                "message": "资源冲突或关联无效",
                "trace_id": trace_id_var.get(),
            },
        )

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
                        "tenant_id": str(request.state.principal.tenant_id)
                        if hasattr(request.state, "principal")
                        else None,
                        "actor_id": str(request.state.principal.member_id)
                        if hasattr(request.state, "principal")
                        else None,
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
                "fields": [".".join(str(part) for part in error["loc"]) for error in exc.errors()],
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
        if config.database_enabled or database is not None:
            try:
                await app.state.database.check_runtime()
                is_ready = app.state.bootstrap_ready
            except Exception:
                is_ready = False
            app.state.database_ready = is_ready
            return JSONResponse(
                status_code=200 if is_ready else 503,
                content={
                    "status": "ready" if is_ready else "not_ready",
                    "scope": "identity_database",
                    "dependencies": {"postgresql": "ready" if is_ready else "not_ready"},
                },
            )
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
