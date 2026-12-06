"""Deletes reach the Mac capture replica: tombstones the replica applies and confirms.

The Mac replica (``scripts/sync_capture_archive.py``) pulls every captured book of one account
(``CAPTURE_SYNC_USER_ID``) and keeps it under ``<replica>/submissions/<submission id>/``. When the
node deletes a book (Delete forever, the 30-day purge, account deletion), ``record`` writes a
tombstone in the same transaction. The sync API serves the unconfirmed ones (``pending``); the
replica deletes its folder and posts a receipt (``confirm``). An unconfirmed tombstone is a copy
still on the Mac.

A tombstone is written for a book the replica may hold: one of the sync account's, or one with a
replication receipt (a copy the replica has confirmed, whoever the sync account is now).

The watch (``alpha_watch``) reads ``watch_reading`` and alerts when a tombstone has waited longer than
``WATCH_REPLICA_DELETION_HOURS`` (24 by default; Robert, 5 Dec 2026).
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Iterable, List, Tuple
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.db_models import CaptureReplicaDeletion, CaptureReplicationReceipt
from app.services.capture_intake import _opaque_user_key

REASONS = ("comic_deleted", "account_deleted")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def overdue_after_hours() -> float:
    """How long a deletion may wait for the replica before the watch alerts (Robert: a day)."""
    try:
        return float(os.getenv("WATCH_REPLICA_DELETION_HOURS", "24"))
    except ValueError:
        return 24.0


def record(db: Session, books: Iterable[Tuple[str, str]], reason: str) -> int:
    """Tombstones for the (owner, submission id) books the replica may hold. Call before the
    book's rows go: the replication receipts are part of what is checked. Returns how many."""
    if reason not in REASONS:
        raise ValueError(f"unknown replica deletion reason {reason!r}")
    books = {(str(owner), str(sid)) for owner, sid in books}
    if not books:
        return 0
    sids = sorted(sid for _, sid in books)
    sync_user = os.getenv("CAPTURE_SYNC_USER_ID", "")
    replicated = set(db.execute(select(CaptureReplicationReceipt.submission_id)
                                .where(CaptureReplicationReceipt.submission_id.in_(sids))).scalars())
    already = set(db.execute(select(CaptureReplicaDeletion.submission_id)
                             .where(CaptureReplicaDeletion.submission_id.in_(sids))).scalars())
    moment, added = _now(), 0
    for owner, sid in sorted(books):
        if sid in already or not (owner == sync_user or sid in replicated):
            continue
        db.add(CaptureReplicaDeletion(id=str(uuid4()), submission_id=sid, owner_key=_opaque_user_key(owner),
                                      reason=reason, deleted_at=moment))
        added += 1
    if added:
        db.flush()
    return added


def pending(db: Session, sync_user_id: str, limit: int) -> List[CaptureReplicaDeletion]:
    """The sync account's tombstones the replica has not confirmed, oldest first."""
    return list(db.execute(
        select(CaptureReplicaDeletion)
        .where(CaptureReplicaDeletion.owner_key == _opaque_user_key(sync_user_id),
               CaptureReplicaDeletion.confirmed_at.is_(None))
        .order_by(CaptureReplicaDeletion.deleted_at, CaptureReplicaDeletion.id)
        .limit(limit)
    ).scalars())


def confirm(db: Session, sync_user_id: str, deletion_id: str, replica_id: str, files_removed: int,
            verified_at: datetime) -> CaptureReplicaDeletion:
    """Record the replica's receipt. Repeating it is harmless; another replica id is refused."""
    expected_replica_id = os.getenv("CAPTURE_REPLICA_ID")
    if expected_replica_id and replica_id != expected_replica_id:
        raise HTTPException(status_code=403, detail="replica id is not authorized")
    row = db.execute(
        select(CaptureReplicaDeletion)
        .where(CaptureReplicaDeletion.id == deletion_id,
               CaptureReplicaDeletion.owner_key == _opaque_user_key(sync_user_id))
        .with_for_update()
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="replica deletion not found")
    if row.confirmed_at is not None:
        if row.replica_id != replica_id:
            raise HTTPException(status_code=409, detail="replica deletion already confirmed by another replica")
        return row
    row.replica_id, row.files_removed, row.confirmed_at = replica_id, files_removed, verified_at
    db.commit()
    return row


def watch_reading(db: Session, now: datetime) -> dict:
    """For the watch: deletions the replica has not confirmed, how many are overdue and the oldest
    one's age in hours. Every owner counts: a tombstone of a former sync account is never served and
    would wait for ever. No submission id, no account."""
    waiting = CaptureReplicaDeletion.confirmed_at.is_(None)
    count, oldest = db.execute(select(func.count(CaptureReplicaDeletion.id),
                                      func.min(CaptureReplicaDeletion.deleted_at)).where(waiting)).one()
    overdue = db.execute(select(func.count(CaptureReplicaDeletion.id)).where(
        waiting, CaptureReplicaDeletion.deleted_at < now - timedelta(hours=overdue_after_hours()))).scalar()
    return {"unconfirmed": int(count or 0), "overdue": int(overdue or 0),
            "oldest_hours": round((now - _utc(oldest)).total_seconds() / 3600.0, 1) if oldest else None}
