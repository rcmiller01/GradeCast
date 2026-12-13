"""The result a tester ends on for one captured book (alpha plan M2.1).

Spec: the v1 result screen spec (29 Oct 2026), section 2. A worker result
is only a proposal ("pending audit"). The grade a tester is shown is computed
from their own completed audit and then locked:

    uploading -> processing -> needs_audit -> needs_lock -> ready
                     \\-> failed

``read_result`` says where the book is and never writes. ``lock_result`` locks
a completed audit once (``audit_grade_lock.lock_audited_grade`` on the audit
sessions the completed review was promoted to) and answers with the same view.

What a locked result carries: the grade (no AI grade from before the audit: plan decision 14), counts
of what the tester changed, the defect list as audited (rejected rows stay
listed, changed rows show both severities), the families to check by eye and
what was not checked. It carries no price, no pressing advice and no
confidence figure, and locking asks no price source.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.audit_guide import audit_guide
from app.models.db_models import CaptureAuditReview, CaptureJob, Collection, PremiumGradeRecord
from app.services.audit_grade_lock import NOTE_FAMILY, AuditGradeLockError, lock_audited_grade
from app.services.capture_audit_queue import is_locked_in, latest_job, review_record
from app.services.capture_collection import sync_completed_capture_collection
from app.services.capture_intake import owned_submission
from app.services import audit_revision, capture_identity, result_email
from app.services.capture_quality import read_failure
from app.core.type_guards import is_strict_int

# Ask for an extra human check even when a proposal or a reclassification exists.
CHECK_BY_EYE = ["stains", "foxing", "surface wear", "fading", "water damage"]
NOT_CHECKED = ["the interior beyond the centerfold", "restoration", "missing pages or coupons"]
DISCLAIMER = "Decision support, not a certified grade."

VIEW_ORDER = ("front_flat", "back_flat", "front_angled", "back_angled", "centerfold")
SEVERITY_LABELS = {1: "Trace", 2: "Minor", 3: "Moderate", 4: "Major", 5: "Severe"}
TYPE_LABELS = {
    "corner_wear": "corner wear", "crease_bend": "crease or bend", "tear_chip": "tear or chip", "stain": "stain",
    "foxing": "foxing", "surface_wear": "surface wear", "edge_wear": "edge wear", "writing_marking": "writing or marking", "tape": "tape",
    "spine_stress": "spine stress", "spine_split": "spine split", "spine_issue": "spine damage",
    "staple_issue": "staple problem", "staple_detached": "detached staple", "detached_cover": "detached cover",
    "missing_piece": "missing piece", "water_damage": "water damage", "color_fading": "fading", NOTE_FAMILY: "note",
}
_CANVAS = 1000.0  # the audit canvas every review box is stored on
_STATE_LABELS = {(kind, state["id"]): state["label"]
                 for kind, entry in audit_guide()["kinds"].items() for state in entry.get("states", [])}


_SIZE_LABELS = {(kind, entry["band_state"], band): description
                for kind, entry in audit_guide()["kinds"].items() if "band_state" in entry
                for band, description in enumerate(entry["descriptions"], 1)}


def _where(bbox: list[float]) -> str:
    x, y = (bbox[0] + bbox[2]) / 2 / _CANVAS, (bbox[1] + bbox[3]) / 2 / _CANVAS
    vertical = "Top" if y < 1 / 3 else "Bottom" if y > 2 / 3 else "Middle"
    horizontal = "left" if x < 1 / 3 else "right" if x > 2 / 3 else "center"
    return "Center" if (vertical, horizontal) == ("Middle", "center") else f"{vertical} {horizontal}"


def _row(view: str, proposal: dict[str, Any]) -> dict[str, Any] | None:
    """One line of the defect list, or None for a proposal the tester never had to look at."""
    family = str(proposal.get("family") or "")
    manual = proposal.get("source") == "manual"
    accepted = proposal.get("status") == "accepted"
    if not accepted and (manual or proposal.get("originalStatus") == "rejected"):
        return None  # a drawn box the tester dropped again, or one the judge had already turned down
    if not accepted and proposal.get("status") != "rejected":
        return None
    if not accepted:
        status = "rejected"
    elif family == NOTE_FAMILY:
        status = "noted"
    else:
        status = "added" if manual else "kept"
    band, ai_band = proposal.get("severityBand"), proposal.get("originalSeverityBand")
    ai_family = proposal.get("originalFamily")
    changed_severity = status == "kept" and ai_band is not None and band != ai_band
    changed_type = status == "kept" and bool(ai_family) and ai_family != family
    counted = status in ("kept", "added")
    count = proposal.get("defectCount") if counted else None
    answer = proposal.get("attachmentState")
    state = _STATE_LABELS.get((family, answer)) or _SIZE_LABELS.get((family, answer, band))
    return {
        "id": proposal["id"],
        "view": view,
        "type": family,
        "label": f"{_where(proposal['bbox'])} {TYPE_LABELS.get(family, family.replace('_', ' '))}",
        "status": status,
        "severity": SEVERITY_LABELS.get(band) if status in ("kept", "added") else None,
        "ai_severity": SEVERITY_LABELS.get(ai_band) if changed_severity else None,
        "ai_type": TYPE_LABELS.get(ai_family, str(ai_family).replace("_", " ")) if changed_type else None,
        "rejected_because": proposal.get("rejectionReason") if status == "rejected" else None,
        "note": (proposal.get("reviewerNote") or None) if status == "noted" else None,
        # Guided audit: more than one defect in the box, and how far off a detached cover is.
        "count": count if is_strict_int(count) and count > 1 else None,
        "state": state if counted else None,
    }


def _audited(review: CaptureAuditReview) -> tuple[list[dict[str, Any]], dict[str, int]]:
    rows: list[dict[str, Any]] = []
    cases = sorted(review.snapshot["cases"],
                   key=lambda case: VIEW_ORDER.index(case["view"]) if case["view"] in VIEW_ORDER else len(VIEW_ORDER))
    for case in cases:
        listed = [row for row in (_row(case["view"], proposal) for proposal in case["proposals"]) if row]
        rows += [row for row in listed if row["status"] != "rejected"] + [row for row in listed if row["status"] == "rejected"]
    counts = {
        "kept": sum(row["status"] == "kept" for row in rows),
        "rejected": sum(row["status"] == "rejected" for row in rows),
        "added": sum(row["status"] == "added" for row in rows),
        "severity_changed": sum(row["ai_severity"] is not None for row in rows),
        "type_changed": sum(row["ai_type"] is not None for row in rows),
        "noted": sum(row["status"] == "noted" for row in rows),
    }
    return rows, counts


def _confirmed(db: Session, user_id: str, submission_id: str) -> PremiumGradeRecord | None:
    return db.query(PremiumGradeRecord).filter_by(
        submission_id=submission_id, user_id=user_id, status="confirmed",
    ).order_by(PremiumGradeRecord.version.desc()).first()


def _view(db: Session, user_id: str, submission, job: CaptureJob | None,
          review: CaptureAuditReview | None) -> dict[str, Any]:
    submission_id = submission.id
    base: dict[str, Any] = {"submission_id": submission_id, "job_id": job.id if job else None}
    if job is None:
        return {**base, "state": "uploading"}
    if job.state in ("failed", "dead_letter"):
        failure = read_failure(job.error_message)
        return {**base, "state": "failed", "failure": failure.model_dump(mode="json") if failure else None}
    if job.state != "complete":
        # The page says so, and the tester can leave: an email follows when the book is done (M2.3).
        return {**base, "state": "processing", "email_when_ready": result_email.will_email(db, user_id)}
    # From here the comic has been read: say what it was read as, or what its owner corrected it to
    # (alpha M2.7). The owner's name for it wins over the one saved with the audit.
    base["identity"] = capture_identity.view(submission)
    # What the model calls cost and which models ran (alpha M2.10). A figure is in it only for a book
    # graded on the owner's own key; a book on GradeCast's key says so and shows no figure.
    if job.model_usage:
        base["cost"] = job.model_usage
    title = capture_identity.name_if_corrected(submission) or (review.title if review is not None else None)
    audited = review is not None and review.job_id == job.id and review.state == "completed"
    if not audited:
        mine = review is not None and review.job_id == job.id
        return {**base, "state": "needs_audit",
                "reviewed": (review.snapshot or {}).get("reviewed") if mine else None,
                "total": (review.snapshot or {}).get("total") if mine else None}
    confirmed = _confirmed(db, user_id, submission_id)
    if confirmed is None:
        return {**base, "state": "needs_lock", "title": title}
    rows, counts = _audited(review)
    summary = audit_revision.explain(rows, confirmed.telemetry_snapshot or {})
    lock = (confirmed.grade_result or {}).get("audit_lock") or {}
    return {
        **base,
        "state": "ready",
        "title": title,
        # Its owner is done with it: out of the queue, kept in History and the collection (14 Nov 2026).
        "locked_in": bool(is_locked_in(db, submission_id, review)),
        "grade": str(confirmed.grade_result["current_grade"]),
        "locked_at": lock.get("locked_at"),
        "counts": counts,
        **({"review_summary": summary} if summary else {}),
        "defects": rows,
        "check_by_eye": list(CHECK_BY_EYE),
        "not_checked": list(NOT_CHECKED),
        "disclaimer": DISCLAIMER,
    }


def read_result(db: Session, user_id: str, submission_id: str) -> dict[str, Any]:
    """Where the owner's book is, and its locked result once there is one. Never writes."""
    submission = owned_submission(db, user_id, submission_id)
    return _view(db, user_id, submission, latest_job(db, user_id, submission_id),
                 review_record(db, user_id, submission_id))


async def lock_result(db: Session, store, user_id: str, submission_id: str) -> dict[str, Any]:
    """Lock a completed audit into a grade, once, and answer like ``read_result``.

    Before the audit is complete this locks nothing and says where the book is.
    The submission row is held for the transaction, so two requests cannot both lock.
    """
    submission = owned_submission(db, user_id, submission_id, lock=True)
    job = latest_job(db, user_id, submission_id)
    review = review_record(db, user_id, submission_id)
    view = _view(db, user_id, submission, job, review)
    if view["state"] != "needs_lock":
        db.rollback()
        return view
    # The newest draft: the model's, or for a reopened audit the grade it was locked into before.
    source = db.query(PremiumGradeRecord).filter_by(
        submission_id=submission_id, user_id=user_id, status="draft",
    ).order_by(PremiumGradeRecord.version.desc()).first()
    if source is None:
        db.rollback()
        raise HTTPException(409, "This book has no grade record to lock; grade it again")
    try:
        item = sync_completed_capture_collection(db, store, submission_id=submission_id, user_id=user_id)
        locked = await lock_audited_grade(
            db,
            user_id=user_id,
            source_grade_record_id=source.id,
            audit_session_ids=[case["id"] for case in review.snapshot["cases"]],
            collection_item_id=item.id,
            enrich_pricing=False,
            review_cases=review.snapshot["cases"],
            capture_store=store,
        )
        record = locked.record
        record.telemetry_snapshot = {
            **(record.telemetry_snapshot or {}),
            "audit_revision": audit_revision.revision(review.snapshot, source.telemetry_snapshot or {}),
        }
        record.submission_id = submission_id
        record.status = "confirmed"
        record.confirmed_at = datetime.now(timezone.utc)
        item.grade = Decimal(locked.result.current_grade)
        item.grade_source = "ai_premium"
        extra = dict(item.extra_data or {})
        extra.pop("previous_grade", None)
        item.extra_data = {
            **extra,
            "audit_review_version": review.version,
            "audit_completed_at": review.completed_at.isoformat(),
            "source_grading_status": locked.result.grading_status,
            "locked_grade_record_id": record.id,
            "grade_locked_at": ((record.grade_result or {}).get("audit_lock") or {}).get("locked_at"),
        }
        db.commit()
    except AuditGradeLockError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"This audit cannot be locked yet: {exc}") from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, "This audit cannot be locked yet; reload the audit") from exc
    return _view(db, user_id, submission, latest_job(db, user_id, submission_id),
                 review_record(db, user_id, submission_id))
