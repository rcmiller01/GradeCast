"""Opt-in PostgreSQL execution fencing for new capture jobs.

This module intentionally has no replay operation.  A lease is recorded for
diagnostics only; expiry never proves a worker stopped after beginning paid
inference and therefore never grants another worker a claim.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import func, update
from sqlalchemy.orm import Session

from app.models.db_models import CaptureJob, CaptureSubmission


LEGACY_EXECUTION_PROTOCOL = "legacy_v0"
DURABLE_EXECUTION_PROTOCOL = "capture_execution_v1"
EXECUTION_QUEUED = "queued"
EXECUTION_RUNNING = "running"
EXECUTION_RESULT_READY = "result_ready"
EXECUTION_TERMINAL_FAILED = "terminal_failed"
DURABLE_RESULT_ABSENT = "absent"
DURABLE_RESULT_READY = "ready"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def durable_execution_enabled() -> bool:
    """Return true only for the explicit opt-in value; default is fail-closed."""
    return os.getenv("CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", "false").strip().lower() == "true"


def durable_execution_lease_seconds() -> int:
    return max(1, int(os.getenv("CAPTURE_DURABLE_EXECUTION_LEASE_SECONDS", "300")))


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class CaptureExecutionClaim:
    generation: int
    claim_token: str
    attempt_count: int


def protocol_for_new_capture_job() -> tuple[str, str, int, str]:
    """Return persisted protocol fields without changing legacy job creation."""
    if durable_execution_enabled():
        return (
            DURABLE_EXECUTION_PROTOCOL,
            EXECUTION_QUEUED,
            1,
            DURABLE_RESULT_ABSENT,
        )
    return (LEGACY_EXECUTION_PROTOCOL, "legacy", 0, DURABLE_RESULT_ABSENT)


def claim_capture_execution(
    db: Session,
    *,
    job_id: str,
    user_id: str,
    manifest_object_key: str,
    submission_id: str,
    generation: int,
    worker_id: str,
    now: datetime | None = None,
) -> CaptureExecutionClaim | None:
    """Atomically claim a new v1 generation before any materialization/call."""
    if not _positive_int(generation) or not all(
        isinstance(value, str) and value
        for value in (job_id, user_id, manifest_object_key, submission_id, worker_id)
    ):
        return None
    now = now or utcnow()
    token = str(uuid4())
    claimed = db.execute(
        update(CaptureJob)
        .where(
            CaptureJob.id == job_id,
            CaptureJob.user_id == user_id,
            CaptureJob.manifest_object_key == manifest_object_key,
            CaptureJob.submission_id == submission_id,
            CaptureJob.state == "queued",
            # Redis may deliver a valid Lua publication before the publisher's
            # final DB bookkeeping commit.  Its guard is already atomic; do
            # not ACK and lose that single delivery merely for this race.
            CaptureJob.dispatch_state.in_(("dispatching", "dispatched")),
            CaptureJob.execution_protocol == DURABLE_EXECUTION_PROTOCOL,
            CaptureJob.execution_generation == generation,
            CaptureJob.execution_state == EXECUTION_QUEUED,
            CaptureJob.durable_result_state == DURABLE_RESULT_ABSENT,
        )
        .values(
            state="running",
            execution_state=EXECUTION_RUNNING,
            execution_claim_token=token,
            execution_worker_id=worker_id[:160],
            execution_claimed_at=now,
            execution_lease_expires_at=now + timedelta(seconds=durable_execution_lease_seconds()),
            started_at=now,
            attempt_count=func.coalesce(CaptureJob.attempt_count, 0) + 1,
        )
        .execution_options(synchronize_session=False)
    ).rowcount
    if not claimed:
        return None
    attempt_count = db.query(CaptureJob.attempt_count).filter(CaptureJob.id == job_id).scalar()
    return CaptureExecutionClaim(
        generation=generation,
        claim_token=token,
        attempt_count=int(attempt_count or 0),
    )


def record_capture_result_ready(
    db: Session,
    *,
    job_id: str,
    generation: int,
    claim_token: str,
    result_key: str,
    result_sha256: str,
    result_byte_size: int,
    result_schema_version: str,
    now: datetime | None = None,
) -> bool:
    """Durably fence an immutable result before transport notification."""
    if not (
        _positive_int(generation)
        and isinstance(claim_token, str)
        and claim_token
        and isinstance(result_key, str)
        and result_key
        and isinstance(result_sha256, str)
        and _SHA256_RE.fullmatch(result_sha256)
        and _positive_int(result_byte_size)
        and isinstance(result_schema_version, str)
        and 0 < len(result_schema_version) <= 40
    ):
        return False
    now = now or utcnow()
    return bool(
        db.execute(
            update(CaptureJob)
            .where(
                CaptureJob.id == job_id,
                CaptureJob.state == "running",
                CaptureJob.execution_protocol == DURABLE_EXECUTION_PROTOCOL,
                CaptureJob.execution_generation == generation,
                CaptureJob.execution_state == EXECUTION_RUNNING,
                CaptureJob.execution_claim_token == claim_token,
                CaptureJob.durable_result_state == DURABLE_RESULT_ABSENT,
            )
            .values(
                execution_state=EXECUTION_RESULT_READY,
                durable_result_state=DURABLE_RESULT_READY,
                durable_result_generation=generation,
                durable_result_object_key=result_key,
                durable_result_sha256=result_sha256,
                durable_result_byte_size=result_byte_size,
                durable_result_schema_version=result_schema_version[:40],
                durable_result_recorded_at=now,
            )
            .execution_options(synchronize_session=False)
        ).rowcount
    )


def record_capture_terminal_failure(
    db: Session,
    *,
    job_id: str,
    generation: int,
    claim_token: str,
    error_class: str,
    failure_json: str = "",
    now: datetime | None = None,
) -> bool:
    """Fence one terminal v1 failure; a stale worker cannot fail a newer job."""
    if not (
        _positive_int(generation)
        and isinstance(claim_token, str)
        and claim_token
        and isinstance(error_class, str)
        and error_class
    ):
        return False
    # Parent-first matches the ingester lock order. The terminal update below
    # is still an exact job/protocol/generation/token CAS.
    job = db.query(CaptureJob).filter(CaptureJob.id == job_id).one_or_none()
    if job is None:
        return False
    now = now or utcnow()
    submission = db.query(CaptureSubmission).filter(
        CaptureSubmission.id == job.submission_id,
        CaptureSubmission.user_id == job.user_id,
    ).with_for_update().one()
    terminalized = db.execute(
        update(CaptureJob)
        .where(
            CaptureJob.id == job_id,
            CaptureJob.state == "running",
            CaptureJob.execution_protocol == DURABLE_EXECUTION_PROTOCOL,
            CaptureJob.execution_generation == generation,
            CaptureJob.execution_state == EXECUTION_RUNNING,
            CaptureJob.execution_claim_token == claim_token,
            CaptureJob.durable_result_state == DURABLE_RESULT_ABSENT,
        )
        .values(
            state="failed",
            execution_state=EXECUTION_TERMINAL_FAILED,
            terminal_failure_generation=generation,
            terminal_failure_at=now,
            error_class=error_class[:100],
            error_message=failure_json or json.dumps(
                {
                    "code": "processing_failed",
                    "message": "Grading could not finish. Your originals are saved.",
                    "retryable": False,
                },
                sort_keys=True,
            ),
            completed_at=now,
        )
        .execution_options(synchronize_session=False)
    ).rowcount
    if not terminalized:
        return False
    # The parent was locked before latest selection so a newer job cannot be
    # overwritten to failed by this older generation.
    latest = db.query(CaptureJob).filter(
        CaptureJob.submission_id == job.submission_id,
    ).order_by(CaptureJob.created_at.desc(), CaptureJob.id.desc()).first()
    if latest and latest.id == job.id:
        submission.state = "failed"
        submission.protected_at = None
        submission.updated_at = now
    return True


def capture_execution_protocol(db: Session, job_id: str) -> str | None:
    """Read only the protocol to prevent a v1 stream message downgrade."""
    return db.query(CaptureJob.execution_protocol).filter(CaptureJob.id == job_id).scalar()


def capture_execution_delivery_is_bound(
    db: Session,
    *,
    job_id: str,
    user_id: str,
    manifest_object_key: str,
    submission_id: str,
) -> bool:
    """Verify stream identity before ACKing a non-claiming v1 delivery."""
    return bool(
        db.query(CaptureJob.id).filter(
            CaptureJob.id == job_id,
            CaptureJob.user_id == user_id,
            CaptureJob.manifest_object_key == manifest_object_key,
            CaptureJob.submission_id == submission_id,
            CaptureJob.execution_protocol == DURABLE_EXECUTION_PROTOCOL,
        ).scalar()
    )


def _positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0
