"""
Premium Job State Store.

Provides a thin job-record abstraction backed by Redis when available,
falling back to an in-memory dict for local development.

Job lifecycle:
  SYNC_PENDING   → created locally; images not yet uploaded to S3
  SYNC_UPLOADING → images being PUT to S3 via presigned URLs
  SYNC_SUBMITTED → finalize endpoint called; worker queued
  FINAL_RUNNING  → VLM worker is running
  FINAL_COMPLETE → final_result written to S3 and status updated
  FINAL_FAILED   → worker failed after max retries

Redis key: job:{job_id}          (hash of all job fields)
Redis key: user_jobs:{user_id}   (sorted set, score = created_at epoch)
"""

from __future__ import annotations

import json
import logging
import os
import socket
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Status constants
# ---------------------------------------------------------------------------

class FinalStatus:
    SYNC_PENDING   = "SYNC_PENDING"
    SYNC_UPLOADING = "SYNC_UPLOADING"
    SYNC_SUBMITTED = "SYNC_SUBMITTED"
    FINAL_RUNNING  = "FINAL_RUNNING"
    FINAL_COMPLETE = "FINAL_COMPLETE"
    FINAL_FAILED   = "FINAL_FAILED"

TERMINAL_STATUSES = {FinalStatus.FINAL_COMPLETE, FinalStatus.FINAL_FAILED}


class JobAlreadyComplete(RuntimeError):
    """create_job refused to reset a job:{id} hash that is FINAL_COMPLETE."""

# ---------------------------------------------------------------------------
# Redis client — lazy init, optional
# ---------------------------------------------------------------------------

_redis_client: Any = None


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def redis_required() -> bool:
    """Return True when Redis failures should fail closed."""
    return _env_bool("JOB_STORE_REQUIRE_REDIS", False)


def capture_max_attempts() -> int:
    """Maximum total full-pipeline attempts for one capture job.

    The product default is two total attempts: the initial run plus one full
    retry. Provider transports retain their own narrower in-call retries.
    """

    raw = os.getenv("CAPTURE_JOB_MAX_ATTEMPTS", "2").strip()
    try:
        return max(1, min(10, int(raw)))
    except ValueError:
        return 2


def queue_mode() -> str:
    """Return the active finalization dispatch mode."""
    return os.getenv("JOB_QUEUE_MODE", "background").strip().lower()

def _get_redis() -> Optional[Any]:
    """Return a synchronous Redis client or None if unavailable."""
    global _redis_client
    if _redis_client is not None:
        return _redis_client
    try:
        import redis as _redis_lib
        url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
        _redis_client = _redis_lib.from_url(url, decode_responses=True, socket_connect_timeout=2)
        _redis_client.ping()  # fail-fast if Redis is not reachable
        logger.info("Job store: connected to Redis")
    except Exception as exc:  # noqa: BLE001
        if redis_required():
            raise RuntimeError(f"Redis is required but unavailable: {exc}") from exc
        logger.info("Job store: Redis unavailable (%s) — using in-memory fallback", exc)
        _redis_client = None
    return _redis_client


# ---------------------------------------------------------------------------
# In-memory fallback (dev / testing)
# ---------------------------------------------------------------------------

_mem_store: Dict[str, Dict[str, str]] = {}


# ---------------------------------------------------------------------------
# Redis stream queue for finalization workers
# ---------------------------------------------------------------------------

FINALIZATION_STREAM_KEY = os.getenv(
    "JOB_FINALIZATION_STREAM",
    "premium_jobs:finalization",
)
FINALIZATION_GROUP = os.getenv(
    "JOB_FINALIZATION_GROUP",
    "premium-finalizers",
)
FINALIZATION_DEAD_LETTER_STREAM = os.getenv(
    "JOB_FINALIZATION_DEAD_LETTER_STREAM",
    "premium_jobs:finalization:dead_letter",
)

CAPTURE_STREAM_KEY = os.getenv("CAPTURE_JOB_STREAM", "capture_jobs:dispatch")
CAPTURE_GROUP = os.getenv("CAPTURE_JOB_GROUP", "capture-workers")
CAPTURE_COMPLETION_STREAM = os.getenv(
    "CAPTURE_COMPLETION_STREAM",
    "capture_jobs:completion",
)
CAPTURE_COMPLETION_GROUP = os.getenv(
    "CAPTURE_COMPLETION_GROUP",
    "capture-result-ingesters",
)
CAPTURE_DEAD_LETTER_STREAM = os.getenv(
    "CAPTURE_DEAD_LETTER_STREAM",
    "capture_jobs:dead_letter",
)
CAPTURE_ATTEMPT_STREAM_PREFIX = os.getenv(
    "CAPTURE_ATTEMPT_STREAM_PREFIX",
    "capture_jobs:attempts",
).rstrip(":")


# Value the result ingester writes over capture_job_enqueued:{job_id} once the
# job is terminal in PostgreSQL. The dispatch Lua refuses to publish it.
CAPTURE_DISPATCH_GUARD_TERMINAL = "terminal"
CAPTURE_DISPATCH_TERMINAL_GUARD_TTL_DEFAULT_SECONDS = 7 * 24 * 3600


@dataclass(frozen=True)
class CaptureDispatchReceipt:
    """Outcome of publishing a PostgreSQL-backed capture job to Redis."""

    outcome: str  # enqueued, already_enqueued, terminal, unavailable
    message_id: Optional[str] = None
    error: Optional[str] = None


def ensure_finalization_group() -> None:
    """Ensure the Redis Stream consumer group exists."""
    r = _get_redis()
    if not r:
        return
    try:
        r.xgroup_create(
            name=FINALIZATION_STREAM_KEY,
            groupname=FINALIZATION_GROUP,
            id="0",
            mkstream=True,
        )
    except Exception as exc:  # noqa: BLE001
        if "BUSYGROUP" not in str(exc):
            raise


def enqueue_finalization_job(job_id: str, user_id: str) -> Optional[str]:
    """Add a finalization job to the durable Redis stream.

    Idempotent on ``job_id``: a second enqueue within the 30-day key TTL
    returns ``None`` and does not ``XADD``.
    """
    r = _get_redis()
    if not r:
        return None
    ensure_finalization_group()
    idempotency_key = f"finalization_job_enqueued:{job_id}"
    ttl_seconds = str(60 * 60 * 24 * 30)
    queued_at = str(int(time.time()))
    if hasattr(r, "eval"):
        result = r.eval(
            """
            local accepted = redis.call('SET', KEYS[1], '1', 'NX', 'EX', ARGV[1])
            if not accepted then return '' end
            return redis.call('XADD', KEYS[2], '*',
                'job_id', ARGV[2],
                'user_id', ARGV[3],
                'queued_at', ARGV[4])
            """,
            2,
            idempotency_key,
            FINALIZATION_STREAM_KEY,
            ttl_seconds,
            job_id,
            user_id,
            queued_at,
        )
        return str(result) if result else None
    if hasattr(r, "set"):
        accepted = r.set(idempotency_key, "1", nx=True, ex=int(ttl_seconds))
        if not accepted:
            return None
    return r.xadd(
        FINALIZATION_STREAM_KEY,
        {
            "job_id": job_id,
            "user_id": user_id,
            "queued_at": queued_at,
        },
    )


def read_finalization_job(
    timeout_ms: int = 5000,
    consumer_name: Optional[str] = None,
) -> Optional[Tuple[str, Dict[str, str]]]:
    """Read one finalization job from the Redis stream."""
    r = _get_redis()
    if not r:
        return None
    ensure_finalization_group()
    consumer = consumer_name or f"{socket.gethostname()}-{os.getpid()}"
    entries = r.xreadgroup(
        groupname=FINALIZATION_GROUP,
        consumername=consumer,
        streams={FINALIZATION_STREAM_KEY: ">"},
        count=1,
        block=timeout_ms,
    )
    if not entries:
        min_idle_ms = int(os.getenv("JOB_RECLAIM_IDLE_MS", "300000"))
        reclaimed = r.xautoclaim(
            FINALIZATION_STREAM_KEY,
            FINALIZATION_GROUP,
            consumer,
            min_idle_ms,
            "0-0",
            count=1,
        )
        messages = reclaimed[1] if reclaimed and len(reclaimed) > 1 else []
        if not messages:
            return None
        message_id, payload = messages[0]
        return message_id, dict(payload)
    _stream, messages = entries[0]
    if not messages:
        return None
    message_id, payload = messages[0]
    return message_id, dict(payload)


def ack_finalization_job(message_id: str) -> None:
    """Acknowledge a Redis Stream finalization message."""
    r = _get_redis()
    if not r:
        return
    r.xack(FINALIZATION_STREAM_KEY, FINALIZATION_GROUP, message_id)


def fail_finalization_job(
    message_id: str,
    job_id: str,
    error_class: str,
    max_attempts: int = 3,
) -> bool:
    """Leave transient work pending or atomically dead-letter the final attempt."""
    r = _get_redis()
    if not r:
        return False
    attempt = int(r.hincrby(_job_key(job_id), "worker_attempt_count", 1))
    update_job(job_id, error=error_class)
    if attempt < max_attempts:
        return False
    update_job(
        job_id,
        status_final=FinalStatus.FINAL_FAILED,
        stage_final="error",
    )
    with r.pipeline(transaction=True) as pipe:
        pipe.xadd(
            FINALIZATION_DEAD_LETTER_STREAM,
            {
                "job_id": job_id,
                "source_message_id": message_id,
                "attempt_count": str(attempt),
                "error_class": error_class[:100],
                "failed_at": str(int(time.time())),
            },
        )
        pipe.xack(FINALIZATION_STREAM_KEY, FINALIZATION_GROUP, message_id)
        pipe.execute()
    return True


def ensure_capture_group() -> None:
    r = _get_redis()
    if not r:
        return
    try:
        r.xgroup_create(CAPTURE_STREAM_KEY, CAPTURE_GROUP, id="0", mkstream=True)
    except Exception as exc:  # noqa: BLE001
        if "BUSYGROUP" not in str(exc):
            raise


def dispatch_capture_job(
    job_id: str,
    user_id: str,
    manifest_key: str,
    *,
    execution_protocol: str | None = None,
    execution_generation: int | None = None,
    submission_id: str | None = None,
) -> CaptureDispatchReceipt:
    """Idempotently publish durable capture work without hiding Redis loss."""
    r = _get_redis()
    if not r:
        if redis_required():
            raise RuntimeError("Redis is required for capture dispatch")
        return CaptureDispatchReceipt("unavailable", error="redis_unavailable")
    ensure_capture_group()
    if hasattr(r, "eval"):
        protocol = execution_protocol or ""
        generation = str(execution_generation) if execution_generation is not None else ""
        submission = submission_id or ""
        result = r.eval(
            """
            -- The database outbox can retry after a process crash. Do not
            -- expire this guard while a job might still be queued: expiry
            -- would turn a routine reconciler pass into duplicate inference.
            local accepted = redis.call('SET', KEYS[1], '1', 'NX')
            if not accepted then
                -- The ingester overwrites the guard with 'terminal' after it
                -- commits a terminal state. A publisher that claimed while
                -- the job was still queued must not publish it again (#150).
                if redis.call('GET', KEYS[1]) == 'terminal' then
                    return 'terminal'
                end
                return ''
            end
            local message
            if ARGV[5] == 'capture_execution_v1' and ARGV[6] ~= '' and ARGV[7] ~= '' then
                message = redis.pcall('XADD', KEYS[2], '*',
                    'job_id', ARGV[1],
                    'user_id', ARGV[2],
                    'manifest_key', ARGV[3],
                    'queued_at', ARGV[4],
                    'execution_protocol', ARGV[5],
                    'execution_generation', ARGV[6],
                    'submission_id', ARGV[7])
            else
                message = redis.pcall('XADD', KEYS[2], '*',
                    'job_id', ARGV[1],
                    'user_id', ARGV[2],
                    'manifest_key', ARGV[3],
                    'queued_at', ARGV[4])
            end
            if type(message) == 'table' and message.err then
                redis.call('DEL', KEYS[1])
                return redis.error_reply(message.err)
            end
            return message
            """,
            2,
            f"capture_job_enqueued:{job_id}",
            CAPTURE_STREAM_KEY,
            job_id,
            user_id,
            manifest_key,
            str(int(time.time())),
            protocol,
            generation,
            submission,
        )
        if isinstance(result, bytes):
            result = result.decode()
        if result == CAPTURE_DISPATCH_GUARD_TERMINAL:
            return CaptureDispatchReceipt("terminal")
        return (
            CaptureDispatchReceipt("enqueued", str(result))
            if result
            else CaptureDispatchReceipt("already_enqueued")
        )
    # SET then XADD outside Lua has a crash window in either order: it either
    # loses a job or permits a duplicate. Treat a nonstandard client lacking
    # Lua as unavailable so PostgreSQL retains the recoverable outbox row.
    return CaptureDispatchReceipt("unavailable", error="redis_lua_unavailable")


def enqueue_capture_job(job_id: str, user_id: str, manifest_key: str) -> Optional[str]:
    """Backward-compatible message-id-only capture dispatch helper."""
    receipt = dispatch_capture_job(job_id, user_id, manifest_key)
    return receipt.message_id


def retire_capture_dispatch_guard(job_id: str) -> None:
    """Mark the dispatch guard terminal only after the DB commits a terminal state.

    The guard is overwritten, never deleted: a publisher that claimed the row
    while it was still queued can reach the dispatch Lua after this commit,
    and the 'terminal' value makes that call publish nothing (#150). The live
    guard ('1') never expires; only the terminal value carries a TTL, which
    bounds transport-key growth. The TTL must outlast any publisher's
    claim-to-Redis gap (milliseconds; the dispatch lease is 300 s).
    """
    ttl = max(1, int(os.getenv(
        "CAPTURE_DISPATCH_TERMINAL_GUARD_TTL_SECONDS",
        str(CAPTURE_DISPATCH_TERMINAL_GUARD_TTL_DEFAULT_SECONDS),
    )))
    try:
        r = _get_redis()
        if r:
            r.set(f"capture_job_enqueued:{job_id}", CAPTURE_DISPATCH_GUARD_TERMINAL, ex=ttl)
    except Exception:  # The committed state remains the authority.
        # The live guard stays set, so a late publisher still gets
        # already_enqueued and publishes nothing; only key cleanup is lost.
        logger.warning("capture dispatch guard retirement failed for terminal job")


def read_capture_job(
    timeout_ms: int = 5000,
    consumer_name: Optional[str] = None,
) -> Optional[Tuple[str, Dict[str, str]]]:
    """Read new work, then reclaim one message whose worker lease expired."""
    r = _get_redis()
    if not r:
        return None
    ensure_capture_group()
    consumer = consumer_name or f"{socket.gethostname()}-{os.getpid()}"
    entries = r.xreadgroup(
        groupname=CAPTURE_GROUP,
        consumername=consumer,
        streams={CAPTURE_STREAM_KEY: ">"},
        count=1,
        block=timeout_ms,
    )
    if entries and entries[0][1]:
        message_id, payload = entries[0][1][0]
        return message_id, dict(payload)

    min_idle_ms = capture_reclaim_idle_ms()  # live legacy runs refresh inside it
    reclaimed = r.xautoclaim(
        CAPTURE_STREAM_KEY,
        CAPTURE_GROUP,
        consumer,
        min_idle_ms,
        "0-0",
        count=1,
    )
    messages = reclaimed[1] if reclaimed and len(reclaimed) > 1 else []
    if not messages:
        return None
    message_id, payload = messages[0]
    return message_id, dict(payload)


def complete_capture_job(
    message_id: str,
    job_id: str,
    result_key: str,
    result_sha256: str,
    *,
    attempt_count: Optional[int] = None,
    worker_started_at: Optional[float] = None,
    execution_protocol: Optional[str] = None,
    execution_generation: Optional[int] = None,
) -> None:
    """Publish durable result metadata and acknowledge source work atomically."""
    r = _get_redis()
    if not r:
        if redis_required():
            raise RuntimeError("Redis is required for capture completion")
        return
    completion_payload = {
        "job_id": job_id,
        "result_key": result_key,
        "result_sha256": result_sha256,
        "completed_at": str(int(time.time())),
    }
    if attempt_count is not None:
        completion_payload["attempt_count"] = str(max(0, int(attempt_count)))
    if worker_started_at is not None:
        completion_payload["worker_started_at"] = str(float(worker_started_at))
    if execution_protocol is not None:
        completion_payload["execution_protocol"] = execution_protocol
    if execution_generation is not None:
        completion_payload["execution_generation"] = str(int(execution_generation))
    with r.pipeline(transaction=True) as pipe:
        pipe.xadd(
            CAPTURE_COMPLETION_STREAM,
            completion_payload,
        )
        pipe.xack(CAPTURE_STREAM_KEY, CAPTURE_GROUP, message_id)
        pipe.execute()


def ensure_capture_completion_group() -> None:
    r = _get_redis()
    if not r:
        return
    try:
        r.xgroup_create(
            CAPTURE_COMPLETION_STREAM,
            CAPTURE_COMPLETION_GROUP,
            id="0",
            mkstream=True,
        )
    except Exception as exc:  # noqa: BLE001
        if "BUSYGROUP" not in str(exc):
            raise


def read_capture_completion(
    timeout_ms: int = 5000,
    consumer_name: Optional[str] = None,
) -> Optional[Tuple[str, Dict[str, str]]]:
    r = _get_redis()
    if not r:
        return None
    ensure_capture_completion_group()
    consumer = consumer_name or f"{socket.gethostname()}-{os.getpid()}"
    entries = r.xreadgroup(
        groupname=CAPTURE_COMPLETION_GROUP,
        consumername=consumer,
        streams={CAPTURE_COMPLETION_STREAM: ">"},
        count=1,
        block=timeout_ms,
    )
    if entries and entries[0][1]:
        message_id, payload = entries[0][1][0]
        return message_id, dict(payload)
    reclaimed = r.xautoclaim(
        CAPTURE_COMPLETION_STREAM, CAPTURE_COMPLETION_GROUP, consumer,
        60_000, "0-0", count=1,
    )
    messages = reclaimed[1] if reclaimed and len(reclaimed) > 1 else []
    if not messages:
        return None
    message_id, payload = messages[0]
    return message_id, dict(payload)


def ack_capture_completion(message_id: str) -> None:
    r = _get_redis()
    if r:
        r.xack(CAPTURE_COMPLETION_STREAM, CAPTURE_COMPLETION_GROUP, message_id)


def ack_capture_job(message_id: str) -> None:
    """Discard a stale v1 stream delivery only after its DB fence rejected it."""
    r = _get_redis()
    if r:
        r.xack(CAPTURE_STREAM_KEY, CAPTURE_GROUP, message_id)


def fail_capture_job(
    message_id: str,
    job_id: str,
    attempt_count: int,
    error_class: str,
    max_attempts: int | None = None,
    *,
    retryable: bool = True,
    failure_json: str = "",
    worker_started_at: Optional[float] = None,
    execution_protocol: Optional[str] = None,
    execution_generation: Optional[int] = None,
) -> bool:
    """Return False for retryable pending work, True once moved to the DLQ."""
    r = _get_redis()
    if not r:
        if redis_required():
            raise RuntimeError("Redis is required for capture failure publication")
        return False
    effective_max_attempts = (
        capture_max_attempts() if max_attempts is None else max_attempts
    )
    if retryable and attempt_count < effective_max_attempts:
        return False
    if not failure_json:
        failure_json = json.dumps({
            "code": "processing_failed",
            "message": "Grading could not finish. Your originals are saved. You can retry this saved set.",
            "retryable": True,
        })
    failure_payload = {
        "job_id": job_id,
        "event_type": "failure",
        "state": "dead_letter" if retryable else "failed",
        "source_message_id": message_id,
        "attempt_count": str(attempt_count),
        "error_class": error_class[:100],
        "failure_json": failure_json,
        "failed_at": str(int(time.time())),
    }
    if worker_started_at is not None:
        failure_payload["worker_started_at"] = str(worker_started_at)
    if execution_protocol is not None:
        failure_payload["execution_protocol"] = execution_protocol
    if execution_generation is not None:
        failure_payload["execution_generation"] = str(int(execution_generation))
    with r.pipeline(transaction=True) as pipe:
        pipe.xadd(
            CAPTURE_DEAD_LETTER_STREAM,
            failure_payload,
        )
        # Failure reaches PostgreSQL through the same durable ingester as
        # success. Never ACK source work without publishing its terminal state.
        pipe.xadd(CAPTURE_COMPLETION_STREAM, failure_payload)
        pipe.xack(CAPTURE_STREAM_KEY, CAPTURE_GROUP, message_id)
        pipe.execute()
    return True


def append_capture_attempt_event(
    job_id: str,
    event: Dict[str, Any],
    *,
    limit: int = 20,
) -> None:
    """Retain bounded append-only attempt evidence without worker hash reads."""

    key = _job_key(job_id)
    field = "attempt_history_json"
    record = {**event, "recorded_at": int(time.time())}
    r = _get_redis()
    if r:
        stream_key = f"{CAPTURE_ATTEMPT_STREAM_PREFIX}:{job_id}"
        r.xadd(
            stream_key,
            {"payload_json": json.dumps(record, sort_keys=True)},
            maxlen=max(1, limit),
            approximate=True,
        )
        r.expire(stream_key, 60 * 60 * 24 * 30)
        return

    history_raw = _mem_store.setdefault(key, {}).get(field)
    try:
        history = json.loads(history_raw) if history_raw else []
    except (TypeError, ValueError):
        history = []
    if not isinstance(history, list):
        history = []
    history.append(record)
    _mem_store[key][field] = json.dumps(history[-max(1, limit):], sort_keys=True)


def list_capture_attempt_events(job_id: str, *, limit: int = 20) -> list[Dict[str, Any]]:
    """Read recent attempt evidence in chronological order for diagnostics."""

    bounded_limit = max(1, limit)
    r = _get_redis()
    if r:
        entries = r.xrevrange(
            f"{CAPTURE_ATTEMPT_STREAM_PREFIX}:{job_id}",
            count=bounded_limit,
        )
        records: list[Dict[str, Any]] = []
        for event_id, fields in reversed(entries):
            try:
                record = json.loads(fields.get("payload_json") or "{}")
            except (TypeError, ValueError):
                continue
            if isinstance(record, dict):
                records.append({**record, "event_id": str(event_id)})
        return records

    raw = _mem_store.get(_job_key(job_id), {}).get("attempt_history_json")
    try:
        records = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        records = []
    return records[-bounded_limit:] if isinstance(records, list) else []


def next_capture_attempt(job_id: str) -> int:
    """Atomically number a worker attempt without making Redis authoritative."""
    r = _get_redis()
    if not r:
        if redis_required():
            raise RuntimeError("Redis is required for capture attempts")
        return 1
    key = f"capture_job_attempt:{job_id}"
    attempt = int(r.incr(key))
    r.expire(key, 60 * 60 * 24 * 30)
    return attempt


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _job_key(job_id: str) -> str:
    return f"job:{job_id}"


def create_job(
    job_id: str,
    user_id: str,
    comic_title: str = "",
    issue_number: str = "",
    slots: Optional[list[str]] = None,
) -> Dict[str, str]:
    """Create a new job record in the store and return it.

    FINAL_COMPLETE is absorbing (#153): a hash that already points at a
    written result is never reset. Raises JobAlreadyComplete instead, so a
    redelivered capture job cannot relabel itself running and pay again.
    """
    r = _get_redis()
    key = _job_key(job_id)
    current = r.hget(key, "status_final") if r else (_mem_store.get(key) or {}).get("status_final")
    if current == FinalStatus.FINAL_COMPLETE:
        raise JobAlreadyComplete(job_id)
    now = str(int(time.time()))
    record: Dict[str, str] = {
        "job_id": job_id,
        "user_id": user_id,
        "status_final": FinalStatus.SYNC_PENDING,
        "stage_final": "",
        "progress_final": "0",
        "error": "",
        "comic_title": comic_title,
        "issue_number": issue_number,
        "image_s3_keys_json": json.dumps({}),
        "result_s3_key": "",
        "pipeline_version": "premium_v1",
        "pipeline_action": "grading",
        "created_at": now,
        "updated_at": now,
    }
    if slots:
        record["required_slots_json"] = json.dumps(slots)

    if r:
        r.hset(key, mapping=record)
        r.expire(key, 60 * 60 * 24 * 30)  # 30-day TTL
        r.zadd(f"user_jobs:{user_id}", {job_id: float(now)})
    else:
        _mem_store.setdefault(key, {}).update(record)

    return record


def get_job(job_id: str) -> Optional[Dict[str, str]]:
    """Retrieve a job record by job_id.  Returns None if not found."""
    r = _get_redis()
    key = _job_key(job_id)
    if r:
        data = r.hgetall(key)
        return data if data else None
    return _mem_store.get(key)


def update_job(job_id: str, **fields: str) -> None:
    """Update one or more fields on an existing job record."""
    fields["updated_at"] = str(int(time.time()))
    r = _get_redis()
    key = _job_key(job_id)
    if r:
        r.hset(key, mapping=fields)
    else:
        if key not in _mem_store:
            return
        _mem_store[key].update(fields)


def set_image_s3_key(job_id: str, slot: str, s3_key: str) -> None:
    """Record that a specific slot image has been uploaded to S3."""
    job = get_job(job_id)
    if not job:
        return
    keys = json.loads(job.get("image_s3_keys_json") or "{}")
    keys[slot] = s3_key
    update_job(job_id, image_s3_keys_json=json.dumps(keys))


def get_image_s3_keys(job_id: str) -> Dict[str, str]:
    """Return mapping of slot → S3 key for all uploaded images."""
    job = get_job(job_id)
    if not job:
        return {}
    return json.loads(job.get("image_s3_keys_json") or "{}")


def list_user_jobs(user_id: str, limit: int = 50) -> list[str]:
    """Return job_ids for a user (most recent first)."""
    r = _get_redis()
    if r:
        return r.zrevrange(f"user_jobs:{user_id}", 0, limit - 1)
    # In-memory fallback: scan all keys
    prefix = "job:"
    jobs = [
        v for k, v in _mem_store.items()
        if k.startswith(prefix) and v.get("user_id") == user_id
    ]
    jobs.sort(key=lambda j: j.get("created_at", "0"), reverse=True)
    return [j["job_id"] for j in jobs[:limit]]


def list_recent_jobs(
    limit: int = 50,
    status_final: Optional[str] = None,
) -> list[Dict[str, str]]:
    """Return recent job records for local operator support tooling."""
    r = _get_redis()
    records: list[Dict[str, str]] = []
    if r:
        for key in r.scan_iter(match="job:*", count=100):
            data = r.hgetall(key)
            if data:
                records.append(dict(data))
    else:
        records = [
            dict(value)
            for key, value in _mem_store.items()
            if key.startswith("job:")
        ]

    if status_final:
        records = [
            record
            for record in records
            if record.get("status_final") == status_final
        ]

    records.sort(key=lambda record: int(record.get("updated_at", "0") or "0"), reverse=True)
    return records[:limit]


def capture_reclaim_idle_ms() -> int:
    """XAUTOCLAIM min idle for capture work (compose.gpu-worker.yml sets 30000).

    A running legacy worker refreshes its entry well inside this window
    (refresh_capture_job_claim), so only a dead worker's entry ages past it.
    """
    return int(os.getenv("CAPTURE_JOB_RECLAIM_IDLE_MS", "300000"))


# Reset the PEL idle clock of one entry only while ``consumer`` still owns it.
# XCLAIM JUSTID resets the idle time without counting a delivery. The XPENDING
# ownership check makes a stale refresh a no-op: after the XACK the id is gone,
# and an entry another consumer already took is never taken back.
_REFRESH_CAPTURE_CLAIM_LUA = """
local p = redis.call('XPENDING', KEYS[1], ARGV[1], ARGV[3], ARGV[3], 1)
if #p == 0 or p[1][2] ~= ARGV[2] then
    return 0
end
redis.call('XCLAIM', KEYS[1], ARGV[1], ARGV[2], 0, ARGV[3], 'JUSTID')
return 1
"""


def refresh_capture_job_claim(message_id: str, consumer: str) -> bool:
    """Keep a running job's entry from looking idle. False once it is not ours."""
    r = _get_redis()
    if not r or not hasattr(r, "eval"):
        return False
    return bool(int(r.eval(
        _REFRESH_CAPTURE_CLAIM_LUA, 1, CAPTURE_STREAM_KEY,
        CAPTURE_GROUP, consumer, message_id,
    )))


# ---------------------------------------------------------------------------
# Lost dispatch evidence (#155), read by the periodic capture reconciler
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CaptureDispatchEvidence:
    """What Redis still holds for one queued + dispatched capture job (#155).

    ``guard`` is ``capture_job_enqueued:{job_id}``. ``live_entry`` is true when
    an entry naming the job is still deliverable: pending in a consumer
    group's PEL or not yet delivered, on the dispatch stream or the completion
    stream. ``worker_seen_at`` is the legacy worker's last ``job:{job_id}``
    ``updated_at`` (unix seconds), or None. The streams and the hash are read
    only for jobs whose guard is missing; for the others both stay unset.
    """

    guard: bool
    live_entry: bool
    worker_seen_at: float | None


# A scan larger than this is treated as inconclusive: nothing is acted on.
CAPTURE_LIVE_ENTRY_SCAN_LIMIT = 10_000
_LIVE_ENTRY_PAGE = 500


def _live_stream_job_ids(r: Any, stream: str, group: str) -> set[str] | None:
    """Job ids of entries a consumer of ``group`` can still be given.

    That is every PEL entry (delivered, not acked) plus every entry after the
    group's last-delivered-id. Acked entries are excluded: their consumer
    already published a completion or failure. Returns None when the scan
    exceeds CAPTURE_LIVE_ENTRY_SCAN_LIMIT.
    """
    if not r.exists(stream):
        return set()
    job_ids: set[str] = set()
    groups = [g for g in r.xinfo_groups(stream) if g.get("name") == group]
    last_delivered = str(groups[0].get("last-delivered-id") or "0-0") if groups else "0-0"
    if groups:
        pending = r.xpending_range(
            stream, group, min="-", max="+", count=CAPTURE_LIVE_ENTRY_SCAN_LIMIT + 1,
        )
        if len(pending) > CAPTURE_LIVE_ENTRY_SCAN_LIMIT:
            return None
        if pending:
            with r.pipeline(transaction=False) as pipe:
                for item in pending:
                    message_id = item["message_id"]
                    pipe.xrange(stream, min=message_id, max=message_id, count=1)
                for entries in pipe.execute():
                    for _entry_id, fields in entries or []:
                        job_ids.add(str(fields.get("job_id") or ""))
    cursor = f"({last_delivered}"
    scanned = 0
    while True:
        batch = r.xrange(stream, min=cursor, max="+", count=_LIVE_ENTRY_PAGE)
        for _entry_id, fields in batch:
            job_ids.add(str(fields.get("job_id") or ""))
        scanned += len(batch)
        if len(batch) < _LIVE_ENTRY_PAGE:
            break
        if scanned >= CAPTURE_LIVE_ENTRY_SCAN_LIMIT:
            return None
        cursor = f"({batch[-1][0]}"
    job_ids.discard("")
    return job_ids


def capture_dispatch_evidence(job_ids: list[str]) -> Optional[Dict[str, CaptureDispatchEvidence]]:
    """Read-only Redis evidence for queued + dispatched jobs.

    Returns None when Redis is unavailable or a scan is inconclusive, so a
    caller can never mistake "could not look" for "entry is gone". Redis
    errors propagate to the caller.
    """
    r = _get_redis()
    if not r:
        return None
    ids = list(dict.fromkeys(job_ids))
    if not ids:
        return {}
    with r.pipeline(transaction=False) as pipe:
        for job_id in ids:
            pipe.exists(f"capture_job_enqueued:{job_id}")
        guards = [bool(value) for value in pipe.execute()]
    missing = [job_id for job_id, guard in zip(ids, guards) if not guard]
    live: set[str] = set()
    seen: Dict[str, float | None] = {}
    if missing:
        for stream, group in (
            (CAPTURE_STREAM_KEY, CAPTURE_GROUP),
            (CAPTURE_COMPLETION_STREAM, CAPTURE_COMPLETION_GROUP),
        ):
            found = _live_stream_job_ids(r, stream, group)
            if found is None:
                return None
            live |= found
        with r.pipeline(transaction=False) as pipe:
            for job_id in missing:
                pipe.hget(_job_key(job_id), "updated_at")
            for job_id, raw in zip(missing, pipe.execute()):
                try:
                    seen[job_id] = float(raw) if raw not in (None, "") else None
                except (TypeError, ValueError):
                    seen[job_id] = None
    return {
        job_id: CaptureDispatchEvidence(
            guard=guard,
            live_entry=job_id in live,
            worker_seen_at=seen.get(job_id),
        )
        for job_id, guard in zip(ids, guards)
    }
