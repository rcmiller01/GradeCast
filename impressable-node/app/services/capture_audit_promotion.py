"""Transactional promotion of completed capture reviews into audit/RL tables.

The capture queue snapshot remains the resumable product record.  This module
materializes its completed state into the normalized audit tables without
changing grades, images, or gold eligibility.  Callers own the transaction.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models.audit import AuditEventCreate, AuditEventType, AuditProposalUpsert
from app.models.capture_audit import CaptureAuditCase
from app.models.db_models import (
    AuditEvent,
    AuditProposal,
    AuditSession,
    CaptureAuditReview,
    CaptureJob,
    CaptureSubmission,
)


class CaptureAuditPromotionError(ValueError):
    """A completed review cannot be safely projected without ambiguity."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _json(model: Any) -> dict[str, Any]:
    return model.model_dump(mode="json", by_alias=False)


def _proposal_vlm_payload(proposal: AuditProposalUpsert) -> dict[str, Any] | None:
    payload: dict[str, Any] = dict(proposal.vlm or {})
    evidence = dict(payload.get("evidence") or {})
    if proposal.rejection_reason:
        evidence["rejection_reason"] = proposal.rejection_reason
    if (
        proposal.family == "custom"
        or proposal.original_family == "custom"
        or proposal.training_excluded
    ):
        evidence.update(
            training_excluded=True,
            training_eligible=False,
            grade_eligible=False,
        )
    if proposal.source is not None:
        evidence.setdefault("source", proposal.source)
    if proposal.consensus_group_id is not None:
        evidence.setdefault("consensus_group_id", proposal.consensus_group_id)
    if proposal.proposal_sources:
        evidence.setdefault("proposal_sources", list(proposal.proposal_sources))
    if proposal.proposal_source_count is not None:
        evidence.setdefault("proposal_source_count", proposal.proposal_source_count)
    elif proposal.proposal_sources:
        evidence.setdefault("proposal_source_count", len(proposal.proposal_sources))
    if proposal.fused_group_size is not None:
        evidence.setdefault("fused_group_size", proposal.fused_group_size)
    if proposal.dino is not None:
        evidence.setdefault("dino", proposal.dino)
    if proposal.vlm_review_reasons:
        vlm_evidence = dict(evidence.get("vlm") or {})
        vlm_evidence.setdefault("review_reasons", list(proposal.vlm_review_reasons))
        evidence["vlm"] = vlm_evidence
    if evidence:
        payload["evidence"] = evidence
    return payload or None


def _legacy_update_event_type(event: AuditEventCreate) -> str:
    before, after = event.before, event.after
    if after and after.proposal_exists is False:
        return AuditEventType.BOX_DELETED.value
    if not before or not after:
        return AuditEventType.DEFECT_RESET.value
    if before.family != after.family:
        return AuditEventType.FAMILY_CHANGED.value
    if before.severity_band != after.severity_band:
        return AuditEventType.SEVERITY_CHANGED.value
    if before.bbox != after.bbox:
        return AuditEventType.BBOX_RESIZED.value
    if before.vlm_notes != after.vlm_notes:
        return AuditEventType.VLM_NOTES_EDITED.value
    if before.reviewer_note != after.reviewer_note:
        return AuditEventType.QA_NOTE_EDITED.value
    if before.status != after.status and after.status is not None:
        return {
            "accepted": AuditEventType.PROPOSAL_ACCEPTED.value,
            "rejected": AuditEventType.PROPOSAL_REJECTED.value,
            "needs_review": AuditEventType.PROPOSAL_MARKED_REVIEW.value,
            "pending": AuditEventType.PROPOSAL_MARKED_PENDING.value,
        }.get(after.status.value, AuditEventType.DEFECT_RESET.value)
    return AuditEventType.DEFECT_RESET.value


def _storage_event_type(event: AuditEventCreate) -> str:
    if event.event_type == AuditEventType.LEGACY_PROPOSAL_REMOVED:
        return AuditEventType.BOX_DELETED.value
    if event.event_type == AuditEventType.LEGACY_PROPOSAL_UPDATED:
        return _legacy_update_event_type(event)
    return event.event_type.value


def _upsert_session(
    db: Session,
    *,
    user_id: str,
    submission_id: str,
    case: CaptureAuditCase,
    completed_at: datetime,
) -> AuditSession:
    session = (
        db.query(AuditSession)
        .filter(AuditSession.audit_session_id == case.audit_session_id)
        .one_or_none()
    )
    if session is not None and session.user_id != user_id:
        raise CaptureAuditPromotionError("Audit session belongs to another account")
    if session is not None and session.submission_id not in (None, submission_id):
        raise CaptureAuditPromotionError("Audit session belongs to another submission")
    if session is None:
        session = AuditSession(
            user_id=user_id,
            audit_session_id=case.audit_session_id,
            created_at_client=case.created_at_client or completed_at,
        )
        db.add(session)

    session.submission_id = submission_id
    session.collection_item_id = case.collection_item_id
    session.gcd_issue_id = case.gcd_issue_id
    session.rl_group_id = case.rl_group_id
    session.rl_group_index = case.rl_group_index
    session.rl_group_size = case.rl_group_size
    session.title = case.title
    session.issue = case.issue
    session.view = case.view.value
    session.comic_metadata = _json(case.metadata) if case.metadata else None
    session.metadata_edits = [item.model_dump(mode="json") for item in case.metadata_edits]
    session.image_url = case.image_url
    session.reference_label = case.reference_label
    session.submitted_cover_image_uri = case.submitted_cover_image_uri
    session.clean_reference_image_uri = case.clean_reference_image_uri
    session.pipeline_version = case.pipeline_version
    session.source_models = _json(case.source_models) if case.source_models else None
    session.page_color = case.page_color.value
    session.reviewer_id = user_id
    session.sync_state = "synced"
    session.status = "complete"
    session.updated_at_client = case.updated_at_client or completed_at
    session.updated_at = _now()
    db.flush()
    return session


def _upsert_proposals(
    db: Session,
    *,
    user_id: str,
    case: CaptureAuditCase,
    completed_at: datetime,
) -> int:
    current_ids = {proposal.proposal_id for proposal in case.proposals}
    if len(current_ids) != len(case.proposals):
        raise CaptureAuditPromotionError("Completed audit contains duplicate proposals")

    existing = {
        row.proposal_id: row
        for row in db.query(AuditProposal)
        .filter(AuditProposal.audit_session_id == case.audit_session_id)
        .all()
    }
    deleted_ids = {
        event.proposal_id
        for event in case.audit_log
        if event.proposal_id
        and _storage_event_type(event) == AuditEventType.BOX_DELETED.value
    }
    stale_ids = set(existing) - current_ids
    if stale_ids - deleted_ids:
        raise CaptureAuditPromotionError(
            "Normalized proposal is absent without an explicit deletion event"
        )
    for proposal_id in stale_ids:
        db.delete(existing[proposal_id])

    for order, proposal in enumerate(case.proposals):
        row = existing.get(proposal.proposal_id)
        if row is not None and row.user_id != user_id:
            raise CaptureAuditPromotionError("Audit proposal belongs to another account")
        if row is None:
            row = AuditProposal(
                user_id=user_id,
                audit_session_id=case.audit_session_id,
                proposal_id=proposal.proposal_id,
            )
            db.add(row)
        row.proposal_order = order
        row.family = proposal.family
        row.original_family = proposal.original_family
        row.severity_band = proposal.severity_band
        row.original_severity_band = proposal.original_severity_band
        row.polygon = proposal.polygon
        row.original_polygon = proposal.original_polygon
        row.bbox = proposal.bbox
        row.original_bbox = proposal.original_bbox
        row.status = proposal.status.value
        row.rejection_reason = proposal.rejection_reason
        row.duplicate_resolution = proposal.duplicate_resolution
        row.canonical_duplicate_audit_session_id = proposal.canonical_duplicate_audit_session_id
        row.canonical_duplicate_proposal_id = proposal.canonical_duplicate_proposal_id
        row.original_status = (
            proposal.original_status.value if proposal.original_status else None
        )
        row.source = proposal.source
        row.pressability = proposal.pressability
        row.color_break = proposal.color_break
        row.defect_count = proposal.defect_count
        row.attachment_state = proposal.attachment_state
        row.dino = proposal.dino
        row.vlm = _proposal_vlm_payload(proposal)
        row.vlm_notes = proposal.vlm_notes
        row.original_vlm_notes = proposal.original_vlm_notes
        row.vlm_review_reasons = list(proposal.vlm_review_reasons)
        row.original_vlm_review_reasons = list(
            proposal.original_vlm_review_reasons or proposal.vlm_review_reasons
        )
        row.reviewer_note = proposal.reviewer_note
        row.updated_at_client = proposal.updated_at_client or completed_at
        row.updated_at = _now()
    db.flush()
    return len(case.proposals)


def _store_events(
    db: Session,
    *,
    user_id: str,
    case: CaptureAuditCase,
) -> tuple[int, int]:
    inserted = skipped = 0
    for raw_event in case.audit_log:
        event = raw_event.model_copy(update={"reviewer_id": user_id})
        payload = _json(event)
        existing = (
            db.query(AuditEvent)
            .filter(
                or_(
                    AuditEvent.event_id == event.event_id,
                    AuditEvent.client_event_id == event.client_event_id,
                )
            )
            .one_or_none()
        )
        if existing is not None:
            if (
                existing.user_id != user_id
                or existing.audit_session_id != case.audit_session_id
                or existing.request_payload != payload
            ):
                raise CaptureAuditPromotionError("Audit event idempotency conflict")
            skipped += 1
            continue
        db.add(
            AuditEvent(
                user_id=user_id,
                event_id=event.event_id,
                client_event_id=event.client_event_id,
                client_sequence=event.client_sequence,
                audit_session_id=case.audit_session_id,
                collection_item_id=event.collection_item_id,
                gcd_issue_id=event.gcd_issue_id,
                rl_group_id=event.rl_group_id,
                rl_group_index=event.rl_group_index,
                rl_group_size=event.rl_group_size,
                view=event.view.value,
                proposal_id=event.proposal_id,
                event_type=_storage_event_type(event),
                created_at_client=event.created_at_client,
                reviewer_id=user_id,
                online_state=event.online_state.value,
                source_models=_json(event.source_models),
                before_state=_json(event.before) if event.before else None,
                after_state=_json(event.after) if event.after else None,
                reason=event.reason,
                page_color=event.page_color.value,
                display=_json(event.display),
                sync_status="synced",
                conflict_state="none",
                request_payload=payload,
            )
        )
        inserted += 1
    db.flush()
    return inserted, skipped


def promote_completed_capture_review(
    db: Session,
    *,
    submission: CaptureSubmission,
    cases: Iterable[CaptureAuditCase],
    completed_at: datetime,
) -> dict[str, int]:
    """Materialize one completed review; never commits its caller's transaction."""

    if submission.retention_state == "excluded":
        raise CaptureAuditPromotionError("Excluded capture reviews cannot be promoted")

    materialized_cases = list(cases)
    session_ids = {case.audit_session_id for case in materialized_cases}
    if len(materialized_cases) != 5 or len(session_ids) != 5:
        raise CaptureAuditPromotionError("Completed capture audit must contain five views")
    if {case.view.value for case in materialized_cases} != {
        "front_flat",
        "back_flat",
        "front_angled",
        "back_angled",
        "centerfold",
    }:
        raise CaptureAuditPromotionError("Completed capture audit has an invalid view set")

    proposal_count = event_inserted = event_skipped = 0
    for case in materialized_cases:
        _upsert_session(
            db,
            user_id=submission.user_id,
            submission_id=submission.id,
            case=case,
            completed_at=completed_at,
        )
        proposal_count += _upsert_proposals(
            db,
            user_id=submission.user_id,
            case=case,
            completed_at=completed_at,
        )
        inserted, skipped = _store_events(
            db,
            user_id=submission.user_id,
            case=case,
        )
        event_inserted += inserted
        event_skipped += skipped

    submission.retention_state = "audited"
    submission.updated_at = _now()
    db.flush()
    return {
        "sessions": len(materialized_cases),
        "proposals": proposal_count,
        "events_inserted": event_inserted,
        "events_idempotent": event_skipped,
    }


def promote_saved_capture_reviews(
    db: Session,
    *,
    apply: bool,
    limit: int = 100,
    submission_id: str | None = None,
) -> dict[str, Any]:
    """Dry-run or apply promotion for previously completed queue snapshots."""

    if not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    query = (
        db.query(CaptureAuditReview, CaptureSubmission, CaptureJob)
        .join(CaptureSubmission, CaptureSubmission.id == CaptureAuditReview.submission_id)
        .join(CaptureJob, CaptureJob.id == CaptureAuditReview.job_id)
        .filter(CaptureAuditReview.state == "completed", CaptureSubmission.retention_state != "excluded")
        .order_by(CaptureAuditReview.completed_at.asc(), CaptureAuditReview.submission_id.asc())
    )
    if submission_id:
        query = query.filter(CaptureAuditReview.submission_id == submission_id)
    rows = query.limit(limit).all()
    totals = {
        "reviews": len(rows),
        "sessions": 0,
        "proposals": 0,
        "events_inserted": 0,
        "events_idempotent": 0,
        "retention_marked_audited": 0,
    }
    review_rows: list[dict[str, Any]] = []
    for review, submission, job in rows:
        if job.user_id != submission.user_id or job.submission_id != submission.id:
            raise CaptureAuditPromotionError("Completed review has a foreign job link")
        if job.state != "complete":
            raise CaptureAuditPromotionError("Completed review job is not complete")
        cases = [
            CaptureAuditCase.model_validate(value)
            for value in (review.snapshot or {}).get("cases", [])
        ]
        was_audited = submission.retention_state == "audited"
        counts = promote_completed_capture_review(
            db,
            submission=submission,
            cases=cases,
            completed_at=review.completed_at or review.updated_at,
        )
        for key in ("sessions", "proposals", "events_inserted", "events_idempotent"):
            totals[key] += counts[key]
        if not was_audited:
            totals["retention_marked_audited"] += 1
        review_rows.append({"submission_id": submission.id, **counts})

    if apply:
        db.commit()
    else:
        db.rollback()
    return {"applied": apply, **totals, "rows": review_rows}
