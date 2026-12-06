import os
import time
from typing import Any, Dict, List
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, Depends, Query
from sqlalchemy import text

from app.api.dependencies import get_settings, get_user_config_store
from app.config import Settings
from app.core.auth_policy import auth_strict_enabled, dev_auth_fallbacks_allowed
from app.core.database import create_db_engine
from app.core.user_config import UserConfigStore
from app.models.grading_model import get_model_version
from app.services import job_store, s3_client

router = APIRouter(prefix="/health", tags=["health"])


@router.get("", summary="Health check")
def get_health(
    settings: Settings = Depends(get_settings),
    config_store: UserConfigStore = Depends(get_user_config_store),
):
    user_config = config_store.get_config()
    return {
        "status": "ok",
        "mode": user_config.mode,
        "model_version": get_model_version(),
        "hardware_summary": {
            "cpu": "Available",  # Stub
            "gpu": None,
            "supports_gpu_inference": False,
        },
    }


def _service(
    name: str,
    status: str,
    detail: str = "",
    metadata: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    return {
        "name": name,
        "status": status,
        "detail": detail,
        "metadata": metadata or {},
    }


def _check_database(name: str, env_name: str, default_url: str | None = None) -> Dict[str, Any]:
    url = os.getenv(env_name) or default_url
    if not url:
        return _service(name, "not_configured", f"{env_name} is not set")

    started = time.perf_counter()
    try:
        engine = create_db_engine(url)
        with engine.connect() as conn:
            conn.execute(text("select 1"))
        engine.dispose()
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        return _service(
            name,
            "ok",
            "database connection succeeded",
            {"env": env_name, "latency_ms": elapsed_ms},
        )
    except Exception as exc:  # noqa: BLE001
        return _service(name, "error", str(exc), {"env": env_name})


def _redis_client():
    import redis

    url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    return redis.from_url(url, decode_responses=True, socket_connect_timeout=2)


def _redact_connection_url(url: str) -> str:
    """Return an operator-useful endpoint without embedded credentials."""
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        if not parsed.scheme or not hostname:
            return "configured"
        if ":" in hostname and not hostname.startswith("["):
            hostname = f"[{hostname}]"
        netloc = hostname
        if parsed.port is not None:
            netloc = f"{netloc}:{parsed.port}"
        return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))
    except (TypeError, ValueError):
        return "configured"


def _check_redis() -> Dict[str, Any]:
    url = os.getenv("REDIS_URL")
    if not url:
        return _service("redis", "not_configured", "REDIS_URL is not set")

    try:
        client = _redis_client()
        client.ping()
        return _service(
            "redis",
            "ok",
            "Redis ping succeeded",
            {"url": _redact_connection_url(url)},
        )
    except Exception as exc:  # noqa: BLE001
        return _service(
            "redis",
            "error",
            str(exc),
            {"url": _redact_connection_url(url)},
        )


def _check_worker_queue() -> Dict[str, Any]:
    mode = job_store.queue_mode()
    if mode != "redis":
        return _service(
            "worker_queue",
            "not_configured",
            f"JOB_QUEUE_MODE={mode}; API background tasks are used",
        )

    try:
        client = _redis_client()
        job_store.ensure_finalization_group()
        stream = job_store.FINALIZATION_STREAM_KEY
        group = job_store.FINALIZATION_GROUP
        groups = client.xinfo_groups(stream)
        group_info = next((g for g in groups if g.get("name") == group), {})
        consumers = client.xinfo_consumers(stream, group)
        idle_threshold_ms = int(os.getenv("JOB_WORKER_ACTIVE_IDLE_MS", "30000"))
        recent_consumers = [
            consumer
            for consumer in consumers
            if int(consumer.get("idle", 0) or 0) <= idle_threshold_ms
        ]
        status = "ok" if recent_consumers else "degraded"
        if recent_consumers:
            detail = (
                f"{len(recent_consumers)} recent worker consumer(s), "
                f"{len(consumers)} registered"
            )
        else:
            detail = "Redis queue exists, but no recent worker consumer was seen"
        return _service(
            "worker_queue",
            status,
            detail,
            {
                "stream": stream,
                "group": group,
                "pending": int(group_info.get("pending", 0) or 0),
                "last_delivered_id": group_info.get("last-delivered-id", ""),
                "registered_consumer_count": len(consumers),
                "recent_consumer_count": len(recent_consumers),
                "stale_consumer_count": len(consumers) - len(recent_consumers),
                "active_idle_threshold_ms": idle_threshold_ms,
            },
        )
    except Exception as exc:  # noqa: BLE001
        return _service("worker_queue", "error", str(exc), {"mode": mode})


def _configured_buckets() -> List[str]:
    raw_values = [
        os.getenv("S3_BUCKET") or os.getenv("S3_BUCKET_NAME"),
        os.getenv("S3_CLEAN_REFS_BUCKET"),
        os.getenv("ARTIFACT_S3_BUCKET"),
        os.getenv("S3_EXPORTS_BUCKET"),
        os.getenv("S3_MODELS_BUCKET") or os.getenv("AWS_S3_BUCKET_MODELS"),
    ]
    buckets: List[str] = []
    for raw in raw_values:
        bucket = s3_client.normalize_bucket_name(raw)
        if bucket and bucket not in buckets:
            buckets.append(bucket)
    return buckets


def _check_object_storage() -> Dict[str, Any]:
    buckets = _configured_buckets()
    if not buckets:
        return _service(
            "object_storage",
            "not_configured",
            "No S3/RustFS buckets are configured",
        )

    client = s3_client._get_s3_client()
    if not client:
        return _service(
            "object_storage",
            "error",
            "S3 client is unavailable",
            {"buckets": buckets},
        )

    bucket_status: Dict[str, str] = {}
    for bucket in buckets:
        try:
            client.head_bucket(Bucket=bucket)
            bucket_status[bucket] = "ok"
        except Exception as exc:  # noqa: BLE001
            bucket_status[bucket] = f"error: {exc}"

    failed = {name: status for name, status in bucket_status.items() if status != "ok"}
    if failed:
        return _service(
            "object_storage",
            "error",
            "One or more buckets failed head_bucket",
            {
                "endpoint": os.getenv("S3_ENDPOINT_URL") or os.getenv("AWS_ENDPOINT_URL"),
                "buckets": bucket_status,
            },
        )

    return _service(
        "object_storage",
        "ok",
        "All configured buckets are reachable",
        {
            "endpoint": os.getenv("S3_ENDPOINT_URL") or os.getenv("AWS_ENDPOINT_URL"),
            "buckets": bucket_status,
        },
    )


def _overall_status(checks: List[Dict[str, Any]]) -> str:
    statuses = {check["status"] for check in checks}
    if "error" in statuses:
        return "unhealthy"
    if "degraded" in statuses or "not_configured" in statuses:
        return "degraded"
    return "ok"


def _job_summary(record: Dict[str, str]) -> Dict[str, Any]:
    return {
        "job_id": record.get("job_id", ""),
        "status_final": record.get("status_final", ""),
        "stage_final": record.get("stage_final", ""),
        "progress_final": int(record.get("progress_final", "0") or "0"),
        "error": record.get("error", ""),
        "comic_title": record.get("comic_title", ""),
        "issue_number": record.get("issue_number", ""),
        "pipeline_version": record.get("pipeline_version", ""),
        "created_at": int(record.get("created_at", "0") or "0"),
        "updated_at": int(record.get("updated_at", "0") or "0"),
    }


def _job_status_counts(records: List[Dict[str, str]]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for record in records:
        status = record.get("status_final") or "unknown"
        counts[status] = counts.get(status, 0) + 1
    return counts


@router.get("/readiness", summary="Beta stack readiness check")
def get_readiness():
    """Check the MacBook-hosted beta service dependencies."""
    checks = [
        _service(
            "api",
            "ok",
            "FastAPI process is responding",
            {
                "app_env": os.getenv("APP_ENV", "development"),
                "public_app_url": os.getenv("PUBLIC_APP_URL", ""),
                "public_api_url": os.getenv("PUBLIC_API_URL", ""),
                "cors_allowed_origins": os.getenv("CORS_ALLOWED_ORIGINS", ""),
                "auth_strict": auth_strict_enabled(),
                "dev_auth_fallbacks": dev_auth_fallbacks_allowed(),
            },
        ),
        _check_database("postgres", "DATABASE_URL"),
        _check_database("gcd_postgres", "GCD_DATABASE_URL"),
        _check_redis(),
        _check_worker_queue(),
        _check_object_storage(),
    ]

    return {
        "status": _overall_status(checks),
        "checked_at": int(time.time()),
        "queue_mode": job_store.queue_mode(),
        "checks": checks,
    }


@router.get("/support", summary="Local beta support snapshot")
def get_support_snapshot(
    limit: int = Query(25, ge=1, le=100),
) -> Dict[str, Any]:
    """Return operator support data for failed grading/upload workflows."""
    recent_jobs = job_store.list_recent_jobs(limit=500)
    failed_jobs = job_store.list_recent_jobs(
        limit=limit,
        status_final=job_store.FinalStatus.FINAL_FAILED,
    )
    return {
        "status": "ok",
        "checked_at": int(time.time()),
        "job_queue_mode": job_store.queue_mode(),
        "job_status_counts": _job_status_counts(recent_jobs),
        "failed_jobs": [_job_summary(record) for record in failed_jobs],
    }
