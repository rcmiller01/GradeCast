"""The stop switch (alpha plan M1.8): one flip stops new grading jobs for testers, at once.

While it is on, an ordinary account's submit, retry and retake are refused at admission
(``hosted_limits.admit``), before anything is written. The owner's own account keeps working
(Robert, 10 Nov 2026). Uploads, reads, reviews and the collection are not affected: photos stay saved
and the same request goes through once the switch is off.

The state is one row in ``service_switches`` and is read on every admission, so a flip needs no
redeploy and holds across restarts. Flip it with ``POST /admin/intake/pause`` and ``/resume``, or
``python scripts/intake.py pause --reason "..."`` where the API runs.
"""
from datetime import datetime, timezone
from typing import Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.db_models import ServiceSwitch

INTAKE_PAUSED = "intake_paused"


def _row(db: Session) -> Optional[ServiceSwitch]:
    return db.get(ServiceSwitch, INTAKE_PAUSED)


def is_paused(db: Session) -> bool:
    row = _row(db)
    return bool(row and row.is_on)


def status(db: Session) -> dict:
    row = _row(db)
    changed = row.changed_at if row else None
    if changed is not None and changed.tzinfo is None:
        changed = changed.replace(tzinfo=timezone.utc)
    return {"paused": bool(row and row.is_on), "reason": row.reason if row and row.is_on else None,
            "changed_by": row.changed_by if row else None, "changed_at": changed.isoformat() if changed else None}


def set_paused(db: Session, paused: bool, reason: Optional[str], changed_by: str) -> None:
    """Flip the switch. The caller commits."""
    row = _row(db)
    if row is None:
        row = ServiceSwitch(name=INTAKE_PAUSED)
        db.add(row)
    row.is_on = bool(paused)
    row.reason = (reason or "").strip()[:200] or None
    row.changed_by = changed_by
    row.changed_at = datetime.now(timezone.utc)
    db.flush()


def refuse_if_paused(db: Session) -> None:
    """Called for an ordinary account at admission. Raises 503 while the switch is on."""
    if is_paused(db):
        raise HTTPException(status_code=503, detail={
            "code": INTAKE_PAUSED,
            "message": "Grading is paused for the moment. Your photos are saved; send this book again later."})
