"""The caller's whole collection as a file (alpha plan M2.4, gap G20).

Every live comic of one account, oldest first: what the comic is, its grade and where the grade came
from, and what the owner entered (price paid, location, notes, tags). Comics in Recently deleted are
not part of the collection and are left out. No estimated value is exported: prices are off for the
alpha, and a number the owner did not enter must not look like theirs.

CSV is for spreadsheets, so a text cell that a spreadsheet would run as a formula is written with a
leading apostrophe. JSON is data and keeps every value as stored.
"""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.models.db_models import Collection

COLUMNS = (
    "id", "title", "issue_number", "publisher", "year", "volume", "variant", "state",
    "grade", "grade_source", "certification_number",
    "purchase_price", "purchase_date", "location", "notes", "tags",
    "gcd_issue_id", "added", "updated",
)
_TEXT = ("title", "issue_number", "publisher", "volume", "variant", "grade_source", "certification_number",
         "location", "notes")
_PLAIN_NUMBER = re.compile(r"[+-]?\d+(\.\d+)?")


def _iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def _item(row: Collection) -> Dict[str, Any]:
    details = row.state_details if isinstance(row.state_details, dict) else {}
    return {
        "id": str(row.id),
        "title": row.title,
        "issue_number": row.issue_number,
        "publisher": row.publisher,
        "year": row.year,
        "volume": row.volume,
        "variant": row.variant,
        "state": row.state,
        "grade": float(row.grade) if row.grade is not None else None,
        "grade_source": row.grade_source,
        "certification_number": row.certification_number,
        "purchase_price": float(row.purchase_price) if row.purchase_price is not None else None,
        "purchase_date": _iso(row.purchase_date),
        "location": details.get("location"),
        "notes": row.notes,
        "tags": [str(tag) for tag in (row.tags or [])],
        "gcd_issue_id": row.gcd_issue_id,
        "added": _iso(row.created_at),
        "updated": _iso(row.updated_at),
    }


def items(db: Session, user_id: str, state: Optional[str] = None) -> List[Dict[str, Any]]:
    """Every live comic of ``user_id``, oldest first. The read filter hides Recently deleted."""
    query = db.query(Collection).filter(Collection.user_id == user_id)
    if state:
        query = query.filter(Collection.state == state)
    return [_item(row) for row in query.order_by(Collection.created_at, Collection.id).yield_per(500)]


def _cell(name: str, value: Any) -> str:
    if value is None:
        return ""
    if name == "tags":
        value = "; ".join(value)
    elif name == "purchase_price":
        return f"{value:.2f}"
    elif name == "grade":
        return f"{value:.1f}"
    text = str(value)
    if name in _TEXT or name == "tags":
        first = text[:1]
        if first in ("=", "@", "\t", "\r") or (first in ("+", "-") and not _PLAIN_NUMBER.fullmatch(text)):
            return "'" + text      # shown as text, not run as a formula
    return text


def as_csv(rows: List[Dict[str, Any]]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(COLUMNS)
    for row in rows:
        writer.writerow([_cell(name, row.get(name)) for name in COLUMNS])
    return out.getvalue()


def as_json(rows: List[Dict[str, Any]], now: Optional[datetime] = None) -> str:
    stamp = now or datetime.now(timezone.utc)
    return json.dumps({"exported_at": stamp.isoformat(), "count": len(rows), "items": rows}, indent=2)


def filename(extension: str, now: Optional[datetime] = None) -> str:
    return f"gradecast-collection-{(now or datetime.now(timezone.utc)):%Y%m%d}.{extension}"
