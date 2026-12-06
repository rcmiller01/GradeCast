"""A tester's problem report about one of their own comics (alpha plan M2.11).

"Report a problem" on each result, carrying the job id, and one support address. Done when a report
reaches the owner with enough to find the job.

- **What is kept.** The tester's words and the kind of problem, with the comic, its latest job, and
  what had become of that job when the report was sent. The server reads the job for itself; the page
  sends only the comic, so a report cannot be pointed at someone else's job. The row is removed with
  its account (``accounts.delete_account`` sweeps every table that carries ``user_id``).
- **How it reaches the owner.** Three ways, none of which needs the others: an operator-only list
  (``listing``, ``mark_read``); the watch's phone alert (``watch_reading``), which carries a count and
  no account or text; and one email to the support address when a real mail service is set
  (``email_owner``). An email that fails loses nothing: the report is still unread in the list.
- **The one support address** is ``SUPPORT_EMAIL``. Signed-in accounts are told it
  (``GET /account-settings/capabilities``); with none set the app shows no address.

``PROBLEM_REPORTS_PER_DAY`` (default 20) is how many one account may send in 24 hours.
Nothing here commits: the route does.
"""

from __future__ import annotations

import asyncio
import html
import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.db_models import CaptureSubmission, ProblemReport, User
from app.services import capture_identity, email_service
from app.services.capture_audit_queue import latest_job
from app.services.capture_intake import owned_submission
from app.services.capture_quality import read_failure

logger = logging.getLogger(__name__)

# The kinds a tester can choose. The web shows its own wording for each; these are the owner's.
LABELS = {
    "grade": "The grade looks wrong",
    "defects": "A defect was missed, or one was found that is not there",
    "comic": "It is the wrong comic, or the name is wrong",
    "stuck": "It is stuck, or it did not finish",
    "cost": "The cost on my own model key",
    "other": "Something else",
}
PAGE_STATES = ("uploading", "processing", "failed", "needs_audit", "needs_lock", "ready")
MAX_MESSAGE = 2000
MAIL_SERVICES = ("smtp", "sendgrid", "ses")      # "console" only writes to the log: nobody would read it
_ADDRESS = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_REFERENCE_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"      # none that read alike (I, L, O, 0, 1)


def _refusal(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def support_email() -> Optional[str]:
    """The one address testers are given, or None when none is set (or what is set is not an address)."""
    value = (os.getenv("SUPPORT_EMAIL") or "").strip()
    return value if _ADDRESS.fullmatch(value) else None


def per_day() -> int:
    try:
        return max(1, int(os.getenv("PROBLEM_REPORTS_PER_DAY", "") or 20))
    except ValueError:
        return 20


# --- a tester sends one ----------------------------------------------------------------------------

def file(db: Session, user_id: str, submission_id: str, *, category: str, message: str, client_report_id: str,
         page_state: Optional[str] = None, now: Optional[datetime] = None) -> ProblemReport:
    """Keep a report about the caller's own comic. A report already kept under this id is returned as it is."""
    owned_submission(db, user_id, submission_id)          # 404 for a comic that is not the caller's
    text = (message or "").strip()
    if category not in LABELS:
        raise _refusal(422, "category_unknown", "Choose what kind of problem this is from the list, then send it again.")
    if not text:
        raise _refusal(422, "message_required", "Write a few words about what went wrong, then send it again.")
    if len(text) > MAX_MESSAGE:
        raise _refusal(422, "message_too_long", f"That is longer than {MAX_MESSAGE:,} characters. Shorten it, then send it again.")
    already = db.query(ProblemReport).filter_by(user_id=user_id, client_report_id=client_report_id).first()
    if already is not None:
        return already
    now = now or datetime.now(timezone.utc)
    recent = db.query(func.count(ProblemReport.id)).filter(
        ProblemReport.user_id == user_id, ProblemReport.created_at >= now - timedelta(hours=24)).scalar() or 0
    if recent >= per_day():
        raise _refusal(429, "too_many_reports",
                       f"You have sent {recent} reports in the last 24 hours, which is the most we take. Try again later.")
    job = latest_job(db, user_id, submission_id)
    failure = read_failure(job.error_message) if job is not None and job.state in ("failed", "dead_letter") else None
    row = ProblemReport(
        reference=_new_reference(db), user_id=user_id, client_report_id=client_report_id, submission_id=submission_id,
        job_id=job.id if job is not None else None, job_state=job.state if job is not None else None,
        failure_code=failure.code if failure is not None else None,
        page_state=page_state if page_state in PAGE_STATES else None,
        category=category, message=text, created_at=now)
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError:      # the same report arrived twice at once: the other request kept it
        kept = db.query(ProblemReport).filter_by(user_id=user_id, client_report_id=client_report_id).first()
        if kept is None:
            raise
        return kept
    return row


def _new_reference(db: Session) -> str:
    for _ in range(6):
        reference = "PR-" + "".join(secrets.choice(_REFERENCE_LETTERS) for _ in range(8))
        if db.query(ProblemReport.id).filter_by(reference=reference).first() is None:
            return reference
    raise HTTPException(status_code=503, detail="A reference could not be made. Send the report again.")


def receipt(row: ProblemReport) -> dict:
    """What the tester is told: the reference to quote, and the support address if there is one."""
    return {"reference": row.reference, "received_at": _utc(row.created_at).isoformat(), "support_email": support_email()}


# --- the owner reads them --------------------------------------------------------------------------

def unread_count(db: Session) -> int:
    return int(db.query(func.count(ProblemReport.id)).filter(ProblemReport.read_at.is_(None)).scalar() or 0)


def _account_email(db: Session, user_id: str) -> Optional[str]:
    user = db.query(User).filter(User.sub == user_id).first()
    return user.email if user is not None else None


def _comic(db: Session, submission_id: str) -> Optional[str]:
    """The comic's name as its owner sees it, when the comic is still there and has one."""
    try:
        submission = db.get(CaptureSubmission, submission_id)
        return capture_identity.view(submission).get("name") if submission is not None else None
    except Exception:  # noqa: BLE001 - a name is a help, never a reason to hide the report
        return None


def _for_owner(db: Session, row: ProblemReport) -> dict:
    return {
        "id": row.id, "reference": row.reference, "created_at": _utc(row.created_at).isoformat(),
        "read_at": _utc(row.read_at).isoformat() if row.read_at else None,
        "emailed": row.emailed_at is not None,
        "category": row.category, "category_label": LABELS.get(row.category, row.category), "message": row.message,
        "account_email": _account_email(db, row.user_id), "user_id": row.user_id,
        "submission_id": row.submission_id, "job_id": row.job_id, "job_state": row.job_state,
        "failure_code": row.failure_code, "page_state": row.page_state, "comic": _comic(db, row.submission_id),
    }


def listing(db: Session, *, unread_only: bool = True, limit: int = 200) -> dict:
    """The reports, newest first, each with what is needed to find its job."""
    query = db.query(ProblemReport)
    if unread_only:
        query = query.filter(ProblemReport.read_at.is_(None))
    rows = query.order_by(ProblemReport.created_at.desc(), ProblemReport.id.desc()).limit(limit).all()
    return {"unread": unread_count(db), "reports": [_for_owner(db, row) for row in rows]}


def mark_read(db: Session, report_id: str, now: Optional[datetime] = None) -> dict:
    row = db.get(ProblemReport, report_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Report not found")
    if row.read_at is None:
        row.read_at = now or datetime.now(timezone.utc)
        db.flush()
    return _for_owner(db, row)


def watch_reading(db: Session, now: datetime) -> dict:
    """For the watch: how many are unread and how long the oldest has waited. No account, no text."""
    count, oldest = db.query(func.count(ProblemReport.id), func.min(ProblemReport.created_at)).filter(
        ProblemReport.read_at.is_(None)).one()
    hours = round((now - _utc(oldest)).total_seconds() / 3600.0, 1) if oldest else None
    return {"unread": int(count or 0), "oldest_hours": hours}


# --- the email ---------------------------------------------------------------------------------------

def _lines(db: Session, row: ProblemReport) -> list[tuple[str, str]]:
    state = row.job_state or "no job yet"
    return [
        ("Reference", row.reference),
        ("Kind", LABELS.get(row.category, row.category)),
        ("From", f"{_account_email(db, row.user_id) or 'address not found'} (account {row.user_id})"),
        ("Sent", _utc(row.created_at).strftime("%Y-%m-%d %H:%M UTC")),
        ("Comic", _comic(db, row.submission_id) or "not named"),
        ("Submission", row.submission_id),
        ("Job", row.job_id or "none yet"),
        ("Job state", f"{state} ({row.failure_code})" if row.failure_code else state),
        ("Their page showed", row.page_state or "not said"),
    ]


def email_owner(db: Session, row: ProblemReport, now: Optional[datetime] = None) -> bool:
    """Email one report to the support address: one try, after the report is safely kept. Never raises.

    Nothing is sent without both an address and a real mail service. The subject carries the
    reference only; the tester's words are in the body.
    """
    to = support_email()
    if to is None or row.emailed_at is not None or email_service.get_email_config()["backend"] not in MAIL_SERVICES:
        return False
    lines = _lines(db, row)
    text = "\n".join(f"{name}: {value}" for name, value in lines) + (
        f"\n\nWhat they wrote:\n{row.message}\n\nMark it read in Settings, under Problem reports.\n")
    table = "".join(f"<tr><th align=\"left\" style=\"padding-right:12px\">{html.escape(name)}</th><td>{html.escape(value)}</td></tr>"
                    for name, value in lines)
    body = (f"<table>{table}</table><p><strong>What they wrote:</strong></p>"
            f"<pre style=\"white-space:pre-wrap;font-family:inherit\">{html.escape(row.message)}</pre>"
            "<p>Mark it read in Settings, under Problem reports.</p>")
    try:
        sent = asyncio.run(email_service.send_email(to, f"GradeCast problem report {row.reference}", body, text))
    except Exception as exc:  # noqa: BLE001 - the class only: a mail error can name an address
        logger.warning("problem report %s was not emailed (%s)", row.reference, type(exc).__name__)
        return False
    if not sent:
        logger.warning("problem report %s was not emailed (the mail service refused it)", row.reference)
        return False
    row.emailed_at = now or datetime.now(timezone.utc)
    db.flush()
    return True
