"""The wantlist: comics an account wants (alpha plan M2.5, gap G5, decision D10).

A wanted comic is a row of the account's own collection in the state ``wishlist``. Nothing else
stores it: it is listed with the collection's list (``state=wishlist``), edited with the collection's
edit, removed into Recently deleted like any comic, exported with the collection, and carried to the
phone by the collection's change feed. That is what makes a comic added on one device show on the
others.

This module adds the one thing the collection lacked: adding a wanted comic so that the same issue
added twice, from one device or two at once, is one entry.

It is not ``app/api/routes_wantlist.py``. That is an older deal-alert feature (rules, marketplace
polling, matches) held in memory, which takes the account from the request and is operator-only.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from sqlalchemy import text

from app.core.database import get_db_session
from app.models.db_models import Collection
from app.services import recently_deleted
from app.services.postgres_collection_adapter import get_collection_service

WISHLIST = "wishlist"


def _same(value: Optional[str]) -> str:
    """Text as compared between two entries: spaces collapsed, case ignored."""
    return " ".join(str(value or "").split()).casefold()


def _tidy(value: Optional[str]) -> str:
    return " ".join(str(value or "").split())


def _one_at_a_time(db, user_id: str) -> None:
    """Two devices adding at once take turns, per account, so they cannot both find "not there yet"."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"wantlist:{user_id}"})


def _existing(db, user_id: str, title: str, issue_number: str, variant: Optional[str],
              gcd_issue_id: Optional[int]) -> Optional[Collection]:
    wanted = db.query(Collection).filter(Collection.user_id == user_id, Collection.state == WISHLIST)
    if gcd_issue_id is not None:        # the catalogue's number names one issue and edition exactly
        return wanted.filter(Collection.gcd_issue_id == gcd_issue_id).order_by(Collection.created_at).first()
    key = (_same(title), _same(issue_number), _same(variant))
    for row in wanted.order_by(Collection.created_at).all():
        if (_same(row.title), _same(row.issue_number), _same(row.variant)) == key:
            return row
    return None


def add(user_id: str, *, title: str, issue_number: str = "", publisher: str = "", year: Optional[int] = None,
        variant: Optional[str] = None, gcd_issue_id: Optional[int] = None,
        notes: Optional[str] = None) -> Tuple[Dict[str, Any], bool]:
    """Put a comic on ``user_id``'s wantlist. Returns ``(row, created)``.

    The same issue already on the wantlist is returned as it is, unchanged, with ``created`` False.
    A comic in Recently deleted, or one the account already owns, does not count: wanting it is a new
    entry.
    """
    title = _tidy(title)
    if not title:
        raise ValueError("a wanted comic needs a title")
    service = get_collection_service()
    with get_db_session() as db:
        _one_at_a_time(db, user_id)
        row = _existing(db, user_id, title, issue_number, variant, gcd_issue_id)
        created = row is None
        if created:
            row = Collection(
                user_id=user_id, title=title, issue_number=_tidy(issue_number), publisher=_tidy(publisher),
                year=year, variant=_tidy(variant) or None, gcd_issue_id=gcd_issue_id, state=WISHLIST,
                notes=notes if notes and notes.strip() else None, tags=[],
            )
            db.add(row)
            db.flush()
            db.refresh(row)
        item = service._db_to_model(row).to_dict()
        item["possible_duplicate"] = row.id in recently_deleted.duplicate_ids(db, user_id)
    return item, created
