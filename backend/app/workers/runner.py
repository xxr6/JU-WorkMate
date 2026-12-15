"""Windows development worker and production Celery outbox dispatcher."""

import argparse
import asyncio
import logging
from pathlib import Path

from app.core.config import PROJECT_ROOT, load_settings
from app.core.logging import close_logging, configure_logging
from app.infrastructure.database import Database
from app.infrastructure.storage import ObjectStore
from app.workers.ingestion import IngestionWorker, dispatch
from app.workers.schedules import process_schedules


async def serve(args):
    settings = load_settings(args.env_file)
    settings.service_name = "jwm-worker"
    handlers = configure_logging(settings)
    database = Database(settings)
    worker = IngestionWorker(database, ObjectStore(settings), settings)
    celery_app = None
    if args.broker == "celery":
        from app.workers.tasks import build_celery

        celery_app = build_celery(settings)
    try:
        await database.check_runtime()
        logging.getLogger("jwm.worker").info("worker.started")
        while True:
            try:
                tenants = await dispatch(database, settings, celery_app=celery_app)
                for tenant_id in tenants:
                    await process_schedules(database, tenant_id)
                    if celery_app is None:
                        await worker.process(tenant_id)
            except Exception:
                logging.getLogger("jwm.worker").exception("worker.tick_failed")
            if args.once:
                break
            await asyncio.sleep(1)
    finally:
        await database.close()
        close_logging(handlers)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path, default=PROJECT_ROOT / ".env.local")
    parser.add_argument("--broker", choices=["local", "celery"], default="local")
    parser.add_argument("--once", action="store_true")
    asyncio.run(serve(parser.parse_args()))
