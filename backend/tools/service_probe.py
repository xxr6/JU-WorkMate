import sys

from redis import Redis

from app.core.config import PROJECT_ROOT, ConfigurationError, load_settings
from app.infrastructure.storage import ObjectStore
from app.infrastructure.vector_index import VectorIndex, embed


def probe():
    settings = load_settings(PROJECT_ROOT / ".env.local")
    store = ObjectStore(settings)
    if "--initialize" in sys.argv and not store.client.bucket_exists(store.bucket):
        store.client.make_bucket(store.bucket)
    store.check()
    print("MinIO private development bucket: ready")
    redis = Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        password=settings.redis_password.get_secret_value() if settings.redis_password else None,
        db=settings.redis_queue_db,
        socket_connect_timeout=5,
        socket_timeout=5,
    )
    try:
        assert redis.ping()
        print("Redis connection: ready")
    finally:
        redis.close()
    vectors = embed(settings, ["P3 development connection check"])
    print("Embedding dimension:", len(vectors[0]))
    if "--initialize" in sys.argv:
        root_index = VectorIndex(settings.model_copy(update={"milvus_db": "default"}))
        try:
            if settings.milvus_db and settings.milvus_db not in root_index.client.list_databases():
                root_index.client.create_database(settings.milvus_db)
        finally:
            root_index.close()
    index = VectorIndex(settings)
    try:
        print("Milvus version:", index.client.get_server_version())
        if "--initialize" in sys.argv:
            index.ensure(len(vectors[0]))
            print("Development vector collection: ready")
    finally:
        index.close()


if __name__ == "__main__":
    try:
        probe()
    except Exception as exc:
        print("Service probe failed:", type(exc).__name__)
        if isinstance(exc, ConfigurationError):
            print(str(exc))
        print(
            "Diagnostic categories:",
            {
                key: key in str(exc).lower()
                for key in ("database", "not found", "connect", "auth", "timeout", "incompatible")
            },
        )
        raise SystemExit(1) from None
