"""Attempt records for a legacy capture job, kept in the photo store (#172).

The legacy GPU worker has Redis and the photo store, and no database. Its
attempt counter (``capture_job_attempt:{job_id}``) and its status hash
(``job:{job_id}``) live only in Redis. A Redis that lost its state restarted
the count at 1, so the attempt cap no longer bounded paid runs; a Redis that
dropped while a run finished left a written result that the next delivery
could not see, so the book was paid for again or dead-lettered.

The worker therefore writes two kinds of write-once object next to the job's
manifest, in ``users/<key>/submissions/<id>/pipeline/<job>/``:

    attempt-<n>.json    before the paid work of attempt n
    completed.json      after the result object, naming it

Redis stays the transport. These records are what survives it. They are
looked up by name. Neither name starts with ``result-``, which is what the
lost-dispatch reconciler lists
(``capture_result_ingester._resolve_lost_legacy_dispatch``), and both sit
under the account's folder, so deleting the account removes them.

Absence is never inferred from an error: a store that does not answer raises
(``CaptureObjectStore.exists``). The worker checks at startup that its store
can say "not there" at all (``require_store_that_reports_absence``).
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from typing import Any

from app.services.capture_object_store import CaptureObjectStore


MANIFEST_NAME = "manifest.json"
COMPLETED_NAME = "completed.json"
STARTED_SCHEMA = "capture_attempt_started_v1"
COMPLETED_SCHEMA = "capture_attempt_completed_v1"


class AttemptRecordUnavailable(RuntimeError):
    """A record could not be written, or one that exists cannot be trusted."""


@dataclass(frozen=True)
class RecordedResult:
    attempt: int
    result_key: str
    result_sha256: str
    result_byte_size: int
    worker_started_at: float | None


def job_folder(manifest_key: str, job_id: str) -> str | None:
    """The job's own folder, taken from its manifest key; None for any other shape.

    All three places that create a job write ``<folder>/pipeline/<job>/manifest.json``
    (capture_intake, capture_retry, capture_retake). The folder must end in the
    job's id: a folder shared between jobs would make a retry inherit its
    parent's attempts.
    """
    folder, _, name = manifest_key.strip("/").rpartition("/")
    if not job_id or name != MANIFEST_NAME or not folder.endswith(f"/pipeline/{job_id}"):
        return None
    return folder


def _started_key(folder: str, attempt: int) -> str:
    return f"{folder}/attempt-{int(attempt)}.json"


def _present(store: CaptureObjectStore, key: str) -> bool:
    exists = getattr(store, "exists", None)
    if exists is not None:
        return bool(exists(key))
    return store.head(key) is not None


def _write_once(store: CaptureObjectStore, key: str, record: dict[str, Any]) -> None:
    encoded = json.dumps(record, sort_keys=True, separators=(",", ":")).encode()
    handle, staged_path = store.staging_file()
    try:
        with handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        store.put_immutable(
            staged_path, key, hashlib.sha256(encoded).hexdigest(), len(encoded), "application/json",
        )
    finally:
        staged_path.unlink(missing_ok=True)


def require_store_that_reports_absence(store: CaptureObjectStore) -> None:
    """Raise unless the store answers "not there" for an object that does not exist.

    Every lookup here depends on that answer. A store that refuses instead (a
    key without permission to see the bucket, a wrong endpoint) would make each
    delivery look unreadable and hold it. The worker calls this once at startup
    so that such a setup fails there, with this message, and not job by job.
    """
    probe = "users/worker-probe/submissions/none/pipeline/none/attempt-0.json"
    try:
        present = _present(store, probe)
    except Exception as exc:  # noqa: BLE001
        raise AttemptRecordUnavailable(
            "the photo store did not say whether a missing object exists "
            f"({exc.__class__.__name__}: {exc}). Check that it is reachable and that this key may "
            "read and list under the capture prefix."
        ) from exc
    if present:
        raise AttemptRecordUnavailable(f"the photo store reports the probe object {probe} as present")


def last_started(store: CaptureObjectStore, folder: str, limit: int) -> int:
    """The highest attempt in 1..limit that is on record; 0 when none is.

    Only numbers up to the attempt cap are ever written, so the cap is the
    limit. A gap (attempt 2 on record without attempt 1) still counts as 2.
    """
    for attempt in range(max(0, int(limit)), 0, -1):
        if _present(store, _started_key(folder, attempt)):
            return attempt
    return 0


def record_start(
    store: CaptureObjectStore,
    folder: str,
    *,
    job_id: str,
    attempt: int,
    worker: str,
    message_id: str,
    started_at: float,
) -> None:
    """Put attempt ``attempt`` on record before its paid work.

    The object is write-once and its bytes are this delivery's own, so a second
    delivery that worked out the same number cannot record it too. Any failure
    raises: without the record the run must not start.
    """
    try:
        _write_once(store, _started_key(folder, attempt), {
            "schema": STARTED_SCHEMA,
            "job_id": job_id,
            "attempt": int(attempt),
            "worker": worker,
            "message_id": message_id,
            "started_at": float(started_at),
        })
    except Exception as exc:  # noqa: BLE001 - every cause means the same thing here
        raise AttemptRecordUnavailable(
            f"capture attempt {attempt} of job {job_id} could not be put on record"
        ) from exc


def record_completed(
    store: CaptureObjectStore,
    folder: str,
    *,
    job_id: str,
    attempt: int,
    result_key: str,
    result_sha256: str,
    result_byte_size: int,
    worker_started_at: float | None,
) -> None:
    """Name the written result object. The first record stands; a second one raises."""
    try:
        _write_once(store, f"{folder}/{COMPLETED_NAME}", {
            "schema": COMPLETED_SCHEMA,
            "job_id": job_id,
            "attempt": int(attempt),
            "result_key": result_key,
            "result_sha256": result_sha256,
            "result_byte_size": int(result_byte_size),
            "worker_started_at": None if worker_started_at is None else float(worker_started_at),
        })
    except Exception as exc:  # noqa: BLE001
        raise AttemptRecordUnavailable(f"capture result of job {job_id} could not be put on record") from exc


def recorded_result(store: CaptureObjectStore, folder: str, job_id: str) -> RecordedResult | None:
    """The result a finished attempt put on record, or None when there is none.

    A record that is there but unreadable, or that names another job, raises:
    the caller holds the delivery instead of paying for the book again.
    """
    key = f"{folder}/{COMPLETED_NAME}"
    if not _present(store, key):
        return None
    try:
        record = json.loads(store.read(key))
        if not isinstance(record, dict) or record.get("schema") != COMPLETED_SCHEMA:
            raise ValueError("unknown schema")
        if record.get("job_id") != job_id:
            raise ValueError("another job's record")
        attempt = int(record["attempt"])
        result_key = str(record["result_key"])
        result_sha256 = str(record["result_sha256"])
        if attempt < 1 or f"/pipeline/{job_id}/result-" not in result_key or len(result_sha256) != 64:
            raise ValueError("fields out of range")
        started = record.get("worker_started_at")
        return RecordedResult(
            attempt=attempt,
            result_key=result_key,
            result_sha256=result_sha256,
            result_byte_size=int(record["result_byte_size"]),
            worker_started_at=None if started is None else float(started),
        )
    except Exception as exc:  # noqa: BLE001
        raise AttemptRecordUnavailable(f"capture result record of job {job_id} cannot be trusted") from exc
