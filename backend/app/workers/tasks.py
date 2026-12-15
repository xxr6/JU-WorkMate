import asyncio
from urllib.parse import quote
from uuid import UUID

from celery import Celery

from app.infrastructure.database import Database
from app.infrastructure.storage import ObjectStore
from app.workers.ingestion import IngestionWorker


def build_celery(settings):
    password = (
        quote(settings.redis_password.get_secret_value(), safe="")
        if settings.redis_password
        else ""
    )
    broker = (
        f"redis://:{password}@{settings.redis_host}:{settings.redis_port}/{settings.redis_queue_db}"
    )
    app = Celery("jwm", broker=broker)
    app.conf.update(
        task_serializer="json",
        accept_content=["json"],
        result_serializer="json",
        task_ignore_result=True,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        task_default_queue=settings.redis_queue_name,
        broker_connection_retry_on_startup=True,
        broker_transport_options={"visibility_timeout": 3600},
    )

    @app.task(name="jwm.ingest")
    def ingest(tenant_id, job_id):
        async def execute():
            database = Database(settings)
            try:
                await database.check_runtime()
                await IngestionWorker(database, ObjectStore(settings), settings).process(
                    UUID(tenant_id), UUID(job_id)
                )
            finally:
                await database.close()

        asyncio.run(execute())

    return app
