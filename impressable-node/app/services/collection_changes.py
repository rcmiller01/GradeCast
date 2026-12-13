"""Collection change feed for the phone (mobile/wire_contract_v1.md, "Collection change feed").

One cursor (``change_seq``) orders two kinds of entry: collection rows (live rows and
soft-deleted tombstones) and removals for good (``collection_events`` rows written by
Delete forever, Empty and the 30-day purge). A client that stores the returned cursor
and sends it back sees every change exactly once, in order.

A nightly ``purged_expired`` event holds many ids but counts as one entry against the
page limit, so a page can list more ids than ``limit`` in that single case.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import select

from app.core.database import get_db_session
from app.models.db_models import Collection, CollectionEvent

MAX_LIMIT = 500
_REMOVALS = ("deleted_forever", "purged_expired")


def _num(value) -> Optional[float]:
    return float(value) if value is not None else None


def _iso(value) -> Optional[str]:
    return value.isoformat() if value is not None else None


def feed_item(row: Collection) -> Dict[str, Any]:
    extra = row.extra_data if isinstance(row.extra_data, dict) else {}
    return {
        "id": row.id,
        "title": row.title,
        "issue_number": row.issue_number,
        "publisher": row.publisher,
        "year": row.year,
        "volume": row.volume,
        "variant": row.variant,
        "gcd_issue_id": row.gcd_issue_id,
        "state": row.state,
        "state_details": row.state_details,
        "grade": _num(row.grade),
        "previous_grade": extra.get("previous_grade") if row.grade is None else None,
        "grade_source": row.grade_source,
        "grade_confidence": _num(row.grade_confidence),
        "grading_state": row.grading_state,
        "certification_number": row.certification_number,
        "job_id": row.job_id,
        "capture_submission_id": extra.get("capture_submission_id"),
        "cover_image_url": row.cover_image_url,
        # Prices are off for the alpha (M2.8): the keys stay for the phone, the stored estimate does not go out.
        "fmv_value": None,
        "fmv_currency": row.fmv_currency,
        "fmv_last_updated": None,
        "purchase_price": _num(row.purchase_price),
        "purchase_date": _iso(row.purchase_date),
        "notes": row.notes,
        "tags": list(row.tags or []),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
        "deleted_at": _iso(row.deleted_at),
        "change_seq": int(row.change_seq),
    }


def changes_since(user_id: str, cursor: int = 0, limit: int = MAX_LIMIT) -> Dict[str, Any]:
    """Entries after ``cursor`` for one owner, at most ``limit`` of them, in cursor order."""
    limit = max(1, min(int(limit), MAX_LIMIT))
    with get_db_session() as db:
        rows = db.execute(
            select(Collection)
            .where(Collection.user_id == user_id, Collection.change_seq > cursor)
            .order_by(Collection.change_seq)
            .limit(limit + 1)
            .execution_options(include_deleted=True)
        ).scalars().all()
        events = db.execute(
            select(CollectionEvent)
            .where(
                CollectionEvent.user_id == user_id,
                CollectionEvent.change_seq > cursor,
                CollectionEvent.event.in_(_REMOVALS),
            )
            .order_by(CollectionEvent.change_seq)
            .limit(limit + 1)
        ).scalars().all()

        entries = sorted(
            [(int(r.change_seq), "item", r) for r in rows]
            + [(int(e.change_seq), "removal", e) for e in events],
            key=lambda entry: entry[0],
        )
        page, has_more = entries[:limit], len(entries) > limit

        items: List[Dict[str, Any]] = []
        purged: List[str] = []
        for _seq, kind, record in page:
            if kind == "item":
                items.append(feed_item(record))
            elif record.event == "purged_expired":
                purged.extend(str(i) for i in ((record.detail or {}).get("ids") or []))
            elif record.item_id:
                purged.append(str(record.item_id))

    return {
        "items": items,
        "purged": purged,
        "cursor": page[-1][0] if page else cursor,
        "has_more": has_more,
    }
