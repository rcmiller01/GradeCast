"""Account review queue. Never runs inference or changes grade eligibility."""

import base64
import copy
import hashlib
import json
import statistics
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import String, and_, case, cast, exists, func, literal, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Bundle, Session, selectinload

from app.core.audit_guide import (
    AuditGuideError, audit_guide, book_paper, counted_kind, load_guide, reviewed_band, structural_kind, valid_answer,
)
from app.core.slot_plans import get_slot_plan
from app.models.audit import AuditImportRequest, AuditRejectionReason, PageColor
from app.models.capture_audit import CaptureAuditCase, CaptureAuditSave
from app.services.audit_view_matches import review_matches
from app.services.audit_revision import evidence as review_evidence
from app.models.db_models import (
    AuditSession, CaptureAsset, CaptureAuditReview, CaptureEvent, CaptureJob, CaptureSubmission, PremiumGradeRecord,
)
from app.services.audit_import import build_audit_sessions_from_grading_result, cover_outlines_from_grading_result
from app.services.capture_audit_promotion import (
    CaptureAuditPromotionError,
    promote_completed_capture_review,
)
from app.services import capture_identity
from app.services.capture_identity_projection import (
    format_comic_title,
    is_placeholder_title,
    overlay_identity_snapshot,
    title_from_identity_snapshot,
)
from app.services.capture_collection import sync_completed_capture_collection, withdraw_capture_grade
from app.services.capture_intake import owned_submission
from app.services.capture_quality import read_failure
from app.core.type_guards import is_strict_int


def latest_job(db, user_id, submission_id):
    return db.query(CaptureJob).filter(
        CaptureJob.submission_id == submission_id, CaptureJob.user_id == user_id,
    ).order_by(CaptureJob.created_at.desc(), CaptureJob.id.desc()).first()


def review_record(db, user_id, submission_id):
    return db.query(CaptureAuditReview).filter_by(user_id=user_id, submission_id=submission_id).first()


def list_queue(db: Session, user_id: str, state: str, cursor: str | None, limit: int, newest_first: bool = False):
    """Stable keyset pagination and account-wide counts, without reading image blobs.

    Oldest first for the audit queue (the book that has waited longest is on top). ``newest_first``
    is for History (alpha plan M2.6): every upload of the account, the latest on top. Each row names
    the grade once the audit has been locked into one; the worker's own grade is never shown here.
    """
    latest_id = select(CaptureJob.id).where(
        CaptureJob.submission_id == CaptureSubmission.id,
        CaptureJob.user_id == user_id,
    ).order_by(CaptureJob.created_at.desc(), CaptureJob.id.desc()).limit(1).correlate(CaptureSubmission).scalar_subquery()
    # Locked in by its owner for the audit as it stands now; a reopened audit has a newer version (14 Nov 2026).
    locked_in = exists().where(CaptureEvent.event_id == literal(QUEUE_LOCKED_IN + ":") + CaptureSubmission.id
                               + literal(":v") + cast(CaptureAuditReview.version, String))
    state_expr = case(
        (and_(CaptureJob.state == "complete", CaptureAuditReview.job_id == CaptureJob.id,
              CaptureAuditReview.state == "completed", locked_in), "locked_in"),
        (and_(CaptureJob.state == "complete", CaptureAuditReview.job_id == CaptureJob.id,
              CaptureAuditReview.state == "completed"), "completed"),
        (and_(CaptureJob.state == "complete", CaptureAuditReview.job_id == CaptureJob.id), "in_review"),
        (CaptureJob.state == "complete", "ready"),
        (CaptureJob.state.in_(("failed", "dead_letter")), "needs_attention"),
        (CaptureJob.id.is_not(None), "processing"),
        else_="uploading",
    )
    base = db.query(CaptureSubmission).outerjoin(CaptureJob, CaptureJob.id == latest_id).outerjoin(
        CaptureAuditReview, and_(CaptureAuditReview.submission_id == CaptureSubmission.id, CaptureAuditReview.user_id == user_id),
    ).filter(CaptureSubmission.user_id == user_id)
    # Excluded reviews remain addressable as historical evidence. Active queue
    # projections also back Collection/History and must not resurrect them.
    base = base.filter(CaptureSubmission.retention_state == "excluded" if state == "retired"
                       else CaptureSubmission.retention_state != "excluded")
    counts = dict(base.with_entities(state_expr, func.count(CaptureSubmission.id)).group_by(state_expr).all())
    if state == "waiting":
        base = base.filter(state_expr.not_in(("completed", "locked_in")))
    elif state not in {"all", "retired"}:
        base = base.filter(state_expr == state)
    if cursor:
        try:
            timestamp, sid = json.loads(base64.urlsafe_b64decode(cursor.encode()))
            created = datetime.fromisoformat(timestamp)
            if not isinstance(sid, str) or len(sid) > 36:
                raise ValueError()
        except (ValueError, TypeError, UnicodeError) as exc:
            raise HTTPException(422, "Invalid queue cursor") from exc
        if newest_first:
            base = base.filter(or_(CaptureSubmission.created_at < created, and_(CaptureSubmission.created_at == created, CaptureSubmission.id < sid)))
        else:
            base = base.filter(or_(CaptureSubmission.created_at > created, and_(CaptureSubmission.created_at == created, CaptureSubmission.id > sid)))
    ordering = ((CaptureSubmission.created_at.desc(), CaptureSubmission.id.desc()) if newest_first
                else (CaptureSubmission.created_at.asc(), CaptureSubmission.id.asc()))
    # Project a summary instead of hydrating multiple megabytes of saved cases per book.
    review_summary = Bundle(
        "review", CaptureAuditReview.job_id, CaptureAuditReview.version, CaptureAuditReview.title,
        CaptureAuditReview.updated_at, CaptureAuditReview.snapshot["reviewed"].label("reviewed"),
        CaptureAuditReview.snapshot["total"].label("total"),
    )
    rows = base.options(selectinload(CaptureSubmission.assets)).add_columns(
        CaptureJob, review_summary, state_expr,
    ).order_by(*ordering).limit(limit + 1).all()
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1][0]
        next_cursor = base64.urlsafe_b64encode(json.dumps([last.created_at.isoformat(), last.id]).encode()).decode()
    # Only a completed audit can have a locked grade, so the waiting queue costs no extra query.
    grades = _locked_grades(db, user_id, [row[0].id for row in rows[:limit] if row[3] in ("completed", "locked_in")])
    # Only the retired list can hold a book its owner removed (and so may put back).
    put_back = _removed_by_owner(db, user_id, [row[0].id for row in rows[:limit]]) if state == "retired" else set()
    items = []
    for submission, job, review, status in rows[:limit]:
        current_review = review if review and job and review.job_id == job.id else None
        assets = [a for a in submission.assets if a.state == "current" and a.user_id == user_id]
        front = next((a for a in assets if a.slot == "front_flat"), None)
        plan = get_slot_plan(submission.capture_plan)
        required = [s["id"] for s in plan["slots"] if s["required_for_capture"]]
        failure = read_failure(job.error_message) if job and status == "needs_attention" else None
        projected_title = title_from_identity_snapshot(submission.identity_snapshot)
        review_title = current_review.title if current_review else None
        if is_placeholder_title(review_title):
            review_title = projected_title
        review_title = capture_identity.name_if_corrected(submission) or review_title      # the owner's word wins
        items.append({
            "submission_id": submission.id, "client_submission_id": submission.client_submission_id,
            "job_id": job.id if job else None, "state": status,
            "title": review_title,
            "created_at": submission.created_at, "updated_at": current_review.updated_at if current_review else submission.updated_at,
            "slots": sorted(a.slot for a in assets), "required_slots": required,
            "thumbnail_uri": f"capture_asset:{submission.id}:{front.id}" if front else None,
            "version": current_review.version if current_review else 0,
            "reviewed": review.reviewed if current_review and review.reviewed is not None else 0,
            "total": review.total if current_review and review.total is not None else 0,
            "failure": failure.model_dump(mode="json") if failure else None,
            "retention_state": submission.retention_state,
            # Only a grade locked from the owner's completed audit; None until then.
            "grade": grades.get(submission.id) if status in ("completed", "locked_in") else None,
            # Removed from the queue by its owner, so "Put back" restores it (14 Nov 2026).
            "can_put_back": submission.id in put_back,
        })
    return {"items": items, "counts": counts, "next_cursor": next_cursor}


def _locked_grades(db: Session, user_id: str, submission_ids: list) -> dict:
    """{submission id: grade} for the books whose audit has been locked into a grade."""
    if not submission_ids:
        return {}
    records = db.query(
        PremiumGradeRecord.submission_id, PremiumGradeRecord.grade_result["current_grade"],
        PremiumGradeRecord.current_grade,
    ).filter(
        PremiumGradeRecord.user_id == user_id, PremiumGradeRecord.submission_id.in_(submission_ids),
        PremiumGradeRecord.status == "confirmed",
    ).order_by(PremiumGradeRecord.version.asc()).all()
    # Preserve the grade string from the newest confirmed result, including trailing zeros.
    return {sid: str(grade or fallback) for sid, grade, fallback in records}


def _review_source(db, store, submission_id, job):
    """The immutable result and matching audit namespace for a single request."""
    if not job or job.state != "complete" or not job.result_object_key:
        raise HTTPException(409, "This comic is not ready for audit yet")
    try:
        return json.loads(store.read(job.result_object_key)), audit_import_id(db, submission_id, job)
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(503, "The review package is temporarily unavailable; your capture is retained") from exc


def initial_cases(db, store, user_id, submission_id, job, source=None):
    try:
        submission = owned_submission(db, user_id, submission_id)
        raw, import_id = source if source is not None else _review_source(db, store, submission_id, job)
        result = capture_identity.corrected(overlay_identity_snapshot(raw, submission.identity_snapshot), submission)
        assets = db.query(CaptureAsset).filter_by(submission_id=submission_id, user_id=user_id, state="current").all()
        request = AuditImportRequest(
            grade_result=result, submission_id=submission_id, import_id=import_id, reviewer_id=user_id,
            submitted_cover_image_uris={a.slot: f"capture_asset:{submission_id}:{a.id}" for a in assets},
        )
        return [CaptureAuditCase.model_validate(c.model_dump(by_alias=True)) for c in build_audit_sessions_from_grading_result(request)]
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(503, "The review package is temporarily unavailable; your capture is retained") from exc


def cover_outlines(store, job, submission_id, import_id=None, *, raw=None) -> dict:
    """Each view's cover outline for the audit ruler, read from the grading result on every open. Never stored in
    the review, and never in the way of it: a result that cannot be read just means no ruler."""
    try:
        if raw is None:
            raw = json.loads(store.read(job.result_object_key))
        return cover_outlines_from_grading_result(raw, import_id or f"capture:{submission_id}")
    except Exception:  # noqa: BLE001 - the ruler is optional; the audit must open regardless
        return {}


def _editable_cases(cases):
    """Project a fresh or copied draft. Never rewrite the saved snapshot or its original AI bands."""
    guide = load_guide()
    for case in cases:
        case["severityGuide"] = guide["version"]
        for p in case["proposals"]:
            family = p.get("family")
            if counted_kind(family) and p.get("status") == "accepted":
                p["severityBand"] = reviewed_band(family, p.get("severityBand"), p.get("defectCount"))
                evidence = (p.get("vlm") or {}).get("evidence") or {}
                if evidence.get("audit_auto_resolved") is True:
                    evidence["qa_sample"] = True
            if not structural_kind(family):
                p["attachmentState"] = None
                continue
            if not valid_answer(family, p.get("severityBand"), p.get("attachmentState")):
                p["severityBand"] = p["attachmentState"] = None
            if family == "detached_cover":
                p["severityBand"] = None
            evidence = (p.get("vlm") or {}).get("evidence") or {}
            if p.get("status") == "accepted" and evidence.get("audit_auto_resolved") is True:
                evidence["qa_sample"] = True
    return cases


def read_review(db, store, user_id, submission_id):
    submission = owned_submission(db, user_id, submission_id)
    job = latest_job(db, user_id, submission_id)
    record = review_record(db, user_id, submission_id)
    if record and job and record.job_id == job.id:
        return {**response(record, submission.identity_snapshot, submission), "retention_state": submission.retention_state,
                "guide": audit_guide(), "cover_outlines": cover_outlines(store, job, submission_id, audit_import_id(db, submission_id, job))}
    source = _review_source(db, store, submission_id, job)
    cases = initial_cases(db, store, user_id, submission_id, job, source)
    raw, import_id = source
    return {"submission_id": submission_id, "job_id": job.id, "version": record.version if record else 0,
            "state": "ready", "cases": _editable_cases([c.model_dump(mode="json", by_alias=True) for c in cases]),
            "selected_case_id": cases[0].audit_session_id if cases else None, "review_everything": False,
            "guide": audit_guide(), "identity": capture_identity.view(submission),
            "cover_outlines": cover_outlines(store, job, submission_id, import_id, raw=raw)}


def reopen_review(db, user_id, submission_id):
    """Reopen the owner's completed audit (Robert, 13 Nov 2026), every answer kept for them to change.

    A grade locked from it goes back to a draft stamped ``reopened_at`` (grade records are draft, confirmed or
    superseded): the result stops showing it, and locking again builds the next revision from it. Never touches
    another owner's book or an audit that is not complete.
    """
    submission = owned_submission(db, user_id, submission_id, lock=True)
    if submission.retention_state == "excluded":
        raise HTTPException(409, "Retired reviews are retained as read-only history")
    job = latest_job(db, user_id, submission_id)
    record = review_record(db, user_id, submission_id)
    if not job or not record or record.job_id != job.id or record.state != "completed":
        raise HTTPException(409, "Only a completed audit can be reopened")
    confirmed = db.query(PremiumGradeRecord).filter_by(
        submission_id=submission_id, user_id=user_id, status="confirmed",
    ).order_by(PremiumGradeRecord.version.desc()).first()
    now = datetime.now(timezone.utc)
    if confirmed is not None:
        record.snapshot = {**record.snapshot, "_prior_evidence": review_evidence(record.snapshot["cases"])}
        confirmed.status = "draft"
        confirmed.telemetry_snapshot = {**(confirmed.telemetry_snapshot or {}), "reopened_at": now.isoformat()}
    withdraw_capture_grade(db, user_id=user_id, submission_id=submission_id, job_id=job.id, confirmed=confirmed)
    record.state, record.completed_at, record.version, record.updated_at = "in_review", None, record.version + 1, now
    db.commit()
    return response(review_record(db, user_id, submission_id), submission.identity_snapshot, submission)


QUEUE_REMOVED, QUEUE_PUT_BACK, QUEUE_LOCKED_IN = "queue_removed", "queue_put_back", "queue_locked_in"


def locked_in_event_id(submission_id, review_version):
    """One lock-in per audit version: reopening bumps the version, so the book is back in the queue."""
    return f"{QUEUE_LOCKED_IN}:{submission_id}:v{review_version}"


def is_locked_in(db, submission_id, review):
    return review is not None and review.state == "completed" and db.query(
        exists().where(CaptureEvent.event_id == locked_in_event_id(submission_id, review.version))).scalar()


AUDIT_REPLACED = "audit_replaced"


def audit_import_id(db, submission_id, job):
    """The id the audit of ``job`` is built under. Once a finished audit of the book has been set aside, every later
    grading gets ids of its own: the set-aside answers keep theirs (archived), and completing the new audit cannot
    collide with them."""
    replaced = job is not None and db.query(exists().where(
        CaptureEvent.submission_id == submission_id, CaptureEvent.event_type == AUDIT_REPLACED)).scalar()
    return f"capture:{submission_id}:{job.id}" if replaced else f"capture:{submission_id}"


def set_aside_audit(db, user_id, submission_id, *, child_job_id):
    """Set the book's audit aside for a new grading (Robert, 14 Nov 2026: re-grade two books the September pipeline
    barely read). Nothing is deleted: the review as it stood is copied into an ``audit_replaced`` event, and the
    training rows it made (audit sessions with their proposals and events) are marked archived, which takes them out
    of truth. Refused for a book whose audit is locked into a grade, a retired or protected one, and another owner's.
    Never commits; the caller creates the new grading in the same transaction."""
    submission = owned_submission(db, user_id, submission_id, lock=True)
    if submission.retention_state == "excluded" or submission.protected_at is not None or submission.state == "protected":
        raise HTTPException(409, "Retired or protected reviews are retained as read-only history")
    if db.query(PremiumGradeRecord).filter_by(submission_id=submission_id, user_id=user_id, status="confirmed").first():
        raise HTTPException(409, "This comic's audit is locked into a grade; reopen it to change your answers")
    record = review_record(db, user_id, submission_id)
    if record is None:
        raise HTTPException(409, "This comic has no audit to set aside")
    snapshot = copy.deepcopy(record.snapshot or {})
    ids = [case.get("id") for case in snapshot.get("cases") or [] if case.get("id")]
    sessions = db.query(AuditSession).filter(AuditSession.user_id == user_id, AuditSession.submission_id == submission_id,
                                             AuditSession.audit_session_id.in_(ids)).all() if ids else []
    before = {session.audit_session_id: session.status for session in sessions}
    event_id = f"{AUDIT_REPLACED}:{submission_id}:{child_job_id}"
    if db.query(CaptureEvent).filter_by(event_id=event_id).first() is None:
        last = db.query(func.max(CaptureEvent.sequence)).filter(CaptureEvent.submission_id == submission_id).scalar()
        db.add(CaptureEvent(
            event_id=event_id, submission_id=submission_id, user_id=user_id,
            sequence=int(last if last is not None else -1) + 1, event_type=AUDIT_REPLACED,
            received_at=datetime.now(timezone.utc),
            payload={"job_id": record.job_id, "child_job_id": child_job_id, "retention_state": submission.retention_state,
                     "session_statuses": before,
                     "review": {"version": record.version, "state": record.state, "title": record.title,
                                "completed_at": record.completed_at.isoformat() if record.completed_at else None,
                                "snapshot": snapshot}},
        ))
    for session in sessions:
        session.status = "archived"
    withdraw_capture_grade(db, user_id=user_id, submission_id=submission_id, job_id=record.job_id)
    if submission.retention_state == "audited":
        submission.retention_state = "unreviewed"
    submission.updated_at = datetime.now(timezone.utc)
    db.flush()


def lock_in(db, user_id, submission_id):
    """The owner is done with a graded book (Robert, 14 Nov 2026): it leaves the queue's Completed list and stays in
    History and the collection with its grade. Asking again is harmless. Refused before the audit is locked into a
    grade, for a retired book, and for another owner's book; reopening the audit undoes it."""
    submission = owned_submission(db, user_id, submission_id, lock=True)
    if submission.retention_state == "excluded":
        raise HTTPException(409, "Retired reviews are retained as read-only history")
    job = latest_job(db, user_id, submission_id)
    record = review_record(db, user_id, submission_id)
    confirmed = db.query(PremiumGradeRecord).filter_by(
        submission_id=submission_id, user_id=user_id, status="confirmed").first()
    if not job or not record or record.job_id != job.id or record.state != "completed" or confirmed is None:
        raise HTTPException(409, "Only a graded comic can be locked in; finish its audit first")
    event_id = locked_in_event_id(submission_id, record.version)
    if db.query(CaptureEvent).filter_by(event_id=event_id).first() is None:
        last = db.query(func.max(CaptureEvent.sequence)).filter(CaptureEvent.submission_id == submission_id).scalar()
        sequence = int(last if last is not None else -1) + 1
        db.add(CaptureEvent(event_id=event_id, submission_id=submission_id, user_id=user_id, sequence=sequence,
                            event_type=QUEUE_LOCKED_IN, received_at=datetime.now(timezone.utc),
                            payload={"review_version": record.version, "job_id": job.id, "grade_record_id": confirmed.id}))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()       # the same lock-in from another tab
    else:
        db.rollback()
    return {"submission_id": submission_id, "locked_in": True}


def _queue_events(db, user_id, submission_ids):
    """The owner's latest remove or put-back event for each book, by submission id."""
    if not submission_ids:
        return {}
    latest = {}
    for event in db.query(CaptureEvent).filter(
        CaptureEvent.user_id == user_id, CaptureEvent.submission_id.in_(submission_ids),
        CaptureEvent.event_type.in_((QUEUE_REMOVED, QUEUE_PUT_BACK)),
    ).order_by(CaptureEvent.sequence):
        latest[event.submission_id] = event
    return latest


def _removed_by_owner(db, user_id, submission_ids) -> set:
    return {sid for sid, event in _queue_events(db, user_id, submission_ids).items() if event.event_type == QUEUE_REMOVED}


def _record_queue_event(db, submission, user_id, event_type, payload):
    last = db.query(func.max(CaptureEvent.sequence)).filter(CaptureEvent.submission_id == submission.id).scalar()
    sequence = int(last if last is not None else -1) + 1
    db.add(CaptureEvent(
        event_id=f"{event_type}:{submission.id}:{sequence}", submission_id=submission.id, user_id=user_id,
        sequence=sequence, event_type=event_type, payload=payload, received_at=datetime.now(timezone.utc),
    ))


def remove_from_queue(db, user_id, submission_id):
    """Take a book its owner has not audited off the queue (Robert, 14 Nov 2026: test duplicates).

    The book is marked retired (``retention_state`` "excluded", out of the dataset) as the operator's retire tool
    marks a completed audit; nothing is deleted: photos, jobs, results and any answers stay. An event keeps what
    it was, so ``put_back_in_queue`` restores exactly that. Refused for a completed audit, a book still uploading
    or grading, one already retired, and another owner's book.
    """
    submission = owned_submission(db, user_id, submission_id, lock=True)
    if submission.retention_state == "excluded":
        raise HTTPException(409, "This comic is already out of the queue")
    if submission.retention_state != "unreviewed" or submission.protected_at is not None:
        raise HTTPException(409, "Only a comic you have not audited can be removed from the queue")
    job = latest_job(db, user_id, submission_id)
    if job is None or job.state not in {"complete", "failed", "dead_letter"}:
        raise HTTPException(409, "Wait for the comic to finish uploading and grading before removing it")
    record = review_record(db, user_id, submission_id)
    if record is not None and record.job_id == job.id and record.state == "completed":
        raise HTTPException(409, "Only a comic you have not audited can be removed from the queue")
    before = {"retention_state": submission.retention_state, "dataset_use_allowed": bool(submission.dataset_use_allowed)}
    _record_queue_event(db, submission, user_id, QUEUE_REMOVED, {"before": before, "job_id": job.id})
    submission.retention_state, submission.dataset_use_allowed = "excluded", False
    submission.updated_at = datetime.now(timezone.utc)
    db.commit()
    return {"submission_id": submission.id, "removed": True}


def put_back_in_queue(db, user_id, submission_id):
    """Undo ``remove_from_queue``: the book returns to the queue exactly as it was. Never touches a book retired
    any other way."""
    submission = owned_submission(db, user_id, submission_id, lock=True)
    event = _queue_events(db, user_id, [submission.id]).get(submission.id)
    if submission.retention_state != "excluded" or event is None or event.event_type != QUEUE_REMOVED:
        raise HTTPException(409, "Only a comic you removed from the queue can be put back")
    before = event.payload.get("before") or {}
    _record_queue_event(db, submission, user_id, QUEUE_PUT_BACK, {"restored": before, "removed_event_id": event.event_id})
    submission.retention_state = before.get("retention_state", "unreviewed")
    submission.dataset_use_allowed = bool(before.get("dataset_use_allowed", False))
    submission.updated_at = datetime.now(timezone.utc)
    db.commit()
    return {"submission_id": submission.id, "removed": False}


def response(record, identity_snapshot=None, submission=None):
    payload = {"submission_id": record.submission_id, "job_id": record.job_id, "version": record.version,
               "state": record.state, "updated_at": record.updated_at, **copy.deepcopy(record.snapshot)}
    payload.pop("_worker_evidence", None)
    payload.pop("_prior_evidence", None)
    if record.state != "completed":
        _editable_cases(payload.get("cases", []))
    if submission is not None:
        # What the comic is, and the owner's correction laid over the saved cases (alpha M2.7). A
        # corrected comic needs none of the gap-filling below.
        payload["identity"] = capture_identity.view(submission)
        if submission.identity_correction:
            capture_identity.onto_cases(payload.get("cases") or [], submission)
            return payload
    identity = (identity_snapshot or {}).get("identity") or {}
    if not identity:
        return payload
    title = str(identity.get("series_name") or "").strip()
    issue = str(identity.get("issue_number") or "").strip()
    verdict = ((identity_snapshot or {}).get("identity_match_verdict") or {}).get("verdict")
    for case_payload in payload.get("cases") or []:
        current_title = str(case_payload.get("title") or "").strip()
        if title and is_placeholder_title(current_title):
            case_payload["title"] = title
        if issue and case_payload.get("issue") in (None, "", "-"):
            case_payload["issue"] = issue
        if identity.get("gcd_issue_id") is not None and case_payload.get("gcdIssueId") is None:
            case_payload["gcdIssueId"] = identity["gcd_issue_id"]
        metadata = dict(case_payload.get("metadata") or {})
        additions = {
            "seriesTitle": identity.get("series_name"),
            "issueNumber": identity.get("issue_number"),
            "publisher": identity.get("publisher"),
            "year": identity.get("year"),
            "identitySource": identity.get("source"),
            "identityMatchVerdict": verdict,
        }
        for key, value in additions.items():
            if value is not None and metadata.get(key) in (None, ""):
                metadata[key] = value
        case_payload["metadata"] = metadata
    return payload


def audit_time_summary(db: Session, user_id: str | None = None) -> dict:
    """How long completed audits took, from the time each tester's browser counted (alpha plan M2.2).

    For the operator. ``timed`` is how many completed audits carry a time at all; audits finished with
    an older client carry none.
    """
    query = db.query(CaptureAuditReview).filter(CaptureAuditReview.state == "completed")
    if user_id is not None:
        query = query.filter(CaptureAuditReview.user_id == user_id)
    reviews = query.all()
    timed = [(int(review.snapshot["active_seconds"]), (review.snapshot or {}).get("editor") or "unknown")
             for review in reviews if is_strict_int((review.snapshot or {}).get("active_seconds"))]
    seconds = sorted(value for value, _editor in timed)

    def centile(values: list[int], share: float) -> int | None:
        return values[min(len(values) - 1, max(0, round(share * (len(values) - 1))))] if values else None

    def median(values: list[int]) -> int | None:
        return round(statistics.median(values)) if values else None

    by_editor = {}
    for editor in dict.fromkeys(editor for _value, editor in timed):
        own = sorted(value for value, name in timed if name == editor)
        by_editor[editor] = {"timed": len(own), "median_seconds": median(own)}
    return {"completed": len(reviews), "timed": len(seconds), "median_seconds": median(seconds),
            "p90_seconds": centile(seconds, 0.9), "by_editor": by_editor}


HUMAN_EVENTS = {"proposal_accepted", "proposal_rejected", "proposal_marked_pending", "proposal_marked_review",
                "bbox_moved", "bbox_resized", "bbox_reset", "family_changed", "severity_changed", "view_match_changed", "vlm_notes_edited",
                "qa_note_edited", "box_added", "box_deleted", "defect_reset"}
MODEL_REASONS = {"audit_first_pass_auto_resolve", "audit_first_pass_projection"}


def validate_cases(cases, baseline, user_id, submission_id, review_everything):
    """Preserve model evidence and view membership; enforce existing completion gates."""
    original = {c.audit_session_id: c for c in baseline}
    if len({c.audit_session_id for c in cases}) != len(cases) or set(original) != {c.audit_session_id for c in cases}:
        raise HTTPException(422, "Review must include every captured view exactly once")
    blockers, total, reviewed = [], 0, 0
    for c in cases:
        old = original[c.audit_session_id]
        if c.view != old.view:
            raise HTTPException(422, "Review view does not match capture")
        c.submission_id, c.reviewer_id = submission_id, user_id
        c.image_url = c.submitted_cover_image_uri = old.submitted_cover_image_uri
        c.clean_reference_image_uri = old.clean_reference_image_uri
        c.source_models, c.pipeline_version = old.source_models, old.pipeline_version
        for field in ("native_image_width", "native_image_height", "working_image_width", "working_image_height", "used_native_image", "resolution_mode"):
            setattr(c, field, getattr(old, field))
        for event in c.audit_log:
            if event.audit_session_id != c.audit_session_id or event.view != c.view:
                raise HTTPException(422, "Review event belongs to a different view")
            event.reviewer_id = user_id
            if old.source_models:
                event.source_models = old.source_models
        human = {e.proposal_id for e in c.audit_log if e.event_type.value in HUMAN_EVENTS and e.reason not in MODEL_REASONS}
        deleted = {e.proposal_id for e in c.audit_log if e.event_type.value == "box_deleted" and e.reason not in MODEL_REASONS}
        originals = {p.proposal_id: p for p in old.proposals}
        ids = {p.proposal_id for p in c.proposals}
        if len(ids) != len(c.proposals) or not (set(originals) - ids) <= deleted:
            raise HTTPException(422, "Missing review proposals require explicit deletion events")
        for p in c.proposals:
            prior = originals.get(p.proposal_id)
            if not prior and not any(e.proposal_id == p.proposal_id and e.event_type.value == "box_added" for e in c.audit_log):
                raise HTTPException(422, "New proposals require an explicit manual-box event")
            # Never let a snapshot opt itself into model auto-resolution or grade eligibility.
            vlm = dict(prior.vlm or {}) if prior else {"model": "human", "mode": "combined", "parsed": True}
            evidence = dict(vlm.get("evidence") or {})
            verified = p.proposal_id in human
            evidence["human_verified"] = verified
            vlm["evidence"] = evidence
            p.vlm = vlm
            custom = p.family == "custom" or p.training_excluded or any(
                (e.before and e.before.family == "custom") or (e.after and e.after.family == "custom")
                for e in c.audit_log if e.proposal_id == p.proposal_id
            )
            if custom:
                p.training_excluded = True
                evidence["grade_eligible"] = False
                evidence["training_eligible"] = False
            if prior:
                p.original_polygon = prior.original_polygon
                p.original_bbox, p.original_family, p.original_status = prior.original_bbox, prior.original_family, prior.original_status
                p.original_severity_band = prior.original_severity_band
                p.original_vlm_notes = prior.original_vlm_notes
                p.original_vlm_review_reasons = prior.original_vlm_review_reasons
                p.source, p.consensus_group_id = prior.source, prior.consensus_group_id
                p.proposal_sources, p.proposal_source_count = prior.proposal_sources, prior.proposal_source_count
                p.fused_group_size, p.dino = prior.fused_group_size, prior.dino
            else:
                p.source, p.proposal_sources, p.proposal_source_count = "manual", ["manual"], 1
                p.consensus_group_id, p.fused_group_size, p.dino = None, None, None
            auto = evidence.get("audit_auto_resolved") is True
            if p.status.value == "accepted" and (structural_kind(p.family) or counted_kind(p.family)):
                p.severity_band = reviewed_band(p.family, p.severity_band, p.defect_count)
                if p.family == "detached_cover":
                    p.severity_band = None
                if auto:
                    evidence["qa_sample"] = True
            spot = auto and evidence.get("qa_sample") is True
            if auto and not spot and not review_everything and not verified:
                continue
            total += 1
            projected = any(e.proposal_id == p.proposal_id and e.reason in MODEL_REASONS for e in c.audit_log)
            unresolved = ((spot or (auto and review_everything) or (not auto and projected)) and not verified)
            unresolved = unresolved or p.status.value not in {"accepted", "rejected"}
            unresolved = unresolved or (p.status.value == "accepted" and p.family != "custom" and not valid_answer(p.family, p.severity_band, p.attachment_state))
            unresolved = unresolved or (p.family == "custom" and not (p.reviewer_note or "").strip())
            unresolved = unresolved or (p.status.value == "rejected" and (p.rejection_reason not in {reason.value for reason in AuditRejectionReason}
                or (p.rejection_reason == "other" and not (p.reviewer_note or "").strip())))
            if p.rejection_reason == "rejected_duplicate":
                canonical = next((item for item in c.proposals if item.proposal_id == p.canonical_duplicate_proposal_id), None)
                unresolved = unresolved or p.duplicate_resolution != "linked" or (
                    p.canonical_duplicate_audit_session_id != c.audit_session_id
                    or canonical is None or canonical.proposal_id == p.proposal_id
                    or canonical.status.value != "accepted"
                )
            if unresolved:
                blockers.append(p.proposal_id)
            else:
                reviewed += 1
    return blockers, reviewed, total


def _adopt_served_ranges(cases, previous):
    """Older native editors send the served case plus an explicit band edit.

    Only a new human choice under this guide can mark a partial size. Never
    infer a complete split, area loss or detachment from an ordinal band.
    """
    guide = load_guide()
    saved = {e.get("event_id") for c in previous.get("cases", []) for e in c.get("auditLog", [])}
    for c in cases:
        if c.severity_guide != guide["version"]:
            continue
        edits = {e.proposal_id: e.after for e in c.audit_log
                 if e.event_type.value == "severity_changed" and e.reason not in MODEL_REASONS
                 and e.event_id not in saved and e.after}
        for p in c.proposals:
            choice = edits.get(p.proposal_id)
            if (choice and choice.family == p.family and choice.severity_band == p.severity_band
                    and p.severity_band and p.attachment_state is None):
                p.attachment_state = guide["kinds"].get(p.family, {}).get("band_state")


def save_review(db, store, user_id, submission_id, body: CaptureAuditSave):
    submission = owned_submission(db, user_id, submission_id)
    if submission.retention_state == "excluded":
        raise HTTPException(409, "Retired reviews are retained as read-only history")
    job = latest_job(db, user_id, submission_id)
    if not job or body.job_id != job.id or job.state != "complete":
        raise HTTPException(409, "Capture processing changed; reload before reviewing")
    record = review_record(db, user_id, submission_id)
    digest = hashlib.sha256(body.model_dump_json().encode()).hexdigest()
    if record and record.last_mutation_id == str(body.mutation_id):
        if record.last_mutation_hash != digest:
            raise HTTPException(409, "Review save identifier was reused with different content")
        return response(record, submission.identity_snapshot, submission)
    if (record.version if record else 0) != body.version or (record and record.job_id == job.id and record.state == "completed"):
        raise HTTPException(409, "Review changed in another browser; reload the saved version before continuing")
    # Canonicalizing fields must not change the digest on a retried request.
    body = body.model_copy(deep=True)
    baseline = initial_cases(db, store, user_id, submission_id, job)
    if record and record.job_id == job.id:
        saved_proposals = {(c["id"], p["id"]): p for c in record.snapshot["cases"] for p in c["proposals"]}
        excluded = {(c["id"], p["id"]) for c in record.snapshot["cases"] for p in c["proposals"]
                    if p.get("trainingExcluded") or p.get("family") == "custom"}
        for c in body.cases:
            for p in c.proposals:
                saved = saved_proposals.get((c.audit_session_id, p.proposal_id), {})
                if saved.get("viewMatch") and "view_match" not in p.model_fields_set and p.status.value == "accepted":
                    raise HTTPException(409, "This review contains flat matches. Update the editor before saving.")
                if p.status.value != "accepted" or p.family == "custom":
                    p.view_match = None
                if saved.get("polygon") and "polygon" not in p.model_fields_set:
                    raise HTTPException(409, "This review contains outlines; refresh the audit page before editing")
                if saved.get("originalPolygon"):
                    p.original_polygon = saved["originalPolygon"]
                    p.original_bbox = saved["originalBbox"]
                if (c.audit_session_id, p.proposal_id) in excluded:
                    p.training_excluded = True
    if body.state == "completed":
        try:
            paper = book_paper((c.page_color.value for c in body.cases), baseline[0].page_color.value if baseline else None)
        except AuditGuideError as exc:
            raise HTTPException(422, str(exc)) from exc
        for c in body.cases:
            c.page_color = PageColor(paper or "unknown")
    _adopt_served_ranges(body.cases, record.snapshot if record and record.job_id == job.id else {})
    blockers, reviewed, total = validate_cases(body.cases, baseline, user_id, submission_id, body.review_everything)
    if body.state == "completed" and blockers:
        raise HTTPException(422, "Required decisions, spot checks, severities, tick counts, sizes, cover attachments, rejection reasons or custom notes remain unresolved")
    if body.selected_case_id is not None and body.selected_case_id not in {c.audit_session_id for c in body.cases}:
        raise HTTPException(422, "Selected view does not belong to this comic")
    snapshot = {"cases": [c.model_dump(mode="json", by_alias=True) for c in body.cases],
                "selected_case_id": body.selected_case_id, "review_everything": body.review_everything,
                "reviewed": reviewed, "total": total}
    if body.state == "completed":
        try:
            review_matches(snapshot["cases"])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    # The time spent only grows: a second browser starts its count from what it was given, and a client
    # that sends none leaves the stored figure alone.
    earlier = (record.snapshot or {}) if record and record.job_id == job.id else {}
    snapshot["_worker_evidence"] = earlier.get("_worker_evidence") or review_evidence(
        [case.model_dump(mode="json", by_alias=True) for case in baseline])
    if earlier.get("_prior_evidence"):
        snapshot["_prior_evidence"] = earlier["_prior_evidence"]
    spent = max([value for value in (earlier.get("active_seconds"), body.active_seconds) if value is not None], default=None)
    if spent is not None:
        snapshot["active_seconds"] = spent
    if body.editor or earlier.get("editor"):
        snapshot["editor"] = body.editor or earlier.get("editor")
    now = datetime.now(timezone.utc)
    values = dict(job_id=job.id, version=body.version + 1, state=body.state, snapshot=snapshot,
                  title=format_comic_title(body.cases[0].title, body.cases[0].issue)[:300], last_mutation_id=str(body.mutation_id),
                  last_mutation_hash=digest, updated_at=now, completed_at=now if body.state == "completed" else None)
    try:
        if record:
            changed = db.execute(update(CaptureAuditReview).where(
                CaptureAuditReview.submission_id == submission_id, CaptureAuditReview.user_id == user_id,
                CaptureAuditReview.version == body.version,
            ).values(**values)).rowcount
            if changed != 1:
                db.rollback()
                raise HTTPException(409, "Review changed in another browser; reload before continuing")
        else:
            db.add(CaptureAuditReview(submission_id=submission_id, user_id=user_id, **values))
        if body.state == "completed":
            promote_completed_capture_review(
                db,
                submission=submission,
                cases=body.cases,
                completed_at=now,
            )
            db.flush()
            sync_completed_capture_collection(db, store, submission_id=submission_id, user_id=user_id)
        db.commit()
    except (CaptureAuditPromotionError, ValueError) as exc:
        db.rollback()
        raise HTTPException(409, "Completed audit could not be safely saved to review and collection") from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Review changed in another browser; reload before continuing") from exc
    return response(review_record(db, user_id, submission_id), submission.identity_snapshot, submission)
