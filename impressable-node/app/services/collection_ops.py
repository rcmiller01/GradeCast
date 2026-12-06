"""Write operations from the phone (docs/PLAN_20261009_one_collection_android_sync.md, phase 3).

Each op runs on its own, in request order, and is idempotent by ``(account, op_id)``: a retry gets
the stored result with status ``duplicate`` and changes nothing. Delete beats edit (an edit on a
deleted comic is refused). For edits the newest edit wins per field, judged by the client's
``edited_at`` clamped to server time, so a stale edit that arrives late never overwrites a newer one.
Only the user's own fields are editable; grade, identity, value and ids are the node's.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from uuid import UUID
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.database import get_db_session
from app.models.db_models import Collection, CollectionOp
from app.services import recently_deleted
from app.services.collection_changes import feed_item

logger = logging.getLogger(__name__)

EDITABLE_FIELDS = ("purchase_price", "notes", "location", "state", "tags")
# What a phone may set when it uploads a comic it saved locally (the move to the synced collection).
CREATE_FIELDS = (
    "title", "issue_number", "publisher", "year", "state", "grade", "grade_source", "certification_number",
    "notes", "purchase_price", "location", "tags", "comic_id", "created_at", "deleted_at",
)
STATES = ("owned", "wishlist", "disposed")
GRADE_SOURCES = ("ai_fuzzy", "ai_full", "ai_premium", "manual", "certified")
_GRADING_STATE = {"ai_premium": "premium", "ai_full": "full"}
MAX_OPS = 100


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _parse(value: Any) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        return _aware(datetime.fromisoformat(value))
    except ValueError:
        return None


def _rejected(op_id: str, reason: str) -> Dict[str, Any]:
    return {"op_id": op_id, "status": "rejected", "reason": reason}


def _validate(fields: Dict[str, Any]) -> Optional[str]:
    """Returns a reason string when a value cannot be stored, else None."""
    if "purchase_price" in fields and fields["purchase_price"] is not None:
        price = fields["purchase_price"]
        if isinstance(price, bool) or not isinstance(price, (int, float)) or price != price or price < 0 or price > 99999999.99:
            return "invalid_value"
    if "notes" in fields and fields["notes"] is not None:
        if not isinstance(fields["notes"], str) or len(fields["notes"]) > 10_000:
            return "invalid_value"
    if "location" in fields and fields["location"] is not None:
        if not isinstance(fields["location"], str) or len(fields["location"]) > 200:
            return "invalid_value"
    if "state" in fields and fields["state"] not in STATES:
        return "invalid_value"
    if "tags" in fields:
        tags = fields["tags"]
        if not isinstance(tags, list) or len(tags) > 50 or any(not isinstance(t, str) or len(t) > 50 for t in tags):
            return "invalid_value"
    return None


def _stored(db, user_id: str, op_id: str) -> Optional[Dict[str, Any]]:
    found = db.get(CollectionOp, (user_id, op_id))
    if found is None:
        return None
    result = dict(found.result)
    result["status"] = "duplicate"
    return result


def _remember(db, user_id: str, op: Dict[str, Any], result: Dict[str, Any]) -> None:
    db.add(CollectionOp(user_id=user_id, op_id=op["op_id"], type=op["type"], item_id=op.get("item_id"),
                        result=result, created_at=_now()))


def _row(db, user_id: str, item_id: str) -> Optional[Collection]:
    return db.execute(
        select(Collection).where(Collection.user_id == user_id, Collection.id == item_id)
        .execution_options(include_deleted=True)
    ).scalars().first()


def _item_for(user_id: str, item_id: str) -> Optional[Dict[str, Any]]:
    with get_db_session() as db:
        row = _row(db, user_id, item_id)
        return feed_item(row) if row else None


def _deleted_ids(user_id: str, only: Optional[List[str]] = None) -> List[str]:
    with get_db_session() as db:
        query = select(Collection.id).where(Collection.user_id == user_id, Collection.deleted_at.is_not(None))
        if only is not None:
            query = query.where(Collection.id.in_(only))
        return [str(i) for i in db.execute(query.execution_options(include_deleted=True)).scalars().all()]


def _gone(user_id: str, targets: List[str]) -> List[str]:
    """The targets a purge actually removed. A book still being graded waits in Recently deleted."""
    left = set(_deleted_ids(user_id, targets))
    return [target for target in targets if target not in left]


def _validate_create(fields: Dict[str, Any]) -> Optional[str]:
    title = fields.get("title")
    if not isinstance(title, str) or not title.strip() or len(title) > 500:
        return "invalid_value"
    for name in ("issue_number", "publisher", "certification_number", "comic_id"):
        value = fields.get(name)
        if value is not None and (not isinstance(value, str) or len(value) > 200):
            return "invalid_value"
    year = fields.get("year")
    if year is not None and (isinstance(year, bool) or not isinstance(year, int) or not 1800 <= year <= 2100):
        return "invalid_value"
    if "state" in fields and fields["state"] not in STATES:
        return "invalid_value"
    grade = fields.get("grade")
    if grade is not None:
        if isinstance(grade, bool) or not isinstance(grade, (int, float)) or grade != grade or not 0 <= grade <= 10:
            return "invalid_value"
        if fields.get("grade_source") not in GRADE_SOURCES:
            return "invalid_value"
    elif fields.get("grade_source") is not None:
        return "invalid_value"
    for name in ("created_at", "deleted_at"):
        if fields.get(name) is not None and _parse(fields[name]) is None:
            return "invalid_value"
    return _validate({k: v for k, v in fields.items() if k in ("purchase_price", "notes", "location", "tags")})


def _create(user_id: str, op: Dict[str, Any]) -> Dict[str, Any]:
    op_id, item_id, fields = op["op_id"], op.get("item_id"), op.get("fields") or {}
    if any(name not in CREATE_FIELDS for name in fields):
        return _rejected(op_id, "field_not_editable")
    try:
        item_id = str(UUID(str(item_id)))
    except ValueError:
        return _rejected(op_id, "invalid_value")
    bad = _validate_create(fields)
    if bad:
        return _rejected(op_id, bad)
    now = _now()

    def when(name: str) -> Optional[datetime]:
        value = fields.get(name)
        return min(_parse(value), now) if value is not None else None

    created, deleted = when("created_at"), when("deleted_at")
    with get_db_session() as db:
        replay = _stored(db, user_id, op_id)
        if replay:
            return replay
        existing = db.execute(
            select(Collection).where(Collection.id == item_id).execution_options(include_deleted=True)
        ).scalars().first()
        if existing is not None:
            if existing.user_id != user_id:
                return _rejected(op_id, "id_in_use")
            result: Dict[str, Any] = {"op_id": op_id, "status": "duplicate", "item": feed_item(existing)}
            return result  # the same comic, uploaded before: nothing to do (not stored, the id already makes it idempotent)
        source = fields.get("grade_source")
        row = Collection(
            id=item_id, user_id=user_id, title=fields["title"].strip(), issue_number=fields.get("issue_number"),
            publisher=fields.get("publisher"), year=fields.get("year"), state=fields.get("state", "owned"),
            grade=fields.get("grade"), grade_source=source, certification_number=fields.get("certification_number"),
            notes=fields.get("notes"), purchase_price=fields.get("purchase_price"),
            state_details=({"location": fields["location"]} if fields.get("location") else None),
            tags=list(fields.get("tags") or []),
            extra_data={"migrated_from_phone": {"comic_id": fields.get("comic_id")}},
            deleted_at=deleted,
        )
        if source in _GRADING_STATE:
            row.grading_state = _GRADING_STATE[source]
        if created is not None:
            row.created_at = created
            row.updated_at = created
        db.add(row)
        db.flush()
        if deleted is not None:
            recently_deleted._log(db, user_id, "deleted", item_id, {"expires_at": recently_deleted.expires_at(deleted).isoformat()}, deleted)
        db.refresh(row)
        result = {"op_id": op_id, "status": "applied", "item": feed_item(row)}
        _remember(db, user_id, op, result)
        return result


def _edit(user_id: str, op: Dict[str, Any]) -> Dict[str, Any]:
    op_id = op["op_id"]
    fields = op["fields"]
    if not fields:
        return _rejected(op_id, "no_fields")
    if any(name not in EDITABLE_FIELDS for name in fields):
        return _rejected(op_id, "field_not_editable")
    bad = _validate(fields)
    if bad:
        return _rejected(op_id, bad)
    now = _now()
    edited = op.get("edited_at")
    if isinstance(edited, str):  # the route hands over a datetime; internal callers may pass ISO text
        edited = _parse(edited)
        if edited is None:
            return _rejected(op_id, "invalid_value")
    stamp = min(_aware(edited), now) if edited is not None else now
    with get_db_session() as db:
        replay = _stored(db, user_id, op_id)
        if replay:
            return replay
        row = _row(db, user_id, op["item_id"])
        if row is None:
            return {"op_id": op_id, "status": "not_found"}
        if row.deleted_at is not None:
            return _rejected(op_id, "deleted")
        clock = dict(row.field_edited_at or {})
        ignored: List[str] = []
        for name, value in fields.items():
            last = _parse(clock.get(name))
            if last is not None and stamp < last:
                ignored.append(name)
                continue
            if name == "purchase_price":
                row.purchase_price = value
            elif name == "notes":
                row.notes = value
            elif name == "location":
                details = dict(row.state_details or {})
                if value is None:
                    details.pop("location", None)
                else:
                    details["location"] = value
                row.state_details = details
            elif name == "state":
                row.state = value
            elif name == "tags":
                row.tags = list(value)
            clock[name] = stamp.isoformat()
        if len(ignored) < len(fields):
            row.field_edited_at = clock
        db.flush()
        db.refresh(row)
        result: Dict[str, Any] = {"op_id": op_id, "status": "applied", "item": feed_item(row)}
        if ignored:
            result["ignored_fields"] = ignored
        _remember(db, user_id, op, result)
        return result


def _apply(user_id: str, op: Dict[str, Any]) -> Dict[str, Any]:
    op_id, kind = op["op_id"], op["type"]
    if kind == "edit":
        return _edit(user_id, op)
    if kind == "create":
        return _create(user_id, op)

    with get_db_session() as db:
        replay = _stored(db, user_id, op_id)
    if replay:
        return replay

    if kind == "delete":
        stamp = op.get("deleted_at")
        if isinstance(stamp, str):
            stamp = _parse(stamp)
        # A comic the phone already deleted keeps the time the user deleted it, so its 30 days do not restart.
        changed = recently_deleted.soft_delete(
            user_id, [op["item_id"]], now=min(_aware(stamp), _now()) if stamp is not None else None,
        )
        if not changed:
            return {"op_id": op_id, "status": "not_found"}
        result = {"op_id": op_id, "status": "applied", "item": _item_for(user_id, op["item_id"])}
    elif kind == "restore":
        outcome = recently_deleted.restore(user_id, [op["item_id"]]).get(op["item_id"], {})
        if not outcome.get("restored"):
            return {"op_id": op_id, "status": "not_found"}
        result = {"op_id": op_id, "status": "applied", "item": _item_for(user_id, op["item_id"]),
                  "possible_duplicate": bool(outcome.get("possible_duplicate"))}
    elif kind == "purge":
        targets = _deleted_ids(user_id, [str(i) for i in op["ids"]])
        recently_deleted.purge(user_id, targets)
        result = {"op_id": op_id, "status": "applied", "purged": _gone(user_id, targets)}
    elif kind == "empty":
        targets = _deleted_ids(user_id)
        recently_deleted.empty(user_id)
        result = {"op_id": op_id, "status": "applied", "purged": _gone(user_id, targets)}
    else:  # the request model already refuses unknown types
        return _rejected(op_id, "unknown_type")

    try:
        with get_db_session() as db:
            _remember(db, user_id, op, result)
    except IntegrityError:
        pass  # a concurrent retry stored it first; both saw the same outcome
    return result


def apply_ops(user_id: str, ops: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for op in ops:
        try:
            results.append(_apply(user_id, op))
        except IntegrityError:
            with get_db_session() as db:
                replay = _stored(db, user_id, op["op_id"])
            results.append(replay or _rejected(op["op_id"], "conflict"))
        except Exception:
            logger.exception("[collection-ops] op %s failed", op.get("op_id"))
            results.append(_rejected(op["op_id"], "server_error"))
    return results
