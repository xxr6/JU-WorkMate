"""Read-only, bounded infrastructure checks. Never return provider exception text."""

import asyncio
import logging
import os
import platform
import sys
import time
from datetime import UTC, datetime
from urllib.parse import urlsplit, urlunsplit

import httpx
import psutil
import urllib3
from minio import Minio
from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from app.infrastructure.vector_index import VectorIndex, embedding_endpoint


def safe_url(value, scheme="http"):
    if not value:
        return None
    try:
        parsed = urlsplit(value if "://" in value else scheme + "://" + value)
        if parsed.scheme not in {"http", "https", "tcp"} or not parsed.hostname:
            return None
        host = parsed.hostname
        if ":" in host:
            host = f"[{host}]"
        authority = host + (f":{parsed.port}" if parsed.port else "")
        return urlunsplit((parsed.scheme, authority, parsed.path, "", ""))
    except ValueError:
        return None


def http_link(value):
    url = safe_url(value)
    return url if url and urlsplit(url).scheme in {"http", "https"} else None


def embedding_address(settings):
    try:
        return safe_url(embedding_endpoint(settings))
    except Exception:
        return None


def host_snapshot():
    cores = psutil.cpu_percent(interval=0.2, percpu=True)
    memory, swap = psutil.virtual_memory(), psutil.swap_memory()
    process = psutil.Process(os.getpid())
    disks, seen = [], set()
    for partition in psutil.disk_partitions():
        if partition.mountpoint in seen:
            continue
        seen.add(partition.mountpoint)
        try:
            disk = psutil.disk_usage(partition.mountpoint)
            disks.append({"mount": partition.mountpoint, **disk._asdict()})
        except (OSError, PermissionError):
            continue
    now = time.time()
    return {
        "hostname": platform.node(),
        "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "python": sys.version.split()[0],
        "cpu_percent": round(sum(cores) / len(cores), 1) if cores else None,
        "cpu_cores": cores,
        "logical_cores": psutil.cpu_count(),
        "physical_cores": psutil.cpu_count(logical=False),
        "memory": {k: getattr(memory, k) for k in ("total", "used", "available", "percent")},
        "swap": {k: getattr(swap, k) for k in ("total", "used", "free", "percent")},
        "disks": disks,
        "boot_time": datetime.fromtimestamp(psutil.boot_time(), UTC).isoformat(),
        "uptime_seconds": max(0, now - psutil.boot_time()),
        "process": {
            "pid": process.pid,
            "rss": process.memory_info().rss,
            "memory_percent": round(process.memory_percent(), 2),
            "threads": process.num_threads(),
            "started_at": datetime.fromtimestamp(process.create_time(), UTC).isoformat(),
            "uptime_seconds": max(0, now - process.create_time()),
        },
    }


class Monitor:
    def __init__(self, settings):
        self.settings = settings
        self.lock = asyncio.Lock()
        self.cached = None
        self.expires = 0

    def check(self, key):
        s = self.settings
        if key == "redis":
            with Redis(
                host=s.redis_host,
                port=s.redis_port,
                password=s.redis_password.get_secret_value() if s.redis_password else None,
                db=s.redis_queue_db,
                socket_connect_timeout=2,
                socket_timeout=2,
                retry=Retry(NoBackoff(), 0),
            ) as client:
                if not client.ping():
                    raise ValueError("PING_FAILED")
            return "PING 成功（已验证连接配置）"
        if key == "minio":
            endpoint = urlsplit(safe_url(s.minio_endpoint))
            pool = urllib3.PoolManager(timeout=urllib3.Timeout(connect=2, read=2), retries=False)
            try:
                client = Minio(
                    endpoint.netloc,
                    access_key=s.minio_access_key.get_secret_value(),
                    secret_key=s.minio_secret_key.get_secret_value(),
                    secure=s.minio_secure,
                    http_client=pool,
                )
                if not client.bucket_exists(s.minio_bucket):
                    raise ValueError("BUCKET_UNAVAILABLE")
            finally:
                pool.clear()
            return "私有存储桶可访问（已验证访问凭据）"
        if key == "milvus":
            index = VectorIndex(s, timeout=2)
            try:
                collections = index.client.list_collections(timeout=2)
                if s.milvus_collection not in collections:
                    raise ValueError("COLLECTION_UNAVAILABLE")
                description = index.client.describe_collection(s.milvus_collection, timeout=2)
                if not {"vector", "sparse", "text"}.issubset(
                    {field["name"] for field in description["fields"]}
                ):
                    raise ValueError("HYBRID_COLLECTION_UNAVAILABLE")
            finally:
                index.close()
            return "稠密向量 + BM25 稀疏向量集合可访问（已验证数据库和凭据）"
        if key == "embedding":
            endpoint = urlsplit(embedding_endpoint(s))
            path = endpoint.path.rsplit("/", 1)[0] + "/models"
            url = urlunsplit((endpoint.scheme, endpoint.netloc, path, "", ""))
            with httpx.Client(timeout=2, trust_env=False, follow_redirects=False) as client:
                response = client.get(url)
                if response.status_code == 404:
                    # Hugging Face TEI exposes /health + /info, not OpenAI /v1/models.
                    prefix = endpoint.path.split("/v1/")[0]
                    base = urlunsplit((endpoint.scheme, endpoint.netloc, prefix, "", ""))
                    client.get(base + "/health").raise_for_status()
                    info = client.get(base + "/info")
                    info.raise_for_status()
                    actual = info.json().get("model_id", "").rstrip("/").rsplit("/", 1)[-1]
                    expected = s.embedding_model.rstrip("/").rsplit("/", 1)[-1]
                    if not actual or actual != expected:
                        raise ValueError("MODEL_NOT_AVAILABLE")
                    return "TEI 健康检查通过，模型匹配（未发送文档、未生成向量）"
                response.raise_for_status()
                if not any(
                    row.get("id") == s.embedding_model for row in response.json().get("data", [])
                ):
                    raise ValueError("MODEL_NOT_AVAILABLE")
            return "模型列表包含已配置向量模型（未发送文档、未生成向量）"
        raise ValueError("UNKNOWN_SERVICE")

    def definitions(self):
        s = self.settings
        return [
            (
                "redis",
                "Redis",
                bool(s.redis_host),
                True,
                safe_url(f"{s.redis_host}:{s.redis_port}", "tcp"),
                s.redis_admin_url,
            ),
            (
                "milvus",
                "Milvus",
                bool(s.milvus_uri),
                True,
                safe_url(s.milvus_uri),
                s.milvus_admin_url,
            ),
            (
                "minio",
                "MinIO",
                bool(s.storage_enabled and s.minio_endpoint),
                True,
                safe_url(s.minio_endpoint, "https" if s.minio_secure else "http"),
                s.minio_console_url,
            ),
            (
                "embedding",
                "向量模型",
                bool(s.embedding_url and s.embedding_model),
                True,
                embedding_address(s),
                None,
            ),
            (
                "deepseek",
                "DeepSeek",
                bool(s.deepseek_model and s.deepseek_api_key),
                False,
                safe_url(s.deepseek_base_url),
                None,
            ),
            (
                "rerank",
                "阿里 Rerank",
                bool(s.rerank_model and s.dashscope_api_key),
                False,
                safe_url(s.rerank_api_url or s.dashscope_base_url),
                None,
            ),
        ]

    async def probe(self, definition):
        key, name, configured, required, endpoint, admin = definition
        row = dict(
            key=key,
            name=name,
            required=required,
            endpoint=endpoint,
            admin_url=http_link(admin),
            latency_ms=None,
        )
        if not required:
            status = (
                "unchecked"
                if configured and self.settings.external_processing_enabled
                else (
                    "disabled" if not self.settings.external_processing_enabled else "unconfigured"
                )
            )
            return row | {"status": status, "detail": "外部模型不执行周期性计费调用"}
        if not configured:
            return row | {"status": "unconfigured", "detail": "服务配置不完整或未启用"}
        start = time.monotonic()
        try:
            detail = await asyncio.wait_for(asyncio.to_thread(self.check, key), timeout=6)
            status = "up"
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "operations_probe_failed service=%s reason=%s", key, type(exc).__name__
            )
            status, detail = "down", "检测失败或超时，请检查服务、凭据及网络；未展示底层异常"
        return row | {
            "status": status,
            "detail": detail,
            "latency_ms": round((time.monotonic() - start) * 1000),
        }

    async def snapshot(self):
        async with self.lock:
            if self.cached and time.monotonic() < self.expires:
                return self.cached
            start = time.monotonic()
            results = await asyncio.gather(
                asyncio.wait_for(asyncio.to_thread(host_snapshot), timeout=3),
                *(self.probe(item) for item in self.definitions()),
                return_exceptions=True,
            )
            self.cached = {
                "host": results[0] if isinstance(results[0], dict) else None,
                "services": [r for r in results[1:] if isinstance(r, dict)],
                "checked_at": datetime.now(UTC).isoformat(),
                "duration_ms": round((time.monotonic() - start) * 1000),
            }
            self.expires = time.monotonic() + 5
            return self.cached
