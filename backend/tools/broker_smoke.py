"""Verify real Redis/Celery transport using an isolated queue, then remove it."""

from uuid import uuid4

from app.core.config import PROJECT_ROOT, load_settings
from app.workers.tasks import build_celery


def main():
    queue_name = "jwm_test_" + uuid4().hex
    settings = load_settings(PROJECT_ROOT / ".env.local").model_copy(
        update={"redis_queue_name": queue_name}
    )
    app = build_celery(settings)
    tenant, job = str(uuid4()), str(uuid4())
    app.send_task("jwm.ingest", args=[tenant, job], queue=queue_name)
    with app.connection_for_read() as connection:
        queue = connection.SimpleQueue(queue_name)
        try:
            message = queue.get(block=False)
            assert message.headers["task"] == "jwm.ingest"
            assert message.payload[0] == [tenant, job]
            message.ack()
        finally:
            queue.queue.delete()
            queue.close()
    app.close()
    print("Real Redis/Celery isolated queue round-trip passed; test queue removed.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit("Broker check failed: " + type(exc).__name__) from None
