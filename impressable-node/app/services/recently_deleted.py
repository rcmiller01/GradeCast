"""Recently deleted: 30-day soft delete for collection items.

A delete sets ``Collection.deleted_at``. The row keeps its scans, price history and
cover images until the comic is restored, deleted forever, or purged 30 days after the
delete. The session read filter in ``app/core/database.py`` hides these rows from every
ORM read; this module is the only code that opts back in (``include_deleted=True``).

Spec: DESIGN.md, Components, "Recently deleted"
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any, Dict, Iterable, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, or_, select, tuple_

from app.core.database import get_db_session
from app.models import db_models
from app.services import capture_replica_deletions
from app.models.db_models import (
    CaptureArtifact, CaptureAsset, CaptureJob, CaptureSubmission, Collection, CollectionEvent, MarketValueMatch,
    MarketValueReading,
)

logger = logging.getLogger(__name__)

RETENTION_DAYS = 30
PURGE_JOB_ID = "recently_deleted_purge"
EXPIRING_SOON_DAYS = 3
_PURGE_BATCH = 500


# ------------------------------------------------------------------ time rules


def node_timezone() -> tzinfo:
    """The node's time zone: NODE_TIMEZONE, else the system zone, else UTC."""
    name = os.getenv("NODE_TIMEZONE", "").strip()
    if not name:
        try:
            link = os.path.realpath("/etc/localtime")
            marker = "zoneinfo/"
            if marker in link:
                name = link.split(marker, 1)[1]
        except OSError:
            name = ""
    try:
        return ZoneInfo(name or "UTC")
    except Exception:  # unknown zone name: fall back rather than fail the purge
        logger.warning("Unknown node time zone %r; using UTC", name)
        return ZoneInfo("UTC")


def _aware(value: datetime) -> datetime:
    """SQLite returns naive datetimes; the column is timezone-aware UTC everywhere else."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def expires_at(deleted_at: datetime) -> datetime:
    return _aware(deleted_at) + timedelta(days=RETENTION_DAYS)


def days_left(deleted_at: datetime, now: datetime, tz: Optional[tzinfo] = None) -> int:
    """Calendar days from today to the expiry date, in the node's time zone (never below 0).

    0 means "Expires today": the comic is removed by the first 03:00 purge after its exact
    expiry moment, never earlier.
    """
    zone = tz or node_timezone()
    expiry_day = expires_at(deleted_at).astimezone(zone).date()
    today = _aware(now).astimezone(zone).date()
    return max(0, (expiry_day - today).days)


def is_expiring_soon(days: int) -> bool:
    return days <= EXPIRING_SOON_DAYS


def expiry_label(days: int) -> str:
    """Words, not colour alone: the UI shows this text and adds the warning colour on top."""
    if days <= 0:
        return "Expires today"
    if days == 1:
        return "Expires tomorrow"
    if days <= EXPIRING_SOON_DAYS:
        return f"Expires in {days} days"
    return f"{days} days left"


# ----------------------------------------------------------- possible duplicates


def _clean(expr):
    """Trimmed text, with blank turned into NULL so it can never match."""
    return func.nullif(func.trim(expr), "")


def cert_key_expr():
    """SQL for a comic's slab cert number, lower-cased, wherever it was stored.

    The ``certification_number`` column comes first, then the owned-details keys
    ``cert_no`` and ``slab_cert_number`` in ``state_details``.
    """
    return func.lower(func.coalesce(
        _clean(Collection.certification_number),
        _clean(Collection.state_details["cert_no"].as_string()),
        _clean(Collection.state_details["slab_cert_number"].as_string()),
    ))


def duplicate_ids(db, user_id: str) -> set:
    """Ids of live comics that share a cert number with another live comic of the same owner.

    Computed when read, so the tag appears on both rows and clears as soon as one goes away.
    A comic in Recently deleted is hidden by the read filter and so never counts.
    """
    key = cert_key_expr()
    shared = (
        select(key.label("k")).where(Collection.user_id == user_id, key.is_not(None))
        .group_by(key).having(func.count() > 1).subquery()
    )
    rows = db.execute(
        select(Collection.id).where(Collection.user_id == user_id, key.in_(select(shared.c.k)))
    ).scalars().all()
    return set(rows)


def user_duplicate_ids(user_id: str) -> set:
    with get_db_session() as db:
        return duplicate_ids(db, user_id)


# --------------------------------------------------------------- activity log


def _log(db, user_id: str, event: str, item_id: Optional[str] = None,
         detail: Optional[Dict[str, Any]] = None, at: Optional[datetime] = None) -> None:
    db.add(CollectionEvent(user_id=user_id, item_id=item_id, event=event, detail=detail,
                           at=at or _now()))


def _deleted_rows(db, user_id: str):
    return select(Collection).where(
        Collection.user_id == user_id, Collection.deleted_at.is_not(None)
    ).execution_options(include_deleted=True)


# -------------------------------------------------------------- state changes


def soft_delete(user_id: str, ids: Iterable[str], now: Optional[datetime] = None) -> List[str]:
    """Move live comics into Recently deleted. Returns the ids that changed."""
    stamp = now or _now()
    wanted = [str(i) for i in ids]
    if not wanted:
        return []
    with get_db_session() as db:
        rows = db.execute(
            select(Collection).where(Collection.user_id == user_id, Collection.id.in_(wanted))
        ).scalars().all()  # the read filter already excludes rows that are deleted
        for row in rows:
            row.deleted_at = stamp
            _log(db, user_id, "deleted", row.id, {"expires_at": expires_at(stamp).isoformat()}, stamp)
        return [row.id for row in rows]


def restore(user_id: str, ids: Iterable[str]) -> Dict[str, Dict[str, bool]]:
    """Bring comics back with all their data and their original Added date."""
    wanted = [str(i) for i in ids]
    results: Dict[str, Dict[str, bool]] = {
        i: {"restored": False, "possible_duplicate": False} for i in wanted
    }
    if not wanted:
        return results
    with get_db_session() as db:
        rows = db.execute(
            _deleted_rows(db, user_id).where(Collection.id.in_(wanted))
        ).scalars().all()
        for row in rows:
            key = db.execute(
                select(cert_key_expr()).where(Collection.id == row.id).execution_options(include_deleted=True)
            ).scalar_one_or_none()
            duplicate = bool(key) and db.execute(  # live rows only: the read filter applies
                select(func.count()).select_from(Collection).where(
                    Collection.user_id == user_id, cert_key_expr() == key, Collection.id != row.id,
                )
            ).scalar_one() > 0
            row.deleted_at = None
            results[row.id] = {"restored": True, "possible_duplicate": duplicate}
            _log(db, user_id, "restored", row.id, {"possible_duplicate": duplicate})
    return results


def _book_of(db, rows) -> Dict[str, str]:
    """{comic id: capture submission id} for the comics that came from a capture, checked against the owner."""
    wanted = {}
    for row in rows:
        extra = row.extra_data if isinstance(row.extra_data, dict) else {}
        sid = extra.get("capture_submission_id")
        if sid:
            wanted[str(row.id)] = (row.user_id, str(sid))
    by_job = {row.job_id: row for row in rows if row.job_id and str(row.id) not in wanted}
    if by_job:
        for job_id, sid in db.execute(select(CaptureJob.id, CaptureJob.submission_id)
                                      .where(CaptureJob.id.in_(list(by_job)))):
            row = by_job[job_id]
            wanted[str(row.id)] = (row.user_id, str(sid))
    if not wanted:
        return {}
    owners = {sid: owner for owner, sid in wanted.values()}
    real = {(owner, sid) for sid, owner in db.execute(select(CaptureSubmission.id, CaptureSubmission.user_id)
                                                     .where(CaptureSubmission.id.in_(list(owners))))}
    return {item: sid for item, (owner, sid) in wanted.items() if (owner, sid) in real}


def _shared_books(db, books: Dict[str, str], purging: set) -> set:
    """Captures another comic still points at (a live or merely deleted one): never removed with this one."""
    if not books:
        return set()
    linked = (select(CaptureJob.submission_id).join(Collection, Collection.job_id == CaptureJob.id)
              .where(CaptureJob.submission_id.in_(set(books.values())), Collection.id.not_in(purging))
              .execution_options(include_deleted=True))
    return set(db.execute(linked).scalars())


def _busy(db, submission_ids) -> set:
    """Submissions with a grading job still queued or running."""
    from app.services.accounts import JOB_STATES_IN_PROGRESS

    if not submission_ids:
        return set()
    return set(db.execute(select(CaptureJob.submission_id).where(
        CaptureJob.submission_id.in_(list(submission_ids)), CaptureJob.state.in_(JOB_STATES_IN_PROGRESS))).scalars())


def _book_tables(item_keys, book_keys) -> Dict[Any, Any]:
    """Which rows of each table belong to the books, following foreign keys from the root tables.

    Roots: the capture submission (its photos, jobs and review hang off it), the grade records and
    audit sessions of the comic or its capture, and the physical-defect links (keyed by the capture).
    Children are reached through every foreign key that does not set null, so a table added under
    one of these later goes with the book without a change here.
    """
    tables = db_models.Base.metadata.tables
    roots = {}

    def add(name, clause):
        roots[name] = or_(roots[name], clause) if name in roots else clause

    if book_keys:
        sids = [sid for _, sid in book_keys]
        add("capture_submissions", tables["capture_submissions"].c.id.in_(sids))
        for name in ("premium_grade_records", "audit_sessions"):
            table = tables[name]
            add(name, tuple_(table.c.user_id, table.c.submission_id).in_(book_keys))
        for name in ("physical_defect_instances", "physical_defect_observations", "physical_defect_link_events"):
            table = tables[name]
            add(name, tuple_(table.c.user_id, table.c.physical_comic_id).in_(book_keys))
    for name in ("premium_grade_records", "audit_sessions", "audit_events"):
        table = tables[name]
        add(name, tuple_(table.c.user_id, table.c.collection_item_id).in_(item_keys))

    clauses = {}
    for table in db_models.Base.metadata.sorted_tables:          # parents before children
        reach = [roots[table.name]] if table.name in roots else []
        for key in table.foreign_keys:
            parent = key.column.table
            if parent is not table and parent in clauses and key.ondelete != "SET NULL":
                reach.append(key.parent.in_(select(key.column).where(clauses[parent])))
        if reach:
            clauses[table] = or_(*reach)
    return clauses


def _book_files(db, book_keys):
    """Every stored file of the books: everything under each capture's folder, plus every key its rows name."""
    from app.services.capture_intake import _opaque_user_key
    from app.services.capture_object_store import get_capture_object_store

    store = get_capture_object_store()
    keys = set()
    for owner, sid in book_keys:
        keys.update(store.list_keys(f"users/{_opaque_user_key(owner)}/submissions/{sid}/"))
    sids = [sid for _, sid in book_keys]
    for model, columns in ((CaptureAsset, ("object_key",)), (CaptureArtifact, ("object_key",)),
                           (CaptureJob, ("manifest_object_key", "result_object_key", "durable_result_object_key"))):
        for row in db.execute(select(*(getattr(model, c) for c in columns)).where(model.submission_id.in_(sids))):
            keys.update(value for value in row if value)
    return keys, store


def _delete_comics(db, rows):
    """Delete the comics and everything of them: the whole book (Robert, 2026-12-05).

    The stored photos go first, as in account deletion: if anything fails after that, the rows are
    still there and the purge runs again. Kept on purpose: ``hosted_book_ledger`` (books used count
    against the allowance) and ``problem_reports`` (already sent to the operator). The Mac replica's
    copy of a book is removed by the replica itself, from the tombstone written here
    (``capture_replica_deletions``).
    """
    for start in range(0, len(rows), _PURGE_BATCH):
        batch = rows[start:start + _PURGE_BATCH]
        item_keys = [(row.user_id, str(row.id)) for row in batch]
        # Both pricing tables use the owner and the string comic ID, without a foreign key.
        for model in (MarketValueMatch, MarketValueReading):
            db.execute(delete(model).where(tuple_(model.user_id, model.collection_id).in_(item_keys)))
        books = _book_of(db, batch)
        shared = _shared_books(db, books, {str(row.id) for row in rows})
        owner_of = {str(row.id): row.user_id for row in batch}
        book_keys = sorted({(owner_of[item], sid) for item, sid in books.items() if sid not in shared})
        if book_keys:
            # The Mac replica's copy goes too: a tombstone it applies and confirms (same transaction).
            capture_replica_deletions.record(db, book_keys, "comic_deleted")
            files, store = _book_files(db, book_keys)
            for key in sorted(files):
                store.delete(key)
        for table, clause in reversed(list(_book_tables(item_keys, book_keys).items())):   # children first
            db.execute(table.delete().where(clause))
    for row in rows:
        db.delete(row)  # ORM cascades remove scans, FMV history and cover images


def _without_busy_books(db, rows):
    """The rows whose book has no grading job in progress. The others wait in Recently deleted."""
    books = _book_of(db, rows)
    busy = _busy(db, set(books.values()))
    return [row for row in rows if books.get(str(row.id)) not in busy] if busy else list(rows)


def _hard_delete(db, user_id: str, selection) -> int:
    rows = db.execute(selection.order_by(Collection.deleted_at, Collection.id).with_for_update()).scalars().all()
    rows = _without_busy_books(db, rows)
    for row in rows:
        _log(db, user_id, "deleted_forever", row.id)
    _delete_comics(db, rows)
    return len(rows)


def purge(user_id: str, ids: Iterable[str]) -> int:
    """Delete forever. Only comics already in Recently deleted can be purged."""
    wanted = [str(i) for i in ids]
    if not wanted:
        return 0
    with get_db_session() as db:
        return _hard_delete(db, user_id, _deleted_rows(db, user_id).where(Collection.id.in_(wanted)))


def empty(user_id: str) -> int:
    """Empty Recently deleted for one owner."""
    with get_db_session() as db:
        return _hard_delete(db, user_id, _deleted_rows(db, user_id))


# ------------------------------------------------------------------- the list


def _item(row: Collection, now: datetime, tz: tzinfo) -> Dict[str, Any]:
    deleted = _aware(row.deleted_at)
    left = days_left(deleted, now, tz)
    return {
        "id": row.id,
        "title": row.title,
        "issue_number": row.issue_number,
        "publisher": row.publisher,
        "year": row.year,
        "grade": float(row.grade) if row.grade is not None else None,
        "grade_source": row.grade_source,
        "certification_number": row.certification_number,
        "cover_image_url": row.cover_image_url,
        "fmv_value": None,   # prices are off for the alpha (M2.8); the key stays for an older page
        "deleted_at": deleted.isoformat(),
        "expires_at": expires_at(deleted).isoformat(),
        "days_left": left,
        "expiry_label": expiry_label(left),
        "expiring_soon": is_expiring_soon(left),
    }


_SORTS = {
    "expires": lambda: Collection.deleted_at,  # soonest to expire = deleted longest ago
    "deleted": lambda: Collection.deleted_at,
    "title": lambda: func.lower(Collection.title),
    "fmv": lambda: Collection.deleted_at,   # an older page may still ask to sort by value; there is none to sort by
}


def list_deleted(user_id: str, q: Optional[str] = None, sort: str = "expires",
                 direction: str = "asc", page: int = 1, size: int = 50,
                 now: Optional[datetime] = None) -> Dict[str, Any]:
    """Recently deleted for one owner, with the count. No value total: prices are off for the alpha (M2.8)."""
    moment = now or _now()
    tz = node_timezone()
    column = _SORTS.get(sort, _SORTS["expires"])()
    ordering = column.desc() if direction == "desc" else column.asc()
    page, size = max(1, int(page)), max(1, min(int(size), 200))
    with get_db_session() as db:
        filters = [Collection.user_id == user_id, Collection.deleted_at.is_not(None)]
        if q and q.strip():
            filters.append(Collection.title.ilike(f"%{q.strip()}%"))
        count = db.execute(
            select(func.count()).select_from(Collection).where(*filters).execution_options(include_deleted=True)
        ).scalar_one()
        rows = db.execute(
            select(Collection).where(*filters).order_by(ordering, Collection.id)
            .limit(size).offset((page - 1) * size).execution_options(include_deleted=True)
        ).scalars().all()
        return {
            "items": [_item(row, moment, tz) for row in rows],
            "count": int(count),
            "fmv_total": 0.0,   # kept for an older page
        }


# ------------------------------------------------------------ the 30-day purge


def purge_expired(now: Optional[datetime] = None) -> int:
    """Permanently remove every comic whose 30 days are up. Never removes one early.

    Safe to run again: it only selects rows already past ``deleted_at + 30 days``, so a
    start-up catch-up after downtime and the regular 03:00 run cannot disagree.
    """
    moment = _aware(now) if now else _now()
    cutoff = moment - timedelta(days=RETENTION_DAYS)
    removed_by_owner: Dict[str, List[str]] = {}
    waiting: List[str] = []     # books still being graded: purged on a later run
    total = 0
    while True:
        with get_db_session() as db:
            selection = select(Collection).where(Collection.deleted_at.is_not(None), Collection.deleted_at <= cutoff)
            if waiting:
                selection = selection.where(Collection.id.not_in(waiting))
            found = db.execute(
                selection.order_by(Collection.deleted_at, Collection.id).limit(_PURGE_BATCH)
                .with_for_update().execution_options(include_deleted=True)
            ).scalars().all()
            if not found:
                break
            rows = _without_busy_books(db, found)
            kept = {row.id for row in rows}
            waiting.extend(row.id for row in found if row.id not in kept)
            for row in rows:
                removed_by_owner.setdefault(row.user_id, []).append(row.id)
            _delete_comics(db, rows)
            total += len(rows)
    if total:
        with get_db_session() as db:
            for owner, item_ids in removed_by_owner.items():
                _log(db, owner, "purged_expired", None,
                     {"count": len(item_ids), "ids": item_ids}, moment)
        logger.info("[recently-deleted] removed %d comics after %d days", total, RETENTION_DAYS)
    return total


def register_purge_job(scheduler):
    """Daily at 03:00 node time. Coalesced, with an hour of grace for a late wake-up."""
    from apscheduler.triggers.cron import CronTrigger

    return scheduler.add_job(
        purge_expired,
        CronTrigger(hour=3, minute=0, timezone=node_timezone()),
        id=PURGE_JOB_ID,
        replace_existing=True,
        coalesce=True,
        misfire_grace_time=3600,
    )


_scheduler = None


async def start_purge_scheduler():
    """Start the nightly job and run a catch-up purge now (the node may have been off at 03:00)."""
    global _scheduler
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    _scheduler = AsyncIOScheduler(timezone=node_timezone())
    register_purge_job(_scheduler)
    _scheduler.start()
    try:
        removed = await asyncio.to_thread(purge_expired)
        logger.info("[recently-deleted] start-up catch-up purge removed %d", removed)
    except Exception:
        logger.exception("[recently-deleted] start-up catch-up purge failed")
    return _scheduler


async def stop_purge_scheduler() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
