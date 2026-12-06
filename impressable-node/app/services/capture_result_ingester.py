"""Plex-side validation and PostgreSQL commit for GPU worker results."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from sqlalchemy.orm import Session

from app.models.db_models import (
    CaptureArtifact,
    CaptureJob,
    CaptureSubmission,
    PremiumGradeRecord,
)
from app.models.premium import PremiumGradeResult
from app.services.capture_identity_projection import identity_snapshot_from_result
from app.services.capture_execution import (
    DURABLE_EXECUTION_PROTOCOL,
    DURABLE_RESULT_READY,
    EXECUTION_RESULT_READY,
)
from app.services.capture_object_store import CaptureObjectStore
from app.services.capture_quality import CaptureFailure
from app.services import hosted_limits, model_usage


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
logger = logging.getLogger(__name__)


@dataclass
class DurableResultReconcileCursor:
    """Process-owned scheduling state for bounded result-ready scans.

    This is deliberately not execution authority and is never stored on a
    CaptureJob.  A restart can safely begin a fresh scan because the existing
    result identity and generation fences decide whether a row may ingest.
    """

    after_id: str | None = None
    cycle_high_water_id: str | None = None


def ingest_capture_failure(db: Session, payload: dict[str, str]) -> bool:
    """Commit an idempotent terminal failure before the stream is ACKed."""
    job = db.query(CaptureJob).filter(CaptureJob.id == payload["job_id"]).one()
    if job.execution_protocol == DURABLE_EXECUTION_PROTOCOL:
        generation = _payload_generation(payload)
        if (
            payload.get("execution_protocol") != DURABLE_EXECUTION_PROTOCOL
            or generation is None
            or generation != job.execution_generation
            or generation != job.terminal_failure_generation
            or job.execution_state != "terminal_failed"
        ):
            # Reject stale/malformed transport evidence without allowing it to
            # mutate the newer durable job.  The caller may safely ACK it.
            return False
    elif payload.get("execution_protocol") is not None or payload.get("execution_generation") is not None:
        # Never allow a versioned failure event to become a legacy mutation.
        return False
    submission = db.query(CaptureSubmission).filter(
        CaptureSubmission.id == job.submission_id,
        CaptureSubmission.user_id == job.user_id,
    ).with_for_update().one()
    db.refresh(job)
    if job.execution_protocol == DURABLE_EXECUTION_PROTOCOL:
        generation = _payload_generation(payload)
        if (
            payload.get("execution_protocol") != DURABLE_EXECUTION_PROTOCOL
            or generation is None
            or generation != job.execution_generation
            or generation != job.terminal_failure_generation
            or job.execution_state != "terminal_failed"
        ):
            return False
    if job.state in {"complete", "failed", "dead_letter"}:
        return False
    state = payload["state"]
    if state not in {"failed", "dead_letter"}:
        raise ValueError("invalid capture terminal failure state")
    failure = CaptureFailure.model_validate_json(payload["failure_json"])
    job.state = state
    job.error_class = payload["error_class"][:100]
    job.error_message = failure.model_dump_json()
    job.attempt_count = max(job.attempt_count or 0, int(payload["attempt_count"]))
    job.completed_at = datetime.fromtimestamp(float(payload["failed_at"]), timezone.utc)
    if payload.get("worker_started_at") and job.started_at is None:
        job.started_at = datetime.fromtimestamp(float(payload["worker_started_at"]), timezone.utc)
    latest = db.query(CaptureJob).filter(
        CaptureJob.submission_id == submission.id,
    ).order_by(CaptureJob.created_at.desc(), CaptureJob.id.desc()).first()
    if latest.id == job.id:
        submission.state = "failed"
    submission.updated_at = datetime.now(timezone.utc)
    # Refresh the replica bundle's workflow/failure metadata as well as bytes.
    submission.protected_at = None
    db.commit()
    # Same terminal guard as a completion: a late publisher publishes nothing.
    from app.services.job_store import retire_capture_dispatch_guard

    retire_capture_dispatch_guard(job.id)
    return True


def ingest_capture_result(
    db: Session,
    store: CaptureObjectStore,
    job_id: str,
    result_key: str,
    result_sha256: str,
    *,
    attempt_count: int | None = None,
    worker_started_at: float | None = None,
    execution_protocol: str | None = None,
    execution_generation: int | None = None,
) -> bool:
    """Validate the immutable result and idempotently commit its lineage."""
    job = db.query(CaptureJob).filter(CaptureJob.id == job_id).first()
    if job is None:
        raise KeyError("capture job not found")
    if job.execution_protocol == DURABLE_EXECUTION_PROTOCOL:
        if not _v1_result_is_admissible(
            job,
            execution_protocol=execution_protocol,
            execution_generation=execution_generation,
            result_key=result_key,
            result_sha256=result_sha256,
        ):
            return False
    elif execution_protocol is not None or execution_generation is not None:
        # A versioned event is never permitted to fall through to legacy.
        return False
    submission = db.query(CaptureSubmission).filter(
        CaptureSubmission.id == job.submission_id,
        CaptureSubmission.user_id == job.user_id,
    ).with_for_update().one()
    db.refresh(job)
    if job.execution_protocol == DURABLE_EXECUTION_PROTOCOL and not _v1_result_is_admissible(
        job,
        execution_protocol=execution_protocol,
        execution_generation=execution_generation,
        result_key=result_key,
        result_sha256=result_sha256,
    ):
        return False
    if job.state in {"failed", "dead_letter"}:
        return False  # A late duplicate worker must not revive a terminal job.
    if job.state == "complete":
        if job.result_object_key != result_key or job.result_sha256 != result_sha256:
            raise ValueError("completed capture result conflict")
        return False

    stored = store.head(result_key)
    if stored is None or stored.sha256 != result_sha256:
        raise ValueError("capture result hash verification failed")
    if (
        job.execution_protocol == DURABLE_EXECUTION_PROTOCOL
        and stored.byte_size != job.durable_result_byte_size
    ):
        raise ValueError("capture durable result byte-size verification failed")
    try:
        result = PremiumGradeResult.model_validate(json.loads(store.read(result_key)))
    except (KeyError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("capture result schema validation failed") from exc

    grade_record = db.query(PremiumGradeRecord).filter(
        PremiumGradeRecord.submission_id == job.submission_id,
        PremiumGradeRecord.user_id == job.user_id,
        PremiumGradeRecord.status == "draft",
    ).first()
    if grade_record is None:
        grade_record = PremiumGradeRecord(
            user_id=job.user_id,
            comic_id=result.comic_id,
            submission_id=job.submission_id,
            status="draft",
            grade_result=result.model_dump(mode="json"),
            current_grade=Decimal(result.current_grade),
            potential_grade=Decimal(result.potential_grade),
            grade_confidence=Decimal(str(result.grade_confidence)),
            model_versions=result.model_versions or {},
            policy_version=(result.policy_version or "premium_v1")[:20],
            telemetry_snapshot=result.telemetry_snapshot,
        )
        db.add(grade_record)
        db.flush()

    existing = db.query(CaptureArtifact).filter(
        CaptureArtifact.job_id == job_id,
        CaptureArtifact.kind == "pipeline_result",
    ).first()
    if existing and (existing.object_key != result_key or existing.sha256 != result_sha256):
        raise ValueError("capture result artifact conflict")
    if not existing:
        db.add(
            CaptureArtifact(
                id=str(uuid4()),
                submission_id=job.submission_id,
                job_id=job.id,
                user_id=job.user_id,
                kind="pipeline_result",
                schema_version="premium_result_v1",
                producer="capture_gpu_worker",
                producer_version="1",
                object_key=result_key,
                inline_payload={"grade_record_id": grade_record.id},
                sha256=result_sha256,
                byte_size=stored.byte_size,
                created_at=datetime.now(timezone.utc),
            )
        )
    now = datetime.now(timezone.utc)
    job.state = "complete"
    if job.execution_protocol == DURABLE_EXECUTION_PROTOCOL:
        job.execution_state = "complete"
    if attempt_count is not None:
        job.attempt_count = max(job.attempt_count or 0, int(attempt_count))
    if worker_started_at is not None and job.started_at is None:
        job.started_at = datetime.fromtimestamp(float(worker_started_at), timezone.utc)
    job.result_object_key = result_key
    job.result_sha256 = result_sha256
    job.completed_at = now
    # Same transaction as the completion: a delivered hosted book is counted
    # exactly when its job becomes complete, once per submission.
    hosted_limits.count_delivered_book(db, job, result)
    # What the model calls cost and which models ran, for the job's owner to see (M2.10). A summary of
    # what the result already says; it decides nothing about the job.
    job.model_usage = model_usage.summarize(result.telemetry_snapshot, job.billing_mode, job_id=job.id)
    latest = db.query(CaptureJob).filter(
        CaptureJob.submission_id == job.submission_id,
    ).order_by(CaptureJob.created_at.desc(), CaptureJob.id.desc()).first()
    if latest and latest.id == job.id:
        submission.state = "audit_ready"
        submission.identity_snapshot = identity_snapshot_from_result(result)
        # The result is a new immutable object not covered by an earlier receipt.
        submission.protected_at = None
        submission.updated_at = now
    db.commit()
    # The completed state is now committed. A publisher in another process
    # (a repeated /complete, a retake or retry completion, or
    # scripts/reconcile_capture_jobs.py) may have claimed the row while it was
    # still queued and not yet reached Redis. Deleting the guard here would let
    # its SET NX succeed and publish the job again (#150), so the guard is
    # overwritten with a terminal value that the dispatch Lua refuses to
    # publish. Only that terminal value expires.
    from app.services.job_store import retire_capture_dispatch_guard

    retire_capture_dispatch_guard(job.id)
    return True


def reconcile_durable_result_ready_jobs(
    db: Session,
    store: CaptureObjectStore,
    *,
    limit: int = 25,
    cursor: DurableResultReconcileCursor | None = None,
) -> int:
    """Boundedly ingest v1 results whose Redis completion event was lost.

    This is intentionally result-only.  It never claims, redispatches, or
    retries inference, and it does not interpret an execution lease as proof
    that an unfinished worker stopped.
    """
    bounded_limit = max(1, min(int(limit), 100))
    cursor = cursor or DurableResultReconcileCursor()
    ready_jobs = db.query(CaptureJob).filter(
        CaptureJob.execution_protocol == DURABLE_EXECUTION_PROTOCOL,
        CaptureJob.execution_state == EXECUTION_RESULT_READY,
        CaptureJob.durable_result_state == DURABLE_RESULT_READY,
    )
    if cursor.cycle_high_water_id is None:
        high_water_id = ready_jobs.with_entities(CaptureJob.id).order_by(
            CaptureJob.id.desc()
        ).limit(1).scalar()
        if high_water_id is None:
            cursor.after_id = None
            return 0
        cursor.cycle_high_water_id = high_water_id
        cursor.after_id = None

    jobs = ready_jobs.filter(
        CaptureJob.id <= cursor.cycle_high_water_id,
    )
    if cursor.after_id is not None:
        jobs = jobs.filter(CaptureJob.id > cursor.after_id)
    jobs = jobs.order_by(CaptureJob.id.asc()).limit(bounded_limit).all()
    if not jobs:
        # The next tick starts a new bounded cycle.  Do not begin it in this
        # call: a corrupt high-water row must not turn one invocation into an
        # unbounded loop of held rows.
        cursor.after_id = None
        cursor.cycle_high_water_id = None
        return 0

    # Advance scheduling progress before validation/object access.  A missing
    # or corrupt ready result remains untouched and is retried on the next
    # cycle; it cannot monopolize every bounded invocation in this process.
    cursor.after_id = jobs[-1].id
    candidates = [
        (
            job.id,
            job.durable_result_object_key,
            job.durable_result_sha256,
            job.durable_result_generation,
        )
        for job in jobs
    ]
    count = 0
    for job_id, result_key, result_sha256, generation in candidates:
        if not (result_key and result_sha256 and generation):
            continue
        try:
            if ingest_capture_result(
                db,
                store,
                job_id,
                result_key,
                result_sha256,
                execution_protocol=DURABLE_EXECUTION_PROTOCOL,
                execution_generation=generation,
            ):
                count += 1
        except Exception:
            # A malformed/missing object is held for operator inspection, but
            # cannot starve a later ready result in this bounded scan.
            db.rollback()
            logger.exception("capture durable result remains held job_id=%s", job_id)
    return count


def _payload_generation(payload: dict[str, str]) -> int | None:
    try:
        generation = int(payload.get("execution_generation") or "")
    except (TypeError, ValueError):
        return None
    return generation if generation > 0 else None


def _matches_durable_result(
    job: CaptureJob,
    *,
    execution_protocol: str | None,
    execution_generation: int | None,
    result_key: str,
    result_sha256: str,
) -> bool:
    """Use both generation and opaque durable fields; generation is not enough."""
    return bool(
        _matches_durable_result_identity(
            job,
            execution_protocol=execution_protocol,
            execution_generation=execution_generation,
        )
        and job.execution_state == EXECUTION_RESULT_READY
        and job.durable_result_state == DURABLE_RESULT_READY
        and job.durable_result_object_key == result_key
        and job.durable_result_sha256 == result_sha256
        and _valid_durable_result_fields(job)
        and isinstance(result_key, str)
        and bool(result_key)
        and isinstance(result_sha256, str)
        and bool(_SHA256_RE.fullmatch(result_sha256))
    )


def _v1_result_is_admissible(
    job: CaptureJob,
    *,
    execution_protocol: str | None,
    execution_generation: int | None,
    result_key: str,
    result_sha256: str,
) -> bool:
    if job.state == "complete":
        return bool(
            _matches_durable_result_identity(
                job,
                execution_protocol=execution_protocol,
                execution_generation=execution_generation,
            )
            and job.result_object_key == result_key
            and job.result_sha256 == result_sha256
        )
    return _matches_durable_result(
        job,
        execution_protocol=execution_protocol,
        execution_generation=execution_generation,
        result_key=result_key,
        result_sha256=result_sha256,
    )


def _matches_durable_result_identity(
    job: CaptureJob,
    *,
    execution_protocol: str | None,
    execution_generation: int | None,
) -> bool:
    return bool(
        execution_protocol == DURABLE_EXECUTION_PROTOCOL
        and isinstance(execution_generation, int)
        and not isinstance(execution_generation, bool)
        and execution_generation > 0
        and job.execution_generation == execution_generation
        and job.durable_result_generation == execution_generation
    )


def _valid_durable_result_fields(job: CaptureJob) -> bool:
    return bool(
        isinstance(job.durable_result_generation, int)
        and not isinstance(job.durable_result_generation, bool)
        and job.durable_result_generation > 0
        and isinstance(job.durable_result_object_key, str)
        and job.durable_result_object_key
        and isinstance(job.durable_result_sha256, str)
        and _SHA256_RE.fullmatch(job.durable_result_sha256)
        and isinstance(job.durable_result_byte_size, int)
        and not isinstance(job.durable_result_byte_size, bool)
        and job.durable_result_byte_size > 0
        and isinstance(job.durable_result_schema_version, str)
        and job.durable_result_schema_version == "premium_result_v1"
    )


def requeue_queued_capture_jobs(db: Session) -> int:
    """Reconcile capture jobs whose durable dispatch has not completed.

    ``dispatched`` rows are not replayed (a committed publication repeated by
    a periodic reconciler would duplicate expensive inference), except a row
    whose Redis entry and guard are gone (#155): see the call below. A crash
    during publication is recorded as ``dispatching`` and is reclaimed by the
    shared, lease-based compare-and-set helper.
    """
    from app.services.capture_intake import _dispatch_committed_capture_job
    reconcile_lost_dispatched_capture_jobs(db)  # #155; may return v1 rows to pending
    queued = db.query(CaptureJob).filter(
        CaptureJob.state == "queued",
        CaptureJob.dispatch_state.in_(("pending", "failed", "dispatching")),
    ).all()
    count = 0
    for job in queued:
        receipt = _dispatch_committed_capture_job(db, job)
        if receipt is not None and receipt.outcome == "enqueued":
            count += 1
    return count  # enqueued this pass; lost-entry actions are logged, not counted


# --- Lost dispatch entries (#155) -------------------------------------------
# A queued + dispatched row whose stream entry and guard Redis no longer holds
# (flush, replaced volume, or the last second of writes under appendfsync
# everysec) is invisible to every other path. The periodic reconciler finds
# it, records the first sighting on the row, and acts only after the entry has
# stayed missing for the grace period with no worker activity:
#   v1, never claimed (state queued, execution_state queued): back to pending,
#     so the normal dispatch path re-sets the guard and re-adds the entry.
#     claim_capture_execution admits one claim per generation, so this cannot
#     start a second paid run.
#   legacy: no durable claim exists, so it is never republished. A result
#     object the worker already wrote is ingested; with none, the job becomes
#     a retryable dead letter the owner can retry. Ambiguity is held.
# Held rows carry dispatch_last_error = LOST_DISPATCH_HELD for an operator
# (docs/runbooks/2026-10-22_capture_redis_loss_recovery.md).
LOST_DISPATCH_DETECTED = "redis_entry_missing"
LOST_DISPATCH_HELD = "redis_entry_missing_held"
LOST_DISPATCH_ERROR_CLASS = "RedisDispatchEntryLost"
LOST_DISPATCH_SCAN_LIMIT = 500
_LOST_DISPATCH_FAILURE = {
    "code": "dispatch_lost",
    "message": "Grading could not finish. Your originals are saved. You can retry this saved set.",
    "retryable": True,
}


def lost_dispatch_grace_seconds() -> int:
    """CAPTURE_LOST_DISPATCH_GRACE_SECONDS (default 1800), never below the
    worker reclaim idle time (CAPTURE_JOB_RECLAIM_IDLE_MS)."""
    import os

    try:
        configured = int(os.getenv("CAPTURE_LOST_DISPATCH_GRACE_SECONDS", "1800"))
    except ValueError:
        configured = 1800
    try:
        reclaim_seconds = int(os.getenv("CAPTURE_JOB_RECLAIM_IDLE_MS", "300000")) // 1000
    except ValueError:
        reclaim_seconds = 300
    return max(1, configured, reclaim_seconds)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _mark_lost_dispatch(db: Session, job: CaptureJob, **values) -> bool:
    """CAS on the row exactly as this pass read it; a concurrent pass loses."""
    from sqlalchemy import update

    observed = (
        CaptureJob.dispatch_last_error.is_(None)
        if job.dispatch_last_error is None
        else CaptureJob.dispatch_last_error == job.dispatch_last_error
    )
    changed = db.execute(
        update(CaptureJob)
        .where(
            CaptureJob.id == job.id,
            CaptureJob.state == "queued",
            CaptureJob.dispatch_state == "dispatched",
            CaptureJob.dispatch_attempt_count == job.dispatch_attempt_count,
            observed,
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    ).rowcount
    db.commit()
    return bool(changed)


def _hold_lost_dispatch(db: Session, job: CaptureJob, reason: str) -> bool:
    if _mark_lost_dispatch(db, job, dispatch_last_error=LOST_DISPATCH_HELD):
        logger.error(
            "capture_dispatch_lost held for operator job_id=%s protocol=%s reason=%s",
            job.id, job.execution_protocol, reason,
        )
        return True
    return False


def _hash_named_lost_result(
    store: CaptureObjectStore,
    job: CaptureJob,
    prefix: str,
    keys: list[str],
) -> str | None:
    """The result key a FINAL_COMPLETE job:{id} names, if it verifies (#153 x #155).

    The hash must be FINAL_COMPLETE with result_s3_key and result_sha256; the
    key must be one of this job's listed result objects, its name must carry
    that digest, and the stored object must have it. Anything else is None,
    and the caller keeps the operator hold. Read errors propagate.
    """
    from app.services import job_store

    record = job_store.get_job(job.id) or {}
    if record.get("status_final") != job_store.FinalStatus.FINAL_COMPLETE:
        return None
    key = record.get("result_s3_key") or ""
    digest = record.get("result_sha256") or ""
    if not digest or key not in keys or not key.startswith(prefix) or key[len(prefix):-len(".json")] != digest:
        return None
    stored = store.head(key)
    if stored is None or stored.sha256 != digest:
        return None
    return key


def _resolve_lost_legacy_dispatch(
    db: Session,
    store: CaptureObjectStore | None,
    job: CaptureJob,
    now: datetime,
) -> bool:
    """Ingest the one result a legacy worker wrote, else dead-letter (retryable)."""
    from app.services.capture_intake import _opaque_user_key
    from app.services.capture_object_store import get_capture_object_store

    store = store or get_capture_object_store()
    prefix = (
        f"users/{_opaque_user_key(job.user_id)}/submissions/{job.submission_id}/"
        f"pipeline/{job.id}/result-"
    )
    list_keys = getattr(store, "list_keys", None)
    if list_keys is None:
        return _hold_lost_dispatch(db, job, "object_store_cannot_list")
    keys = [key for key in list_keys(prefix) if key.endswith(".json")]
    if len(keys) > 1:
        # A run whose completion publish raised after FINAL_COMPLETE (#153),
        # then a Redis loss and a rerun, leaves several objects. The hash
        # names the one the last run committed to; only that one is ingested.
        try:
            named = _hash_named_lost_result(store, job, prefix, keys)
        except Exception:  # noqa: BLE001 - a read error is never evidence
            logger.exception("capture_dispatch_lost job hash or store unreadable; no action job_id=%s", job.id)
            return False
        if named is None:
            return _hold_lost_dispatch(db, job, "several_result_objects")
        logger.error(
            "capture_dispatch_lost several result objects; ingesting the FINAL_COMPLETE hash's result job_id=%s result_key=%s",
            job.id, named,
        )
        keys = [named]
    if keys:
        digest = keys[0][len(prefix):-len(".json")]
        try:
            ingested = ingest_capture_result(db, store, job.id, keys[0], digest)
        except Exception:  # noqa: BLE001 - a bad object must not stop the pass
            db.rollback()
            logger.exception("capture_dispatch_lost result ingest failed job_id=%s", job.id)
            return _hold_lost_dispatch(db, job, "result_object_rejected")
        if ingested:
            logger.error(
                "capture_dispatch_lost recovered written result job_id=%s result_key=%s",
                job.id, keys[0],
            )
        return ingested
    terminal = ingest_capture_failure(db, {
        "job_id": job.id,
        "event_type": "failure",
        "state": "dead_letter",
        "attempt_count": str(job.attempt_count or 0),
        "error_class": LOST_DISPATCH_ERROR_CLASS,
        "failure_json": json.dumps(_LOST_DISPATCH_FAILURE, sort_keys=True),
        "failed_at": str(now.timestamp()),
    })
    if terminal:
        logger.error(
            "capture_dispatch_lost legacy job dead-lettered (retryable, no result object) job_id=%s",
            job.id,
        )
    return terminal


def _reconcile_lost_dispatched_capture_jobs(
    db: Session,
    store: CaptureObjectStore | None = None,
) -> int:
    """Detect and resolve queued + dispatched rows that Redis lost (#155).

    Acts on a row only when all of these hold: the guard key is absent; no
    entry naming the job is pending or undelivered on the dispatch or the
    completion stream; the row was first seen in that state at least
    lost_dispatch_grace_seconds() ago; and no legacy worker has touched
    job:{id} within the grace period. When Redis is unreachable, or a scan is
    too large to be conclusive, nothing is done. Returns the rows acted on.
    """
    from datetime import timedelta

    from sqlalchemy import or_

    from app.services import capture_intake, job_store
    from app.services.capture_execution import DURABLE_RESULT_ABSENT, EXECUTION_QUEUED

    rows = db.query(CaptureJob).filter(
        CaptureJob.state == "queued",
        CaptureJob.dispatch_state == "dispatched",
        or_(
            CaptureJob.dispatch_last_error.is_(None),
            CaptureJob.dispatch_last_error != LOST_DISPATCH_HELD,
        ),
    ).order_by(CaptureJob.dispatched_at, CaptureJob.id).limit(LOST_DISPATCH_SCAN_LIMIT).all()
    if not rows:
        return 0
    try:
        evidence = job_store.capture_dispatch_evidence([job.id for job in rows])
    except Exception:  # noqa: BLE001 - absence is never inferred from an error
        logger.exception("capture_dispatch_lost evidence read failed; no action")
        return 0
    if evidence is None:
        return 0
    now = capture_intake.utcnow()
    grace = timedelta(seconds=lost_dispatch_grace_seconds())
    acted = 0
    for job in rows:
        seen = evidence.get(job.id)
        if seen is None:
            continue
        if seen.guard or seen.live_entry:
            if job.dispatch_last_error == LOST_DISPATCH_DETECTED and _mark_lost_dispatch(
                db, job, dispatch_last_error=None,
            ):
                logger.warning("capture_dispatch_lost cleared, entry present job_id=%s", job.id)
            continue
        if job.dispatch_last_error != LOST_DISPATCH_DETECTED:
            # First sighting. dispatch_last_attempt_at is otherwise read only
            # while dispatch_state = dispatching; here it records when the
            # loss was first seen, and the next dispatch claim overwrites it.
            if _mark_lost_dispatch(
                db, job, dispatch_last_error=LOST_DISPATCH_DETECTED, dispatch_last_attempt_at=now,
            ):
                logger.error(
                    "capture_dispatch_lost detected job_id=%s protocol=%s dispatched_at=%s grace_s=%s",
                    job.id, job.execution_protocol, job.dispatched_at, int(grace.total_seconds()),
                )
            continue
        first_seen = _aware(job.dispatch_last_attempt_at)
        if first_seen is None or now - first_seen < grace:
            continue
        if seen.worker_seen_at is not None and now.timestamp() - seen.worker_seen_at < grace.total_seconds():
            logger.warning("capture_dispatch_lost deferred, recent worker activity job_id=%s", job.id)
            continue
        if job.execution_protocol == DURABLE_EXECUTION_PROTOCOL:
            if job.execution_state == EXECUTION_QUEUED and job.durable_result_state == DURABLE_RESULT_ABSENT:
                if _mark_lost_dispatch(db, job, dispatch_state="pending"):
                    acted += 1
                    logger.error(
                        "capture_dispatch_lost republishing never-claimed v1 job job_id=%s generation=%s",
                        job.id, job.execution_generation,
                    )
            elif _hold_lost_dispatch(db, job, "v1_row_not_never_claimed"):
                acted += 1
            continue
        if _resolve_lost_legacy_dispatch(db, store, job, now):
            acted += 1
    return acted


def reconcile_lost_dispatched_capture_jobs(
    db: Session,
    store: CaptureObjectStore | None = None,
) -> int:
    """Run _reconcile_lost_dispatched_capture_jobs; a failure never blocks dispatch."""
    try:
        return _reconcile_lost_dispatched_capture_jobs(db, store)
    except Exception:  # noqa: BLE001 - the ordinary dispatch pass must still run
        db.rollback()
        logger.exception("capture_dispatch_lost reconcile pass failed; no action")
        return 0
