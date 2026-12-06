"""Hosted-book admission and counting: who pays for a capture job, and the limits (alpha plan M1.3).

Every new capture job (a submit, a retry, a retake) is admitted here before its manifest is
written, and the decision is stored on the job as ``billing_mode``. A delivered result is counted
here, inside the transaction that marks the job complete.

In strict mode (beta and production):

- An operator's job is ``operator``: never counted, never limited.
- While the stop switch is on (``intake_switch``, M1.8) an ordinary account's job is refused outright.
- An ordinary account's job is ``hosted`` (our model key) when all three hold, else it is refused:
    1. the account has fewer than ``HOSTED_MAX_IN_FLIGHT_JOBS`` jobs queued or running (default 2:
       one running and one queued);
    2. the account has an included book that no job in progress is already holding;
    3. ordinary accounts together have started fewer than ``HOSTED_DAILY_JOB_CAP`` hosted jobs
       since 00:00 UTC (default 10, Robert's number for the alpha, 10 Nov 2026; 0 stops hosted
       grading for everyone but operators).
- One book is counted when a hosted job delivers a usable result, once per submission. A failed
  job, a retry or retake of the same book, and a result graded without the language models
  (``degraded_no_vlm``) cost nothing.

Outside strict mode nothing is metered and ``billing_mode`` stays NULL.

An account with no included books left runs its next job on its own model key, if it has stored
one that can be used (``own_key``, plan M2.10): the job is ``own_key``, is never counted, and is
outside the daily cap, which is a cap on OUR key. The two-jobs-at-a-time limit still holds. With no
usable key the account is refused and told what to do. It must never fall through to our key.

Every number is read from ``capture_jobs`` and ``hosted_book_ledger``; nothing is kept in memory
or in Redis, so a restart changes nothing. On PostgreSQL one advisory lock, held to the end of the
admitting transaction, makes admissions take turns, so two requests arriving together are both
counted. SQLite (tests) has a single writer already.
"""
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from app.core.auth_policy import auth_strict_enabled
from app.core.route_policy import operator_ids
from app.models.db_models import CaptureJob, HostedBookLedger
from app.services import entitlements, intake_switch, own_key

HOSTED = "hosted"
OPERATOR = "operator"
OWN_KEY = own_key.OWN_KEY
IN_PROGRESS_STATES = ("queued", "running")
DELIVERED_REASON = "delivered"
UNCOUNTED_RESULT_STATUSES = frozenset({"degraded_no_vlm"})
_ADMISSION_LOCK_KEY = 0x484F53544C494D54  # "HOSTLIMT"; one lock for every hosted admission
_SAVED = "Your photos are saved."


def _setting(name: str, default: int, minimum: int) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except ValueError:
        return default


def max_jobs_in_progress() -> int:
    return _setting("HOSTED_MAX_IN_FLIGHT_JOBS", 2, 1)


def daily_job_cap() -> int:
    return _setting("HOSTED_DAILY_JOB_CAP", 10, 0)


def _refusal(status: int, code: str, message: str, headers: Optional[dict] = None, **facts) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **facts}, headers=headers)


def _take_turns(db: Session) -> None:
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _ADMISSION_LOCK_KEY})


def admit(db: Session, user_id: str) -> Optional[str]:
    """The ``billing_mode`` for a job about to be created for ``user_id``, or a refusal.

    Call it after every check that can still reject the request and before the manifest is written.
    The caller must create the job in this same transaction: the admission lock is released by its
    commit, and the next admission then sees the job.
    """
    if not auth_strict_enabled():
        return None
    if user_id in operator_ids():
        return OPERATOR
    intake_switch.refuse_if_paused(db)       # the stop switch: testers only, read from the database each time
    entitlements.ensure_account(db, user_id)
    _take_turns(db)

    # Jobs in progress are read before the ledger on purpose. A result that lands between the two
    # reads moves a job out of "in progress" and adds its consumption in one commit; in this order
    # that can only make this request see one book too few, never one too many.
    in_progress = dict(
        db.query(CaptureJob.billing_mode, func.count(CaptureJob.id))
        .filter(CaptureJob.user_id == user_id, CaptureJob.state.in_(IN_PROGRESS_STATES))
        .group_by(CaptureJob.billing_mode).all())
    jobs_in_progress = sum(in_progress.values())
    limit = max_jobs_in_progress()
    if jobs_in_progress >= limit:
        raise _refusal(
            429, "job_limit_reached",
            f"You already have {jobs_in_progress} books being graded, which is the limit. "
            f"Send this one when one of them finishes. {_SAVED}",
            jobs_in_progress=jobs_in_progress, job_limit=limit)

    books = entitlements.hosted_books(db, user_id)
    held = int(in_progress.get(HOSTED, 0))
    if books["remaining"] <= 0:
        return own_key.admission(db, user_id, books)       # their key, or a refusal that says why
    if books["remaining"] - held <= 0:
        raise _refusal(
            429, "hosted_books_in_progress",
            f"Your remaining included books are held by books already being graded. "
            f"Send this one when one of them finishes. {_SAVED}",
            hosted_books=books, jobs_in_progress=jobs_in_progress)

    now = datetime.now(timezone.utc)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    started_today = db.query(func.count(CaptureJob.id)).filter(
        CaptureJob.billing_mode == HOSTED, CaptureJob.created_at >= midnight).scalar() or 0
    if started_today >= daily_job_cap():
        wait = max(1, int((midnight + timedelta(days=1) - now).total_seconds()))
        raise _refusal(
            429, "hosted_daily_cap_reached",
            f"Hosted grading has reached today's limit for all accounts. Send this book again after "
            f"00:00 UTC. {_SAVED}",
            headers={"Retry-After": str(wait)}, retry_after_seconds=wait)
    return HOSTED


def count_delivered_book(db: Session, job: CaptureJob, result) -> bool:
    """Count one included book for a hosted job that has just delivered. True when a row is added.

    Called by the result ingester inside the transaction that marks the job complete, with the
    submission row locked, so the same result arriving twice finds the row already there. A book is
    charged once per submission; the partial unique index is the backstop.
    """
    if job.billing_mode != HOSTED:
        return False
    if getattr(result, "grade_confidence_status", None) in UNCOUNTED_RESULT_STATUSES:
        return False
    already = db.query(HostedBookLedger.id).filter(
        HostedBookLedger.kind == "consume", HostedBookLedger.submission_id == job.submission_id).first()
    if already is not None:
        return False
    db.add(HostedBookLedger(user_id=job.user_id, kind="consume", books=1, job_id=job.id,
                            submission_id=job.submission_id, reason=DELIVERED_REASON,
                            created_at=datetime.now(timezone.utc)))
    return True
