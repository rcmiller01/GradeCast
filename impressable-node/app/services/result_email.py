"""Tell a tester by email that an uploaded comic is ready for them, or could not be graded
(alpha plan M2.3).

A grade is locked from the tester's own audit, so what is ready when the worker finishes is the
comic, waiting for that audit. The email says so and links to the result page, which follows the
book from there. It never carries the worker's grade, a price, or what went wrong.

How it is sent:

- ``scripts/result_mailer.py`` runs ``run_once`` every few seconds in its own process. It reads
  finished jobs; it changes nothing but ``capture_result_emails``. The code that takes in a worker's
  result does not know it exists, so a fault here can lose an email and never a graded book.
- One row per job, claimed by inserting it (``job_id`` is unique), so two mailers send one email.
- Nothing goes out for ``RESULT_EMAIL_DELAY_SECONDS`` (120): a tester who is still at the page does
  not need mail. Once the tester has saved anything in the audit, or the book was tried again, no
  email is sent at all.
- A job that ended more than ``RESULT_EMAIL_MAX_AGE_HOURS`` (24) ago is never mailed, so switching
  the emails on does not mail the past.
- A send that fails is tried again after 2 and then 10 minutes, three tries in all. A send cut off
  part-way (the process died) is picked up after 10 minutes, which can in rare cases send twice.

Settings: ``RESULT_EMAIL_ENABLED`` (off unless ``true``), the mail settings of
``email_service`` and the web app's address (``APP_BASE_URL``, set from ``PUBLIC_WEB_APP_ORIGIN``).
Switched on without those it cannot work, and ``config_problem`` says why.
"""

from __future__ import annotations

import asyncio
import html
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import uuid4

from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.db_models import (
    CaptureAuditReview,
    CaptureJob,
    CaptureResultEmail,
    CaptureSubmission,
    User,
)
from app.services import capture_identity, email_service

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
RETRY_AFTER = {1: timedelta(minutes=2), 2: timedelta(minutes=10)}
STALE_SENDING = timedelta(minutes=10)      # a row left "sending" this long: its mailer died
OVERDUE = timedelta(minutes=15)            # past the delay by this much with no row: the mailer is not running
ENDED = ("complete", "failed", "dead_letter")
MAIL_SERVICES = ("smtp", "sendgrid", "ses")


# --- settings ---------------------------------------------------------------------------------------

def _on(name: str) -> bool:
    return (os.getenv(name) or "").strip().lower() in ("1", "true", "yes", "on")


def _number(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return default


def enabled() -> bool:
    return _on("RESULT_EMAIL_ENABLED")


def web_app_origin() -> str:
    return (os.getenv("APP_BASE_URL") or "").rstrip("/")


def config_problem() -> Optional[str]:
    """Why the emails cannot work as this process is set up, or None. Meant to be read when they are on."""
    if not web_app_origin():
        return ("the web app's address is not set (PUBLIC_WEB_APP_ORIGIN, which reaches the container as "
                "APP_BASE_URL), so the link in the email would point nowhere")
    backend = (os.getenv("EMAIL_BACKEND") or "console").strip().lower()
    if backend == "console":
        if not _on("RESULT_EMAIL_ALLOW_CONSOLE"):
            return ("EMAIL_BACKEND is 'console', which only writes emails to the log. Set a real mail service "
                    f"({', '.join(MAIL_SERVICES)}) and its credentials")
    elif backend not in MAIL_SERVICES:
        return f"EMAIL_BACKEND is '{backend}', which is not one of {', '.join(MAIL_SERVICES)}"
    if not (os.getenv("EMAIL_FROM_ADDRESS") or "").strip():
        return "EMAIL_FROM_ADDRESS is not set, so the email has no sender"
    return None


def available() -> bool:
    """True when this server sends these emails: switched on and able to work."""
    return enabled() and config_problem() is None


# --- the account's own switch -----------------------------------------------------------------------

def _account(db: Session, user_sub: str) -> Optional[User]:
    return db.query(User).filter(User.sub == user_sub).first()


def preference(db: Session, user_sub: str) -> Optional[dict]:
    """The caller's choice and whether this server sends the emails at all. None for an unknown account."""
    user = _account(db, user_sub)
    if user is None:
        return None
    return {"enabled": user.result_email_enabled is not False, "available": available()}


def set_preference(db: Session, user_sub: str, wanted: bool) -> bool:
    user = _account(db, user_sub)
    if user is None:
        return False
    user.result_email_enabled = bool(wanted)
    return True


def will_email(db: Session, user_sub: str) -> bool:
    """Whether a book this account is waiting for will be followed by an email."""
    if not available():
        return False
    user = _account(db, user_sub)
    return _account_refusal(user) is None


def _account_refusal(user: Optional[User]) -> Optional[str]:
    if user is None:
        return "no_account"
    if not user.enabled:
        return "account_off"
    if not user.email_verified:
        return "address_unconfirmed"
    if user.result_email_enabled is False:
        return "opted_out"
    return None


# --- the email --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Message:
    subject: str
    html: str
    text: str


def comic_name(submission: Optional[CaptureSubmission]) -> str:
    """"Tales of Suspense #39": as its owner corrected it, else as the cover was read, else empty.
    Neither is trusted as markup."""
    identity = capture_identity.effective(submission) if submission is not None else {}
    title = " ".join(str(identity.get("series_name") or "").split())[:120]
    issue = " ".join(str(identity.get("issue_number") or "").split())[:20]
    if not title:
        return ""
    return f"{title} #{issue}" if issue else title


def compose(kind: str, submission_id: str, name: str = "", origin: Optional[str] = None) -> Message:
    origin = origin if origin is not None else web_app_origin()
    link, settings = f"{origin}/results/{submission_id}", f"{origin}/settings"
    if kind == "ready":
        subject = "Your comic is ready to check"
        first = f"{name} has been read." if name else "The comic you uploaded has been read."
        second = "The next step is yours: check the damage GradeCast found, and you get your grade."
        action = "Open your comic"
    else:
        subject = "Your comic could not be graded"
        first = f"GradeCast could not grade {name}." if name else "GradeCast could not grade the comic you uploaded."
        second = "Open it to see what went wrong and what you can do next."
        action = "See what happened"
    footer = "You get this email because you uploaded a comic to GradeCast. To stop these emails, turn them off in Settings"
    text = f"{first}\n\n{second}\n\n{action}: {link}\n\n{footer}: {settings}\n"
    safe = html.escape
    body = f"""<!DOCTYPE html>
<html>
<head><meta name="color-scheme" content="light"><meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body style="margin: 0; background: #ffffff; font-family: Arial, Helvetica, sans-serif; color: #1f2933; line-height: 1.5;">
<div style="max-width: 560px; margin: 0 auto; padding: 24px 16px; background: #ffffff;">
<h1 style="font-size: 20px; margin: 0 0 16px 0;">{safe(subject)}</h1>
<p style="margin: 0 0 12px 0;">{safe(first)}</p>
<p style="margin: 0 0 20px 0;">{safe(second)}</p>
<p style="margin: 0 0 24px 0;"><a href="{safe(link, quote=True)}" style="display: inline-block; background: #1f2933; color: #ffffff; padding: 12px 20px; border-radius: 6px; text-decoration: none; font-weight: bold;">{safe(action)}</a></p>
<p style="margin: 0 0 24px 0; font-size: 13px; color: #52606d;">If the button does not work, open this address: {safe(link)}</p>
<p style="margin: 0; font-size: 12px; color: #7b8794;">{safe(footer)}: <a href="{safe(settings, quote=True)}" style="color: #52606d;">{safe(settings)}</a></p>
</div>
</body>
</html>
"""
    return Message(subject, body, text)


def _send(to_email: str, message: Message) -> Optional[str]:
    """Send now and wait. None when the mail service took it, else a word for why not (never the address)."""
    try:
        accepted = asyncio.run(email_service.send_email(to_email, message.subject, message.html, message.text))
    except Exception as exc:
        return type(exc).__name__[:40]
    return None if accepted else "not_accepted"


# --- one pass ---------------------------------------------------------------------------------------

def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _window(now: datetime, extra: timedelta = timedelta(0)):
    """Jobs that ended long enough ago to mail, and not so long ago that the mail would be stale."""
    oldest = now - timedelta(hours=_number("RESULT_EMAIL_MAX_AGE_HOURS", 24))
    newest = now - timedelta(seconds=_number("RESULT_EMAIL_DELAY_SECONDS", 120)) - extra
    return CaptureJob.state.in_(ENDED), CaptureJob.completed_at >= oldest, CaptureJob.completed_at <= newest


def _unmailed(db: Session, now: datetime, extra: timedelta = timedelta(0)):
    return db.query(CaptureJob.id).outerjoin(
        CaptureResultEmail, CaptureResultEmail.job_id == CaptureJob.id,
    ).filter(CaptureResultEmail.id.is_(None), *_window(now, extra))


def _why_not(db: Session, job: CaptureJob, user: Optional[User]) -> Optional[str]:
    latest = db.query(CaptureJob.id).filter(CaptureJob.submission_id == job.submission_id).order_by(
        CaptureJob.created_at.desc(), CaptureJob.id.desc()).first()
    if latest is None or latest[0] != job.id:
        return "superseded"                 # the book was tried again; that job speaks for it now
    refusal = _account_refusal(user)
    if refusal:
        return refusal
    if job.state == "complete":
        review = db.query(CaptureAuditReview.job_id).filter_by(
            user_id=job.user_id, submission_id=job.submission_id).first()
        if review is not None and review[0] == job.id:
            return "audit_started"          # the tester is already at it
    return None


def _take_new(db: Session, job: CaptureJob, kind: str, reason: Optional[str], now: datetime) -> Optional[str]:
    row_id = str(uuid4())                   # made here, so nothing is read back after the commit
    db.add(CaptureResultEmail(id=row_id, job_id=job.id, submission_id=job.submission_id, user_id=job.user_id,
                              kind=kind, state="skipped" if reason else "sending", reason=reason,
                              attempts=0 if reason else 1, created_at=now, updated_at=now))
    try:
        db.commit()
    except IntegrityError:                  # another mailer took this job between the read and the write
        db.rollback()
        return None
    return row_id


def _take_again(db: Session, row: CaptureResultEmail, reason: Optional[str], now: datetime) -> Optional[str]:
    row_id, was, tries = row.id, row.state, row.attempts
    taken = db.execute(
        update(CaptureResultEmail)
        .where(CaptureResultEmail.id == row_id, CaptureResultEmail.state == was, CaptureResultEmail.attempts == tries)
        .values(state="skipped" if reason else "sending", reason=reason,
                attempts=tries if reason else tries + 1, updated_at=now)
        .execution_options(synchronize_session=False)
    ).rowcount
    db.commit()
    return row_id if taken == 1 else None


def _handle(db: Session, job_id: str, row: Optional[CaptureResultEmail], now: datetime) -> Optional[str]:
    job = db.get(CaptureJob, job_id)
    if job is None:
        return None
    submission = db.get(CaptureSubmission, job.submission_id)
    user = _account(db, job.user_id)
    kind = "ready" if job.state == "complete" else "failed"
    reason = _why_not(db, job, user)
    # Everything the send needs is read before the claim is committed, so no query runs during the send.
    to_email = user.email if user is not None else ""
    message = None if reason else compose(kind, job.submission_id, comic_name(submission))
    row_id = _take_new(db, job, kind, reason, now) if row is None else _take_again(db, row, reason, now)
    if row_id is None:
        return None
    if reason:
        return "skipped"
    error = _send(to_email, message)
    db.execute(
        update(CaptureResultEmail).where(CaptureResultEmail.id == row_id)
        .values(state="failed" if error else "sent", reason=error, updated_at=now, sent_at=None if error else now)
        .execution_options(synchronize_session=False))
    db.commit()
    if error:
        logger.warning("result email not sent job=%s kind=%s why=%s", job_id, kind, error)
    return "failed" if error else "sent"


def _to_retry(db: Session, now: datetime) -> list:
    """Rows whose send failed and is due again, and rows left "sending" by a mailer that died."""
    due = []
    for row in db.query(CaptureResultEmail).filter(CaptureResultEmail.state.in_(("failed", "sending"))).all():
        age = now - _utc(row.updated_at)
        if row.state == "failed" and row.attempts < MAX_ATTEMPTS and age >= RETRY_AFTER.get(row.attempts, STALE_SENDING):
            due.append(row)
        elif row.state == "sending" and age >= STALE_SENDING:
            if row.attempts >= MAX_ATTEMPTS:        # its last try was cut off: give up, and let the watch count it
                row.state, row.reason, row.updated_at = "failed", "cut_off", now
            else:
                due.append(row)
    db.commit()
    return due


def run_once(session_factory, now: Optional[datetime] = None, limit: int = 25) -> dict:
    """One pass: mail what is due. Returns how many were sent, failed and skipped."""
    now = now or datetime.now(timezone.utc)
    counts = {"sent": 0, "failed": 0, "skipped": 0}
    with session_factory() as db:
        fresh = [(job_id, None) for (job_id,) in _unmailed(db, now).order_by(CaptureJob.completed_at).limit(limit).all()]
        again = [(row.job_id, row) for row in _to_retry(db, now)]
        for job_id, row in fresh + again:
            try:
                outcome = _handle(db, job_id, row, now)
            except Exception as exc:        # one bad row must not stop the rest; it is tried on the next pass
                db.rollback()
                logger.warning("result email pass failed for job=%s: %s", job_id, type(exc).__name__)
                continue
            if outcome:
                counts[outcome] += 1
    return counts


# --- reading how it is going ------------------------------------------------------------------------

def watch_reading(db: Session, now: Optional[datetime] = None) -> dict:
    """For the watch: counts only. ``overdue`` is finished books still without any email row well past
    the delay, which means no mailer is running."""
    now = now or datetime.now(timezone.utc)
    gave_up = db.query(func.count(CaptureResultEmail.id)).filter(
        CaptureResultEmail.state == "failed", CaptureResultEmail.attempts >= MAX_ATTEMPTS,
        CaptureResultEmail.updated_at >= now - timedelta(hours=24)).scalar() or 0
    return {"enabled": enabled(), "overdue": _unmailed(db, now, OVERDUE).count(), "gave_up_24h": int(gave_up)}


def status(db: Session, now: Optional[datetime] = None, days: int = 7) -> dict:
    """For the operator: what became of the emails of the last ``days`` days. No account, no address."""
    now = now or datetime.now(timezone.utc)
    rows = db.query(CaptureResultEmail.kind, CaptureResultEmail.state, CaptureResultEmail.reason,
                    func.count(CaptureResultEmail.id)).filter(
        CaptureResultEmail.created_at >= now - timedelta(days=days),
    ).group_by(CaptureResultEmail.kind, CaptureResultEmail.state, CaptureResultEmail.reason).all()
    return {
        "enabled": enabled(),
        "problem": config_problem() if enabled() else None,
        "days": days,
        "rows": sorted(({"kind": kind, "state": state, "reason": reason, "count": int(count)}
                        for kind, state, reason, count in rows),
                       key=lambda item: (item["kind"], item["state"], item["reason"] or "")),
        **{key: value for key, value in watch_reading(db, now).items() if key != "enabled"},
    }
