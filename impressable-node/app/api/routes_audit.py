"""Human QA audit ingestion endpoints.

These endpoints accept the same append-only event contract used by the React
PWA and future mobile apps. Events are idempotent by ``client_event_id`` and
preserve the full submitted payload for RL/training export.
"""

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.database import get_db
from app.models.audit import (
    AuditGradeLockRequest,
    AuditGradeLockResponse,
    AuditEventState,
    AuditEventCreate,
    AuditEventResponse,
    AuditEventSyncStatus,
    AuditEventType,
    AuditImportRequest,
    AuditImportResponse,
    AuditProposalUpsert,
    AuditSessionResponse,
    AuditSessionUpsert,
)
from app.models.db_models import (
    AuditEvent,
    AuditProposal,
    AuditSession,
    CaptureSubmission,
)
from app.models.premium import MetadataFieldEdit
from app.services.audit_import import build_audit_sessions_from_grading_result
from app.services.audit_grade_lock import AuditGradeLockError, lock_audited_grade
from app.services.experience_memory import record_audit_event_memory
from app.services.proposal_stage_ledger import (
    append_stage_ledger,
    build_audit_import_rows,
    diagnostics_enabled,
)

router = APIRouter(prefix="/audit", tags=["Audit"])
logger = logging.getLogger(__name__)


def _user_id(user: dict) -> str:
    return user.get("sub") or user.get("user_id") or "unknown"


def _event_user_id(db: Session, user: dict, event: AuditEventCreate) -> str:
    """Keep local dev audit sessions stable when localhost identity changes.

    Local storage is origin-scoped, so moving the PWA between development
    ports can produce a new anonymous ``X-User-Id`` while retaining/reimporting
    the same globally keyed audit session. Only the explicit development-user
    fallback may inherit that existing owner; authenticated subjects never do.
    """
    requested_user_id = _user_id(user)
    if user.get("sub") or user.get("username") != "dev_user":
        return requested_user_id

    existing = (
        db.query(AuditSession.user_id)
        .filter(AuditSession.audit_session_id == event.audit_session_id)
        .first()
    )
    if existing and existing[0] != requested_user_id:
        logger.info(
            "Reusing dev audit-session owner session=%s requested_user=%s owner=%s",
            event.audit_session_id,
            requested_user_id,
            existing[0],
        )
        return existing[0]
    return requested_user_id


def _json(model) -> Dict[str, Any]:
    return model.model_dump(mode="json", by_alias=False)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _payload_matches(record: AuditEvent, payload: Dict[str, Any]) -> bool:
    existing = record.request_payload or {}
    keys = {
        "event_id",
        "client_event_id",
        "client_sequence",
        "audit_session_id",
        "proposal_id",
        "event_type",
        "created_at_client",
        "before",
        "after",
        "page_color",
    }
    return {key: existing.get(key) for key in keys} == {
        key: payload.get(key) for key in keys
    }


def _idempotent_event_response(
    record: AuditEvent,
) -> AuditEventResponse:
    return AuditEventResponse(
        server_event_id=record.id,
        created_at_server=record.created_at_server,
        sync_status=AuditEventSyncStatus.SYNCED,
        idempotent=True,
        conflict_state=record.conflict_state,
    )


def _find_existing_event(
    db: Session,
    user_id: str,
    event: AuditEventCreate,
) -> Optional[AuditEvent]:
    """Find a prior event by either client or server event UUID.

    Local dev browsers can occasionally retry an already-ingested event after
    their anonymous X-User-Id changes. The UUID payload is still the
    idempotency proof, so prefer same-user matches but allow an exact UUID
    match to return an idempotent response instead of trapping behind a unique
    constraint forever.
    """

    base_filter = or_(
        AuditEvent.client_event_id == event.client_event_id,
        AuditEvent.event_id == event.event_id,
    )
    same_user = (
        db.query(AuditEvent)
        .filter(base_filter, AuditEvent.user_id == user_id)
        .first()
    )
    if same_user:
        return same_user

    return db.query(AuditEvent).filter(base_filter).first()


def _handle_existing_event(
    db: Session,
    record: AuditEvent,
    payload: Dict[str, Any],
) -> AuditEventResponse:
    if not _payload_matches(record, payload):
        # Same event UUID with drifted content: the client mutated its stored
        # snapshot after the original sync (e.g. severity set on a box whose
        # accept event had already landed). The UUID is the idempotency proof
        # and the first-written payload stays the record of truth, so flag the
        # drift for observability but ack instead of trapping the client in a
        # 409 retry loop.
        record.conflict_state = "duplicate_payload_mismatch"
        db.commit()
        logger.info(
            "Acking drifted duplicate audit event event_id=%s server_event_id=%s",
            record.event_id,
            record.id,
        )

    return _idempotent_event_response(record)


def _ensure_session_for_event(
    db: Session,
    user_id: str,
    event: AuditEventCreate,
) -> AuditSession:
    session = (
        db.query(AuditSession)
        .filter(
            AuditSession.audit_session_id == event.audit_session_id,
            AuditSession.user_id == user_id,
        )
        .first()
    )
    if session:
        # Delayed offline events remain in the append-only log, but must not
        # roll back the latest client-visible session metadata.
        if _event_is_current_after_snapshot(
            db,
            user_id,
            event,
            snapshot_time=session.updated_at_client,
        ):
            session.collection_item_id = event.collection_item_id or session.collection_item_id
            session.gcd_issue_id = event.gcd_issue_id or session.gcd_issue_id
            session.rl_group_id = event.rl_group_id or session.rl_group_id
            session.rl_group_index = event.rl_group_index if event.rl_group_index is not None else session.rl_group_index
            session.rl_group_size = event.rl_group_size or session.rl_group_size
            session.view = event.view.value
            session.page_color = event.page_color.value
            session.updated_at_client = event.created_at_client
            session.updated_at = _now()
        return session

    session = AuditSession(
        user_id=user_id,
        audit_session_id=event.audit_session_id,
        collection_item_id=event.collection_item_id,
        gcd_issue_id=event.gcd_issue_id,
        rl_group_id=event.rl_group_id,
        rl_group_index=event.rl_group_index,
        rl_group_size=event.rl_group_size,
        view=event.view.value,
        pipeline_version=event.source_models.policy_version,
        source_models=_json(event.source_models),
        page_color=event.page_color.value,
        reviewer_id=event.reviewer_id,
        sync_state="synced",
        status="active",
        created_at_client=event.created_at_client,
        updated_at_client=event.created_at_client,
    )
    db.add(session)
    db.flush()
    return session


def _session_exists_for_event(
    db: Session,
    user_id: str,
    event: AuditEventCreate,
) -> bool:
    return (
        db.query(AuditSession.id)
        .filter(
            AuditSession.audit_session_id == event.audit_session_id,
            AuditSession.user_id == user_id,
        )
        .first()
        is not None
    )


def _apply_event_to_proposal(
    proposal: AuditProposal,
    event: AuditEventCreate,
) -> None:
    next_state = event.after
    if not next_state:
        return

    if next_state.proposal_exists is False:
        proposal.status = "rejected"
    if next_state.family:
        proposal.family = next_state.family
    if "severity_band" in next_state.model_fields_set:
        proposal.severity_band = next_state.severity_band
    if next_state.bbox:
        proposal.bbox = next_state.bbox
    if "polygon" in next_state.model_fields_set:
        proposal.polygon = next_state.polygon
    if next_state.status:
        proposal.status = next_state.status.value
    if next_state.vlm_notes is not None:
        proposal.vlm_notes = next_state.vlm_notes
    if next_state.vlm_review_reasons is not None:
        proposal.vlm_review_reasons = list(next_state.vlm_review_reasons)
    if next_state.reviewer_note is not None:
        proposal.reviewer_note = next_state.reviewer_note
    if "rejection_reason" in next_state.model_fields_set:
        proposal.rejection_reason = (
            next_state.rejection_reason.value if next_state.rejection_reason else None
        )
    if "duplicate_resolution" in next_state.model_fields_set:
        proposal.duplicate_resolution = (
            next_state.duplicate_resolution.value if next_state.duplicate_resolution else None
        )
    if "canonical_duplicate_audit_session_id" in next_state.model_fields_set:
        proposal.canonical_duplicate_audit_session_id = (
            next_state.canonical_duplicate_audit_session_id
        )
    if "canonical_duplicate_proposal_id" in next_state.model_fields_set:
        proposal.canonical_duplicate_proposal_id = next_state.canonical_duplicate_proposal_id
    proposal.updated_at_client = event.created_at_client
    proposal.updated_at = _now()


def _apply_metadata_edit_to_session(
    session: AuditSession,
    event: AuditEventCreate,
) -> None:
    """Materialize a metadata_field_edited event onto the session row.

    Mirrors ``_apply_event_to_proposal``'s before/after projection convention
    but targets ``AuditSession.comic_metadata``/``metadata_edits`` instead of
    an ``AuditProposal`` row (WO-2026-07-17-C). The edited field/value/source
    ride on ``AuditEventState.metadata_field``/``metadata_value``/
    ``metadata_source`` (additive fields on the existing before/after
    convention), so no parallel payload shape is needed.
    """
    after = event.after
    if not after or not after.metadata_field:
        return

    field = after.metadata_field
    comic_metadata = dict(session.comic_metadata or {})
    comic_metadata[field] = after.metadata_value
    comic_metadata["identity_source"] = "human"
    session.comic_metadata = comic_metadata

    before = event.before
    edit = MetadataFieldEdit(
        field=field,
        original_value=before.metadata_value if before else None,
        original_source=before.metadata_source if before else None,
        new_value=after.metadata_value,
        edited_by="human_qa",
        edited_at=event.created_at_client,
    )
    existing_edits = list(session.metadata_edits or [])
    existing_edits.append(edit.model_dump(mode="json"))
    session.metadata_edits = existing_edits


def _client_event_is_current(
    current: Optional[datetime],
    incoming: datetime,
    *,
    current_sequence: Optional[int] = None,
    current_event_id: Optional[str] = None,
    incoming_sequence: Optional[int] = None,
    incoming_event_id: Optional[str] = None,
) -> bool:
    """Compare client mutations with a deterministic total-order tie-break."""

    if current is None:
        return True

    return _client_event_order_key(
        incoming,
        incoming_sequence,
        incoming_event_id,
    ) > _client_event_order_key(
        current,
        current_sequence,
        current_event_id,
    )


def _client_event_order_key(
    created_at_client: Optional[datetime],
    client_sequence: Optional[int],
    client_event_id: Optional[str],
) -> tuple[datetime, int, str]:
    """Return a timezone-safe order key for new and legacy client events."""

    value = created_at_client or datetime.min.replace(tzinfo=timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    else:
        value = value.astimezone(timezone.utc)
    return (
        value,
        client_sequence if client_sequence is not None else -1,
        (client_event_id or "") if client_sequence is not None else "",
    )


def _latest_prior_event(
    db: Session,
    user_id: str,
    event: AuditEventCreate,
    *,
    proposal_only: bool = False,
) -> Optional[AuditEvent]:
    query = db.query(AuditEvent).filter(
        AuditEvent.audit_session_id == event.audit_session_id,
        AuditEvent.user_id == user_id,
    )
    if proposal_only:
        query = query.filter(AuditEvent.proposal_id == event.proposal_id)
    return (
        query.order_by(
            AuditEvent.created_at_client.desc(),
            AuditEvent.client_sequence.desc().nullslast(),
            AuditEvent.client_event_id.desc(),
        )
        .limit(1)
        .first()
    )


def _event_is_current_after_snapshot(
    db: Session,
    user_id: str,
    event: AuditEventCreate,
    *,
    snapshot_time: Optional[datetime],
    proposal_only: bool = False,
) -> bool:
    """Compare an incoming event against both its snapshot and durable log."""

    current_key = _client_event_order_key(snapshot_time, None, None)
    latest = _latest_prior_event(
        db,
        user_id,
        event,
        proposal_only=proposal_only,
    )
    if latest is not None:
        current_key = max(
            current_key,
            _client_event_order_key(
                latest.created_at_client,
                latest.client_sequence,
                latest.client_event_id,
            ),
        )
    return _client_event_order_key(
        event.created_at_client,
        event.client_sequence,
        event.client_event_id,
    ) > current_key


def _initial_proposal_state(event: AuditEventCreate) -> Optional[AuditEventState]:
    if event.after and event.after.proposal_exists is False and event.before:
        return event.before
    return event.after or event.before


def _proposal_vlm_payload(proposal: AuditProposalUpsert) -> Optional[Dict[str, Any]]:
    payload: Dict[str, Any] = dict(proposal.vlm or {})
    evidence: Dict[str, Any] = {}
    if isinstance(payload.get("evidence"), dict):
        evidence.update(payload["evidence"])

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
        vlm_evidence = evidence.get("vlm")
        if not isinstance(vlm_evidence, dict):
            vlm_evidence = {}
        vlm_evidence.setdefault("review_reasons", list(proposal.vlm_review_reasons))
        evidence["vlm"] = vlm_evidence

    if evidence:
        payload["evidence"] = evidence
    return payload or None


def _legacy_update_event_type(event: AuditEventCreate) -> str:
    before = event.before
    after = event.after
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
    if before.status != after.status:
        if after.status == "accepted":
            return AuditEventType.PROPOSAL_ACCEPTED.value
        if after.status == "rejected":
            return AuditEventType.PROPOSAL_REJECTED.value
        if after.status == "needs_review":
            return AuditEventType.PROPOSAL_MARKED_REVIEW.value
        if after.status == "pending":
            return AuditEventType.PROPOSAL_MARKED_PENDING.value
    return AuditEventType.DEFECT_RESET.value


def _storage_event_type(event: AuditEventCreate) -> str:
    if event.event_type == AuditEventType.LEGACY_PROPOSAL_REMOVED:
        return AuditEventType.BOX_DELETED.value
    if event.event_type == AuditEventType.LEGACY_PROPOSAL_UPDATED:
        return _legacy_update_event_type(event)
    return event.event_type.value


def _event_can_create_missing_proposal(event: AuditEventCreate) -> bool:
    return event.event_type in {
        AuditEventType.BOX_ADDED,
        AuditEventType.PROPOSAL_IMPORTED_FROM_MODEL,
    }


def _should_orphan_missing_proposal_event(
    db: Session,
    user_id: str,
    event: AuditEventCreate,
    *,
    session_existed: bool,
) -> bool:
    if not session_existed or not event.proposal_id:
        return False
    if _event_can_create_missing_proposal(event):
        return False

    proposal_exists = (
        db.query(AuditProposal.id)
        .filter(
            AuditProposal.audit_session_id == event.audit_session_id,
            AuditProposal.proposal_id == event.proposal_id,
            AuditProposal.user_id == user_id,
        )
        .first()
        is not None
    )
    if proposal_exists:
        return False

    storage_event_type = _storage_event_type(event)
    if storage_event_type == AuditEventType.BOX_DELETED.value:
        return True

    prior_delete = (
        db.query(AuditEvent.id)
        .filter(
            AuditEvent.audit_session_id == event.audit_session_id,
            AuditEvent.proposal_id == event.proposal_id,
            AuditEvent.user_id == user_id,
            AuditEvent.event_type == AuditEventType.BOX_DELETED.value,
        )
        .first()
    )
    return prior_delete is not None


def _ensure_proposal_for_event(
    db: Session,
    user_id: str,
    event: AuditEventCreate,
) -> Optional[AuditProposal]:
    if not event.proposal_id:
        return None

    proposal = (
        db.query(AuditProposal)
        .filter(
            AuditProposal.audit_session_id == event.audit_session_id,
            AuditProposal.proposal_id == event.proposal_id,
            AuditProposal.user_id == user_id,
        )
        .first()
    )
    if not proposal:
        state = _initial_proposal_state(event)
        proposal = AuditProposal(
            user_id=user_id,
            audit_session_id=event.audit_session_id,
            proposal_id=event.proposal_id,
            family=state.family if state and state.family else None,
            original_family=event.before.family if event.before else None,
            severity_band=state.severity_band if state else None,
            original_severity_band=event.before.severity_band if event.before else None,
            bbox=state.bbox if state and state.bbox else None,
            original_bbox=event.before.bbox if event.before else None,
            polygon=state.polygon if state else None,
            original_polygon=event.before.polygon if event.before else None,
            status=(state.status.value if state and state.status else "pending"),
            original_status=(event.before.status.value if event.before and event.before.status else None),
            source="dino_vlm",
            vlm_review_reasons=(
                list(state.vlm_review_reasons)
                if state and state.vlm_review_reasons is not None
                else None
            ),
            original_vlm_review_reasons=(
                list(event.before.vlm_review_reasons)
                if event.before and event.before.vlm_review_reasons is not None
                else None
            ),
            rejection_reason=(
                state.rejection_reason.value
                if state and state.rejection_reason
                else None
            ),
            duplicate_resolution=(
                state.duplicate_resolution.value
                if state and state.duplicate_resolution
                else None
            ),
            canonical_duplicate_audit_session_id=(
                state.canonical_duplicate_audit_session_id if state else None
            ),
            canonical_duplicate_proposal_id=(
                state.canonical_duplicate_proposal_id if state else None
            ),
            updated_at_client=event.created_at_client,
        )
        db.add(proposal)
        db.flush()

    if _event_is_current_after_snapshot(
        db,
        user_id,
        event,
        # Proposal event projection is ordered against the append-only log.
        # Imported snapshots can carry synthetic wall-clock timestamps that
        # are later than a subsequently authored first audit event.
        snapshot_time=None,
        proposal_only=True,
    ):
        _apply_event_to_proposal(proposal, event)
    return proposal


def _upsert_proposal(
    db: Session,
    user_id: str,
    audit_session_id: str,
    proposal: AuditProposalUpsert,
    proposal_order: int,
) -> AuditProposal:
    record = (
        db.query(AuditProposal)
        .filter(
            AuditProposal.audit_session_id == audit_session_id,
            AuditProposal.proposal_id == proposal.proposal_id,
            AuditProposal.user_id == user_id,
        )
        .first()
    )
    if not record:
        record = AuditProposal(
            user_id=user_id,
            audit_session_id=audit_session_id,
            proposal_id=proposal.proposal_id,
        )
        db.add(record)
    elif not _client_event_is_current(
        record.updated_at_client,
        proposal.updated_at_client,
    ):
        # A full-session snapshot can arrive after an event batch while still
        # describing an older client state.  Do not let that stale payload
        # overwrite a newer accepted/rejected decision already projected from
        # the append-only event log.
        return record

    if record.polygon and "polygon" not in proposal.model_fields_set:
        raise HTTPException(409, "This review contains outlines; refresh the audit page before editing")

    record.proposal_order = proposal_order
    record.family = proposal.family
    record.original_family = proposal.original_family
    record.severity_band = proposal.severity_band
    record.original_severity_band = proposal.original_severity_band
    record.bbox = proposal.bbox
    record.original_bbox = proposal.original_bbox
    record.polygon = proposal.polygon
    record.original_polygon = proposal.original_polygon
    record.status = proposal.status.value
    record.original_status = (
        proposal.original_status.value if proposal.original_status else None
    )
    record.source = proposal.source
    record.pressability = proposal.pressability
    record.color_break = proposal.color_break
    record.defect_count = proposal.defect_count
    record.attachment_state = proposal.attachment_state
    record.dino = proposal.dino
    record.vlm = _proposal_vlm_payload(proposal)
    record.vlm_notes = proposal.vlm_notes
    record.original_vlm_notes = proposal.original_vlm_notes
    record.vlm_review_reasons = list(proposal.vlm_review_reasons)
    record.original_vlm_review_reasons = list(
        proposal.original_vlm_review_reasons or proposal.vlm_review_reasons
    )
    record.reviewer_note = proposal.reviewer_note
    record.rejection_reason = (
        proposal.rejection_reason.value if proposal.rejection_reason else None
    )
    record.duplicate_resolution = (
        proposal.duplicate_resolution.value if proposal.duplicate_resolution else None
    )
    record.canonical_duplicate_audit_session_id = (
        proposal.canonical_duplicate_audit_session_id
    )
    record.canonical_duplicate_proposal_id = proposal.canonical_duplicate_proposal_id
    record.updated_at_client = proposal.updated_at_client
    record.updated_at = _now()
    return record


def _validate_canonical_duplicate_reference(
    db: Session,
    *,
    user_id: str,
    source_audit_session_id: str,
    source_proposal_id: Optional[str],
    duplicate_resolution: Optional[str],
    canonical_audit_session_id: Optional[str],
    canonical_proposal_id: Optional[str],
) -> None:
    if duplicate_resolution != "linked":
        return
    if canonical_audit_session_id != source_audit_session_id:
        raise HTTPException(
            status_code=409,
            detail="Rejected duplicates must reference an accepted proposal in the same audit session",
        )
    if canonical_proposal_id == source_proposal_id:
        raise HTTPException(status_code=409, detail="A rejected duplicate cannot reference itself")
    canonical = (
        db.query(AuditProposal)
        .filter(
            AuditProposal.user_id == user_id,
            AuditProposal.audit_session_id == canonical_audit_session_id,
            AuditProposal.proposal_id == canonical_proposal_id,
        )
        .first()
    )
    if canonical is None or canonical.status != "accepted":
        raise HTTPException(
            status_code=409,
            detail="Rejected duplicate canonical proposal must exist and be accepted",
        )


def _store_audit_session(
    db: Session,
    user_id: str,
    body: AuditSessionUpsert,
) -> tuple[AuditSession, int, bool]:
    session = (
        db.query(AuditSession)
        .filter(
            AuditSession.audit_session_id == body.audit_session_id,
            AuditSession.user_id == user_id,
        )
        .first()
    )
    idempotent = session is not None

    submission_id = body.submission_id
    if submission_id:
        owned_submission = (
            db.query(CaptureSubmission.id)
            .filter(
                CaptureSubmission.id == submission_id,
                CaptureSubmission.user_id == user_id,
            )
            .first()
        )
        if not owned_submission:
            raise HTTPException(status_code=404, detail="Capture submission not found")
        if session and session.submission_id not in (None, submission_id):
            raise HTTPException(
                status_code=409,
                detail="Audit session is already linked to another submission",
            )
    elif session and session.submission_id:
        submission_id = session.submission_id

    if not session:
        session = AuditSession(
            user_id=user_id,
            audit_session_id=body.audit_session_id,
            created_at_client=body.created_at_client,
        )
        db.add(session)

    session.title = body.title
    session.submission_id = submission_id
    session.issue = body.issue
    session.view = body.view.value
    session.comic_metadata = _json(body.metadata) if body.metadata else None
    session.metadata_edits = (
        [edit.model_dump(mode="json") for edit in body.metadata_edits]
        if body.metadata_edits
        else None
    )
    session.image_url = body.image_url
    session.reference_label = body.reference_label
    session.pipeline_version = body.pipeline_version
    session.source_models = _json(body.source_models) if body.source_models else None
    session.page_color = body.page_color.value
    session.collection_item_id = body.collection_item_id
    session.gcd_issue_id = body.gcd_issue_id
    session.rl_group_id = body.rl_group_id
    session.rl_group_index = body.rl_group_index
    session.rl_group_size = body.rl_group_size
    session.submitted_cover_image_uri = body.submitted_cover_image_uri
    session.clean_reference_image_uri = body.clean_reference_image_uri
    session.reviewer_id = body.reviewer_id
    session.sync_state = "synced"
    session.status = "active"
    session.updated_at_client = body.updated_at_client
    session.updated_at = _now()
    db.flush()

    stored_proposals = [
        _upsert_proposal(db, user_id, body.audit_session_id, proposal, proposal_order)
        for proposal_order, proposal in enumerate(body.proposals)
    ]

    db.flush()
    for proposal in stored_proposals:
        _validate_canonical_duplicate_reference(
            db,
            user_id=user_id,
            source_audit_session_id=body.audit_session_id,
            source_proposal_id=proposal.proposal_id,
            duplicate_resolution=proposal.duplicate_resolution,
            canonical_audit_session_id=proposal.canonical_duplicate_audit_session_id,
            canonical_proposal_id=proposal.canonical_duplicate_proposal_id,
        )

    proposal_count = (
        db.query(AuditProposal)
        .filter(
            AuditProposal.audit_session_id == body.audit_session_id,
            AuditProposal.user_id == user_id,
        )
        .count()
    )
    return session, proposal_count, idempotent


@router.post("/sessions", response_model=AuditSessionResponse)
async def upsert_audit_session(
    body: AuditSessionUpsert,
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Create or update an audit session and its proposal snapshot."""
    user_id = _user_id(user)
    try:
        session, proposal_count, idempotent = _store_audit_session(db, user_id, body)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Audit session conflict") from exc

    db.refresh(session)
    return AuditSessionResponse(
        audit_session_id=session.audit_session_id,
        server_session_id=session.id,
        created_at_server=session.created_at,
        updated_at_server=session.updated_at,
        proposal_count=proposal_count,
        idempotent=idempotent,
        metadata=session.comic_metadata,
        metadata_edits=session.metadata_edits or [],
    )


@router.post("/import/grading-result", response_model=AuditImportResponse)
async def import_grading_result_for_audit(
    body: AuditImportRequest,
    persist: bool = True,
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Project a grading result into cover audit sessions/proposals."""
    user_id = _user_id(user)
    try:
        sessions = build_audit_sessions_from_grading_result(body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    server_sessions: list[AuditSessionResponse] = []

    if persist:
        try:
            for session_body in sessions:
                session, proposal_count, idempotent = _store_audit_session(
                    db,
                    user_id,
                    session_body,
                )
                db.flush()
                server_sessions.append(
                    AuditSessionResponse(
                        audit_session_id=session.audit_session_id,
                        server_session_id=session.id,
                        created_at_server=session.created_at,
                        updated_at_server=session.updated_at,
                        proposal_count=proposal_count,
                        idempotent=idempotent,
                        metadata=session.comic_metadata,
                        metadata_edits=session.metadata_edits or [],
                    )
                )
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(status_code=409, detail="Audit import conflict") from exc

    if diagnostics_enabled():
        append_stage_ledger(
            build_audit_import_rows(
                grade_result=body.grade_result,
                audit_sessions=sessions,
                persisted=persist,
            )
        )

    return AuditImportResponse(
        imported_sessions=len(sessions),
        imported_proposals=sum(len(session.proposals) for session in sessions),
        persisted=persist,
        sessions=[
            session.model_dump(mode="json", by_alias=True)
            for session in sessions
        ],
        server_sessions=server_sessions,
    )


@router.post("/grade-lock", response_model=AuditGradeLockResponse)
async def lock_audited_grade_revision(
    body: AuditGradeLockRequest,
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Lock resolved audit proposals and create a confirmed-grade revision.

    This only recalculates grading and pressing ROI from the human-confirmed
    evidence snapshot. It never replays detector or VLM inference.
    """
    user_id = _user_id(user)
    try:
        locked = await lock_audited_grade(
            db,
            user_id=user_id,
            source_grade_record_id=body.source_grade_record_id,
            audit_session_ids=body.audit_session_ids,
            collection_item_id=body.collection_item_id,
        )
        db.commit()
    except AuditGradeLockError as exc:
        db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.exception("Could not lock audited grade record %s", body.source_grade_record_id)
        raise HTTPException(status_code=500, detail="Could not calculate audited grade.") from exc

    return AuditGradeLockResponse(
        grade_record_id=locked.record.id,
        source_grade_record_id=body.source_grade_record_id,
        audit_session_ids=list(body.audit_session_ids),
        version=locked.record.version,
        status=locked.record.status,
        grading_status=locked.result.grading_status or "confirmed_after_audit",
        current_grade=locked.result.current_grade,
        potential_grade=locked.result.potential_grade,
        grade_confidence=locked.result.grade_confidence,
        locked_defect_count=len(
            locked.result.audit_lock.locked_defect_ids
            if locked.result.audit_lock is not None
            else []
        ),
        grade_report=locked.grade_report,
    )


@router.post("/events", response_model=AuditEventResponse)
async def ingest_audit_event(
    body: AuditEventCreate,
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
):
    """Persist one append-only audit event for RL/training feedback."""
    user_id = _event_user_id(db, user, body)
    if idempotency_key and idempotency_key != body.client_event_id:
        raise HTTPException(
            status_code=409,
            detail="Idempotency-Key must match client_event_id",
        )

    payload = _json(body)
    existing = _find_existing_event(db, user_id, body)
    if existing:
        return _handle_existing_event(db, existing, payload)

    session_existed = _session_exists_for_event(db, user_id, body)
    session = _ensure_session_for_event(db, user_id, body)
    if body.event_type == AuditEventType.METADATA_FIELD_EDITED:
        _apply_metadata_edit_to_session(session, body)
    orphaned = _should_orphan_missing_proposal_event(
        db,
        user_id,
        body,
        session_existed=session_existed,
    )
    if orphaned:
        payload = {
            **payload,
            "orphaned": True,
            "orphaned_reason": "missing_proposal",
        }
        logger.info(
            "Acking orphaned audit event event_id=%s session=%s proposal=%s type=%s",
            body.event_id,
            body.audit_session_id,
            body.proposal_id,
            body.event_type.value,
        )
    else:
        proposal = _ensure_proposal_for_event(db, user_id, body)
        if proposal is not None:
            _validate_canonical_duplicate_reference(
                db,
                user_id=user_id,
                source_audit_session_id=body.audit_session_id,
                source_proposal_id=proposal.proposal_id,
                duplicate_resolution=proposal.duplicate_resolution,
                canonical_audit_session_id=proposal.canonical_duplicate_audit_session_id,
                canonical_proposal_id=proposal.canonical_duplicate_proposal_id,
            )

    record = AuditEvent(
        user_id=user_id,
        event_id=body.event_id,
        client_event_id=body.client_event_id,
        client_sequence=body.client_sequence,
        audit_session_id=body.audit_session_id,
        collection_item_id=body.collection_item_id,
        gcd_issue_id=body.gcd_issue_id,
        rl_group_id=body.rl_group_id,
        rl_group_index=body.rl_group_index,
        rl_group_size=body.rl_group_size,
        view=body.view.value,
        proposal_id=body.proposal_id,
        event_type=_storage_event_type(body),
        created_at_client=body.created_at_client,
        reviewer_id=body.reviewer_id,
        online_state=body.online_state.value,
        source_models=_json(body.source_models),
        before_state=_json(body.before) if body.before else None,
        after_state=_json(body.after) if body.after else None,
        reason=body.reason,
        page_color=body.page_color.value,
        display=_json(body.display),
        sync_status="synced",
        conflict_state="none",
        request_payload=payload,
    )
    db.add(record)

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        existing = _find_existing_event(db, user_id, body)
        if existing:
            return _handle_existing_event(db, existing, payload)
        raise HTTPException(status_code=409, detail="Audit event conflict") from exc

    db.refresh(record)
    try:
        record_audit_event_memory(
            body,
            storage_event_type=record.event_type,
            server_event_id=record.id,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not append judge experience memory for %s: %s", record.event_id, exc)
    return AuditEventResponse(
        server_event_id=record.id,
        created_at_server=record.created_at_server,
        sync_status=AuditEventSyncStatus.SYNCED,
        idempotent=False,
        conflict_state=record.conflict_state,
    )


@router.get("/sessions/{audit_session_id}/events")
async def list_audit_session_events(
    audit_session_id: str,
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return the stored event payloads for an audit session."""
    user_id = _user_id(user)
    events = (
        db.query(AuditEvent)
        .filter(
            AuditEvent.audit_session_id == audit_session_id,
            AuditEvent.user_id == user_id,
        )
        .order_by(
            AuditEvent.created_at_client.asc(),
            AuditEvent.client_sequence.asc().nullsfirst(),
            AuditEvent.client_event_id.asc(),
        )
        .all()
    )
    return {
        "audit_session_id": audit_session_id,
        "events": [event.request_payload for event in events],
    }
