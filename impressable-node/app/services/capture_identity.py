"""What comic a captured book is: what the cover was read as, and its owner's correction
(alpha plan M2.7).

The worker reads the title and issue from the cover. That reading is evidence and is never changed:
it stays in ``capture_submissions.identity_snapshot`` exactly as the ingester left it (research
records pin a hash of it). An owner who says the reading is wrong is recorded beside it, in
``capture_submissions.identity_correction`` (migration 036), with a ledger of every change.

Wherever the comic is named, the order is the same: the owner's correction, else what the cover was
read as, else "Unidentified comic". This module is the one place that decides it:

- ``view``: what the web shows and edits.
- ``corrected``: a worker result with the correction in place of the reading, for the audit cases
  and the collection entry.
- ``correct``: record a correction, and bring an existing collection entry into line with it.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Optional
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy.orm import Session

from app.models.db_models import CaptureSubmission, Collection
from app.services.capture_identity_projection import format_comic_title

FIELDS = ("series_name", "issue_number", "publisher", "year", "gcd_issue_id")
YOU, COVER, NONE = "you", "cover", "none"


def _text(value: Any) -> Optional[str]:
    text = " ".join(str(value).split()) if value is not None else ""
    return text or None


def _reading(submission: CaptureSubmission) -> Mapping[str, Any]:
    snapshot = submission.identity_snapshot if isinstance(submission.identity_snapshot, Mapping) else {}
    identity = snapshot.get("identity")
    return identity if isinstance(identity, Mapping) else {}


def effective(submission: CaptureSubmission) -> dict:
    """The identity in force and where it came from: ``you``, ``cover`` or ``none``."""
    correction = submission.identity_correction if isinstance(submission.identity_correction, Mapping) else None
    if correction:
        return {**{name: correction.get(name) for name in FIELDS}, "source": YOU}
    reading = _reading(submission)
    if _text(reading.get("series_name")) or _text(reading.get("issue_number")):
        return {**{name: reading.get(name) for name in FIELDS}, "source": COVER}
    return {**{name: None for name in FIELDS}, "source": NONE}


def view(submission: CaptureSubmission) -> dict:
    """What the comic is, for the web. ``read`` is what the cover said, when a correction replaced it."""
    now = effective(submission)
    reading = _reading(submission)
    read = None
    if now["source"] == YOU and (_text(reading.get("series_name")) or _text(reading.get("issue_number"))):
        read = {"title": _text(reading.get("series_name")), "issue_number": _text(reading.get("issue_number"))}
    return {
        "title": _text(now["series_name"]),
        "issue_number": _text(now["issue_number"]),
        "publisher": _text(now["publisher"]),
        "year": now["year"],
        "gcd_issue_id": now["gcd_issue_id"],
        "name": format_comic_title(now["series_name"], now["issue_number"]),
        "source": now["source"],
        "read": read,
    }


def name_if_corrected(submission: CaptureSubmission) -> Optional[str]:
    """The comic's name when its owner set it; None when the reading stands."""
    return view(submission)["name"] if submission.identity_correction else None


def corrected(result_payload: Mapping[str, Any], submission: CaptureSubmission) -> dict:
    """A worker result with the owner's correction in place of the reading.

    The stored result is immutable and is not touched: this is the copy the audit cases and the
    collection entry are built from.
    """
    result = dict(result_payload)
    correction = submission.identity_correction if isinstance(submission.identity_correction, Mapping) else None
    if not correction:
        return result
    identity = dict(result.get("identity") or {})
    for name in FIELDS:
        identity[name] = correction.get(name)
    identity["source"] = "user_submitted"
    identity["needs_user_confirmation"] = False
    result["identity"] = identity
    return result


def onto_cases(cases: list, submission: CaptureSubmission) -> None:
    """Put the owner's correction on saved audit cases, in place.

    A browser that had the audit open before the correction saves its cases back with the old name.
    The correction is laid over them on every read, so such a save cannot undo it.
    """
    correction = submission.identity_correction if isinstance(submission.identity_correction, Mapping) else None
    if not correction:
        return
    for case in cases:
        case["title"] = correction.get("series_name") or "Unidentified comic"
        case["issue"] = correction.get("issue_number") or "-"
        case["gcdIssueId"] = correction.get("gcd_issue_id")
        metadata = dict(case.get("metadata") or {})
        metadata.update({
            "seriesTitle": correction.get("series_name"), "issueNumber": correction.get("issue_number"),
            "publisher": correction.get("publisher"), "year": correction.get("year"), "identitySource": "user_submitted",
        })
        case["metadata"] = metadata


def _entry_id(user_id: str, submission_id: str) -> str:
    # The same stable id capture_collection.sync_completed_capture_collection gives the entry.
    return str(uuid5(NAMESPACE_URL, f"comic-grader:owned-capture:{user_id}:{submission_id}"))


def correct(db: Session, submission: CaptureSubmission, *, title: str, issue_number: str = "",
            publisher: Optional[str] = None, year: Optional[int] = None, gcd_issue_id: Optional[int] = None) -> dict:
    """Record the owner's correction on a submission the caller already checked they own.

    Never commits. The same correction sent again changes nothing. Each field that changes is added
    to the ledger with the value it replaced and where that value came from.
    """
    before = effective(submission)
    after = {"series_name": _text(title), "issue_number": _text(issue_number) or "", "publisher": _text(publisher),
             "year": year, "gcd_issue_id": gcd_issue_id}
    if not after["series_name"]:
        raise ValueError("a comic needs a title")
    previous = dict(submission.identity_correction or {})
    edits = list(previous.get("edits") or [])
    stamp = datetime.now(timezone.utc).isoformat()
    source = {YOU: "user", COVER: str(_reading(submission).get("source") or "cover_ocr"), NONE: None}[before["source"]]
    changed = False
    for name in FIELDS:
        old, new = before.get(name), after[name]
        if (old if old not in ("",) else None) == (new if new not in ("",) else None):
            continue
        changed = True
        edits.append({
            "field": f"identity.{name}",
            "original_value": None if old in (None, "") else str(old),
            "original_source": source if old not in (None, "") else None,
            "new_value": None if new in (None, "") else str(new),
            "edited_by": "user",
            "edited_at": stamp,
        })
    if changed or not previous:
        submission.identity_correction = {**after, "corrected_at": stamp, "edits": edits}
    # An entry already in the collection (the grade was locked before the correction) takes the name
    # too. Only what says which comic it is changes; the owner's price, notes and place stay.
    entry = db.query(Collection).filter(
        Collection.id == _entry_id(submission.user_id, submission.id), Collection.user_id == submission.user_id,
    ).execution_options(include_deleted=True).one_or_none()
    if entry is not None:
        entry.title = after["series_name"]
        entry.issue_number = after["issue_number"] or None
        entry.publisher = after["publisher"]
        entry.year = after["year"]
        entry.gcd_issue_id = after["gcd_issue_id"]
    db.flush()
    return view(submission)
