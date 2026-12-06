"""The watch (alpha plan M1.8): a few readings of the running service, and a phone alert when one is wrong.

It answers the plan's "alerts for worker down, oldest queued job, spend and disk", plus a failed
backup, which the plan's stop rule names ("pause if a backup fails twice running").

- ``readings(db)``: the job queue in the database and in Redis, today's hosted jobs against the daily
  cap, jobs that died in the last day, free disk space, what the nightly backup reported about
  itself (``backup_runs``, written by ``scripts/record_backup.py``), and deleted books whose copy on
  the Mac replica is not yet confirmed gone (``capture_replica_deletions``).
- ``findings(readings)``: the short list of things that need attention.
- ``run_once(session_factory)``: compares the findings with what was said before (``watch_alerts``) and
  sends an alert when a problem starts, a reminder every ``WATCH_REPEAT_HOURS`` while it lasts, and one
  message when it clears.

Alerts go to the owner's phone through ntfy (Robert, 10 Nov 2026): set ``NTFY_TOPIC`` to a private,
hard-to-guess topic name, and optionally ``NTFY_SERVER`` and ``NTFY_TOKEN``. Anyone who knows a topic
name on the public server can read it, so an alert carries counts and times only, never an account
or an email address. With no topic set, nothing is sent and the watch still records what it found.

Run it with ``python scripts/alpha_watch.py --loop`` (the ``watch`` service in
``compose.control-plane.yml``), or read it at ``GET /admin/watch``. It changes nothing but its own
``watch_alerts`` rows: stopping intake stays the owner's decision (``scripts/intake.py``).
"""
import logging
import os
import shutil
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.db_models import BackupRun, CaptureJob, WatchAlert
from app.services import (capture_replica_deletions, hosted_limits, intake_switch, job_store, problem_reports,
                          result_email)

logger = logging.getLogger(__name__)


@dataclass
class Finding:
    key: str
    title: str
    detail: str
    urgent: bool = False


def _number(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


# --- readings -------------------------------------------------------------------------------------

def queue_state() -> dict:
    """Is Redis reachable, and how long since the grading worker last touched the job queue?

    A live worker touches it every few seconds: it asks for work when idle and refreshes its claim on
    the job it is grading. ``worker_silent_seconds`` is None when no worker has ever been seen.
    """
    try:
        redis = job_store._get_redis()
        if not redis or not redis.ping():
            return {"redis_ok": False, "worker_silent_seconds": None}
        stream, group = job_store.CAPTURE_STREAM_KEY, job_store.CAPTURE_GROUP
        if not redis.exists(stream):
            return {"redis_ok": True, "worker_silent_seconds": None}
        silent = [float(consumer.get("idle", 0)) for consumer in redis.xinfo_consumers(stream, group)]
        silent += [float(entry.get("time_since_delivered", 0))
                   for entry in redis.xpending_range(stream, group, min="-", max="+", count=20)]
        return {"redis_ok": True, "worker_silent_seconds": min(silent) / 1000.0 if silent else None}
    except Exception as exc:
        logger.warning("The job queue could not be read: %s", type(exc).__name__)
        return {"redis_ok": False, "worker_silent_seconds": None}


def _disks() -> list:
    found = []
    for raw in (os.getenv("WATCH_DISK_PATHS") or "").split(","):
        path = raw.strip()
        if not path:
            continue
        try:
            usage = shutil.disk_usage(path)
            found.append({"path": path, "free_gb": round(usage.free / 1e9, 1),
                          "free_percent": round(100.0 * usage.free / usage.total, 1)})
        except OSError:
            found.append({"path": path, "free_gb": None, "free_percent": None})
    return found


def record_backup(db: Session, ok: bool, *, offsite: bool = False, size_bytes: Optional[int] = None,
                  free_gb: Optional[float] = None, detail: Optional[str] = None) -> None:
    """The nightly backup reports one run (scripts/record_backup.py). The caller commits."""
    db.add(BackupRun(finished_at=datetime.now(timezone.utc), ok=bool(ok), offsite=bool(offsite),
                     size_bytes=size_bytes, free_gb=free_gb, detail=(detail or "").strip()[:300] or None))


def _backup(db: Session, now: datetime) -> dict:
    """What the nightly backup has reported: the age of the last good one that left the house, how many
    failed in a row, and the space left where backups are kept. ``configured`` is False until the
    first report."""
    runs = db.query(BackupRun).order_by(BackupRun.id.desc()).limit(30).all()
    if not runs:
        return {"configured": False}
    failures = 0
    for run in runs:
        if run.ok:
            break
        failures += 1
    good = next((run for run in runs if run.ok and run.offsite), None)
    return {"configured": True, "last_ok": bool(runs[0].ok), "consecutive_failures": failures,
            "age_hours": round((now - _utc(good.finished_at)).total_seconds() / 3600.0, 1) if good else None,
            "free_gb": runs[0].free_gb}


def readings(db: Session) -> dict:
    now = datetime.now(timezone.utc)
    queued, oldest = db.query(func.count(CaptureJob.id), func.min(CaptureJob.queued_at)).filter(
        CaptureJob.state.in_(hosted_limits.IN_PROGRESS_STATES)).one()
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    hosted_today = db.query(func.count(CaptureJob.id)).filter(
        CaptureJob.billing_mode == hosted_limits.HOSTED, CaptureJob.created_at >= midnight).scalar() or 0
    dead = db.query(func.count(CaptureJob.id)).filter(
        CaptureJob.state == "dead_letter", CaptureJob.completed_at >= now - timedelta(hours=24)).scalar() or 0
    return {
        **queue_state(),
        "queued_jobs": int(queued or 0),
        "oldest_queued_minutes": round((now - _utc(oldest)).total_seconds() / 60.0, 1) if oldest else None,
        "hosted_jobs_today": int(hosted_today),
        "daily_job_cap": hosted_limits.daily_job_cap(),
        "dead_letter_jobs_24h": int(dead),
        "intake_paused": intake_switch.is_paused(db),
        "disks": _disks(),
        "backup": _backup(db, now),
        "result_emails": result_email.watch_reading(db, now),
        "problem_reports": problem_reports.watch_reading(db, now),
        "replica_deletions": capture_replica_deletions.watch_reading(db, now),
    }


# --- what needs attention -------------------------------------------------------------------------

def findings(reading: dict) -> list:
    found = []
    add = lambda key, title, detail, urgent=False: found.append(Finding(key, title, detail, urgent))
    silent, queued = reading.get("worker_silent_seconds"), reading.get("queued_jobs") or 0
    if not reading.get("redis_ok"):
        add("queue_unreachable", "Job queue unreachable", "The watch cannot reach Redis, so no book can be handed to the worker.", True)
    elif silent is not None and silent > _number("WATCH_WORKER_SILENT_SECONDS", 300):
        add("worker_down", "Grading worker is down",
            f"The worker has not touched the job queue for {int(silent // 60)} minutes. {queued} book(s) waiting.", True)
    elif silent is None and queued:
        add("worker_down", "Grading worker is down", f"No worker has been seen and {queued} book(s) are waiting.", True)

    waited = reading.get("oldest_queued_minutes")
    if waited is not None and waited > _number("WATCH_QUEUED_MINUTES", 45):
        add("job_waiting", "A book has waited too long", f"The oldest book in the queue has waited {int(waited)} minutes. {queued} in the queue.")

    cap, today = reading.get("daily_job_cap") or 0, reading.get("hosted_jobs_today") or 0
    if cap > 0 and today >= cap:
        add("daily_cap_reached", "Daily cap reached", f"Testers started {today} of {cap} jobs today. New ones are refused until 00:00 UTC.")
    elif cap > 0 and today >= cap * _number("WATCH_CAP_WARN_PERCENT", 80) / 100.0:
        add("daily_cap_near", "Daily cap nearly used", f"Testers started {today} of {cap} jobs today.")

    dead = reading.get("dead_letter_jobs_24h") or 0
    if dead >= _number("WATCH_DEAD_LETTER_JOBS", 3):
        add("jobs_failing", "Jobs are failing", f"{dead} grading jobs gave up in the last 24 hours.")

    low = [disk for disk in reading.get("disks") or [] if disk.get("free_percent") is None
           or disk["free_percent"] < _number("WATCH_DISK_MIN_FREE_PERCENT", 10)
           or disk["free_gb"] < _number("WATCH_DISK_MIN_FREE_GB", 20)]
    if low:
        add("disk_low", "Disk space is low", "; ".join(
            f"{disk['path']}: " + ("cannot be read" if disk.get("free_gb") is None else f"{disk['free_gb']} GB free ({disk['free_percent']}%)")
            for disk in low))

    mail = reading.get("result_emails") or {}
    if mail.get("enabled") and (mail.get("overdue") or 0) > 0:
        add("result_emails_stalled", "Ready emails are not going out",
            f"{mail['overdue']} finished book(s) have had no email for more than 15 minutes. Is the mailer running?")
    elif mail.get("enabled") and (mail.get("gave_up_24h") or 0) >= _number("WATCH_RESULT_EMAIL_FAILURES", 2):
        add("result_emails_failing", "Ready emails are failing",
            f"{mail['gave_up_24h']} emails were given up after three tries in the last 24 hours. Check the mail service.")

    reports = reading.get("problem_reports") or {}
    if (reports.get("unread") or 0) > 0:
        # A count and a wait only: whose it is and what it says stay off the phone (alpha M2.11).
        waited = f", the oldest for {int(reports['oldest_hours'])} hour(s)" if reports.get("oldest_hours") else ""
        add("problem_reports_unread", "A tester reported a problem",
            f"{reports['unread']} problem report(s) waiting to be read{waited}. Read them in Settings, under Problem reports.")

    deletions = reading.get("replica_deletions") or {}
    if (deletions.get("overdue") or 0) > 0:
        # Counts and an age only: which book and whose stay off the phone.
        add("replica_deletions_stalled", "Deleted books are still on the Mac",
            f"{deletions['overdue']} deleted book(s) have waited more than "
            f"{int(capture_replica_deletions.overdue_after_hours())} hours for the Mac replica to remove its copy, "
            f"the oldest for {int(deletions['oldest_hours'] or 0)} hours. Is the capture sync running on the Mac?")

    backup = reading.get("backup") or {"configured": False}
    if backup.get("free_gb") is not None and backup["free_gb"] < _number("WATCH_DISK_MIN_FREE_GB", 20) and not low:
        add("disk_low", "Disk space is low", f"The backup disk has {backup['free_gb']} GB free.")
    if not backup.get("configured"):
        add("backup_not_set_up", "Backups are not set up", "No backup has ever reported a run, so nothing is protecting the data.")
    elif (backup.get("consecutive_failures") or 0) >= 2:
        add("backup_failing", "Backup failed twice running",
            f"The last {backup['consecutive_failures']} backups failed. The stop rule says to pause the alpha.", True)
    elif backup.get("age_hours") is None or backup["age_hours"] > _number("WATCH_BACKUP_MAX_AGE_HOURS", 36) or not backup.get("last_ok"):
        age = ("No backup has left the house yet" if backup.get("age_hours") is None
               else f"The last good off-site backup is {backup['age_hours']} hours old")
        add("backup_stale", "No good backup lately", age + ("" if backup.get("last_ok") else ", and the last run failed") + ".")
    return found


# --- telling the owner ----------------------------------------------------------------------------

def notify(title: str, message: str, urgent: bool = False) -> bool:
    """Send one push through ntfy. False when no topic is set or the send failed."""
    topic = (os.getenv("NTFY_TOPIC") or "").strip()
    if not topic:
        return False
    server = (os.getenv("NTFY_SERVER") or "https://ntfy.sh").rstrip("/")
    request = urllib.request.Request(f"{server}/{topic}", data=message.encode("utf-8"), method="POST")
    request.add_header("Title", title)
    request.add_header("Priority", "high" if urgent else "default")
    request.add_header("Tags", "rotating_light" if urgent else "warning")
    if os.getenv("NTFY_TOKEN"):
        request.add_header("Authorization", f"Bearer {os.environ['NTFY_TOKEN']}")
    try:
        with urllib.request.urlopen(request, timeout=10) as reply:
            return 200 <= reply.status < 300
    except Exception as exc:
        logger.warning("The alert was not sent: %s", type(exc).__name__)
        return False


def run_once(session_factory, now: Optional[datetime] = None) -> list:
    """One check. Returns the findings; sends only what is new, due for a reminder, or just cleared."""
    now = now or datetime.now(timezone.utc)
    repeat = timedelta(hours=_number("WATCH_REPEAT_HOURS", 6))
    with session_factory() as db:
        found = findings(readings(db))
        current = {finding.key: finding for finding in found}
        rows = {row.key: row for row in db.query(WatchAlert).all()}
        for key, finding in current.items():
            row = rows.get(key)
            if row is None:
                row = WatchAlert(key=key, active=False)
                db.add(row)
            if not row.active:
                row.active, row.since, row.last_sent_at = True, now, now
                notify(finding.title, finding.detail, finding.urgent)
            elif row.last_sent_at is None or now - _utc(row.last_sent_at) >= repeat:
                row.last_sent_at = now
                hours = int((now - _utc(row.since or now)).total_seconds() // 3600)
                notify(f"Still: {finding.title}", f"{finding.detail} Going on for {hours} hours.", finding.urgent)
            row.detail = f"{finding.title}: {finding.detail}"
        for key, row in rows.items():
            if row.active and key not in current:
                row.active = False
                notify(f"Cleared: {(row.detail or key).split(':')[0]}", "This is no longer a problem.")
        db.commit()
    return found


def snapshot(db: Session) -> dict:
    """For GET /admin/watch: the readings and the findings, with nothing sent."""
    reading = readings(db)
    return {"readings": reading, "findings": [asdict(finding) for finding in findings(reading)]}
