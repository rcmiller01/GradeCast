#!/usr/bin/env python3
"""Export completed human audit records from Postgres.

The PWA training export only sees the active IndexedDB workspace. Saved audit
books leave that workspace, so this script builds the same durable training
candidate artifact from the backend audit tables.
"""

import argparse
import csv
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SCRIPT_PATH = Path(__file__).resolve()
REPO_ROOT = _SCRIPT_PATH.parents[2]
NODE_ROOT = _SCRIPT_PATH.parents[1]
if str(NODE_ROOT) not in sys.path:
    sys.path.insert(0, str(NODE_ROOT))

from sqlalchemy import create_engine, exists, inspect
from sqlalchemy.orm import Session, sessionmaker

from app.models.db_models import AuditEvent, AuditProposal, AuditSession, CaptureSubmission, Collection
from app.services import consent
from app.services.calibration_confidence import (
    confidence_from_audit_state,
    confidence_from_mapping,
    has_synthetic_vlm_confidence,
    optional_unit_float,
)
from app.services.experience_memory import SAVE_BOOK_AUTO_ACCEPT_REASON


DEFAULT_OUT_DIR = REPO_ROOT / "artifacts" / "audit_training_exports"
DEFAULT_CALIBRATION_PATH = (
    NODE_ROOT / "app" / "config" / "premium_auto_accept_calibration.json"
)
HUMAN_VERIFICATION_EVENT_TYPES = {
    "proposal_accepted",
    "proposal_rejected",
    "severity_changed",
    "bbox_moved",
    "bbox_resized",
    "family_changed",
    "vlm_notes_edited",
    "qa_note_edited",
}
FIRST_PASS_AUTO_RESOLVE_REASON = "audit_first_pass_auto_resolve"


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _database_url() -> str:
    _load_dotenv(NODE_ROOT / ".env")
    return os.environ.get(
        "DATABASE_URL",
        "postgresql://dev:devpassword@127.0.0.1:5434/comic_grader",
    )


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    return str(value)


def _as_utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _client_order_key(
    created_at_client: datetime | None,
    client_sequence: int | None,
    client_event_id: str | None,
) -> tuple[datetime, int, str]:
    return (
        _as_utc(created_at_client),
        client_sequence if client_sequence is not None else -1,
        (client_event_id or "") if client_sequence is not None else "",
    )


def _event_order_key(event: AuditEvent) -> tuple[datetime, int, str, datetime]:
    """Order SQLite-naive and Postgres-aware event datetimes safely."""
    return (
        *_client_order_key(
            event.created_at_client,
            getattr(event, "client_sequence", None),
            event.client_event_id,
        ),
        _as_utc(event.created_at_server),
    )


def _same_bbox(first: list[Any] | None, second: list[Any] | None) -> bool:
    return bool(first and second and len(first) == len(second) and all(a == b for a, b in zip(first, second)))


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _string_list(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item or "").strip()]


def _optional_unit_float(value: Any) -> float | None:
    return optional_unit_float(value)


def _calibration_confidence_from_evidence(evidence: dict[str, Any]) -> float | None:
    return confidence_from_mapping(evidence)


def _proposal_evidence(proposal: AuditProposal) -> dict[str, Any]:
    vlm = _mapping(proposal.vlm)
    evidence = _mapping(vlm.get("evidence"))
    evidence.setdefault("source", proposal.source)
    evidence.setdefault("proposal_sources", [])
    evidence.setdefault("proposal_source_count", None)
    evidence.setdefault("fused_group_size", None)
    evidence.setdefault("consensus_group_id", None)
    evidence.setdefault("detector_confidence", None)
    evidence.setdefault("pre_fusion_confidence", None)
    evidence.setdefault("post_fusion_confidence", None)
    evidence.setdefault(
        "final_confidence",
        (
            None
            if has_synthetic_vlm_confidence({"vlm": vlm})
            else _optional_unit_float(vlm.get("confidence"))
        ),
    )

    if proposal.dino is not None:
        evidence.setdefault("dino", proposal.dino)

    vlm_evidence = _mapping(evidence.get("vlm"))
    for key in (
        "confidence_adjustment",
        "adjusted_confidence",
        "corrected_from",
        "corrected_class",
        "class_correction_reason",
    ):
        if key in vlm:
            vlm_evidence.setdefault(key, vlm.get(key))
    if vlm_evidence:
        evidence["vlm"] = vlm_evidence
    return evidence


def _review_reasons_from_evidence(evidence: dict[str, Any]) -> list[str]:
    vlm_evidence = _mapping(evidence.get("vlm"))
    return _string_list(vlm_evidence.get("review_reasons"))


def _proposal_vlm_review_reasons(
    proposal: AuditProposal,
    evidence: dict[str, Any] | None = None,
) -> list[str]:
    current = _string_list(getattr(proposal, "vlm_review_reasons", None))
    if current:
        return current
    return _review_reasons_from_evidence(evidence or _proposal_evidence(proposal))


def _proposal_original_vlm_review_reasons(
    proposal: AuditProposal,
    evidence: dict[str, Any] | None = None,
) -> list[str]:
    original = _string_list(getattr(proposal, "original_vlm_review_reasons", None))
    if original:
        return original
    return _proposal_vlm_review_reasons(proposal, evidence)


def _source_models_mapping(value: Any) -> dict[str, Any]:
    return _mapping(value)


def _state_import_run_id(state: dict[str, Any] | None) -> str | None:
    if not isinstance(state, dict):
        return None
    evidence = _mapping(state.get("evidence"))
    value = evidence.get("audit_import_run_id")
    return str(value) if value else None


def _event_import_run_id(event: AuditEvent) -> str | None:
    source_models = _source_models_mapping(event.source_models)
    for value in (
        source_models.get("audit_import_run_id"),
        _state_import_run_id(event.before_state),
        _state_import_run_id(event.after_state),
    ):
        if value:
            return str(value)
    return None


def _delete_event_matches_active_import(
    event: AuditEvent,
    *,
    active_import_run_id: str | None,
) -> bool:
    if not active_import_run_id:
        return True
    event_run_id = _event_import_run_id(event)
    return event_run_id == active_import_run_id


def _state_from_proposal(proposal: AuditProposal) -> dict[str, Any]:
    evidence = _proposal_evidence(proposal)
    state = {
        "proposal_exists": True,
        "bbox": proposal.bbox,
        "family": proposal.family,
        "status": proposal.status,
        "source": proposal.source,
        "confidence": _calibration_confidence_from_evidence(evidence),
        "dino": proposal.dino,
        "vlm": proposal.vlm,
        "evidence": evidence,
        "vlm_notes": proposal.vlm_notes,
        "vlm_review_reasons": _proposal_vlm_review_reasons(proposal, evidence),
        "reviewer_note": proposal.reviewer_note,
        "rejection_reason": proposal.rejection_reason,
        "duplicate_resolution": proposal.duplicate_resolution,
        "canonical_duplicate_audit_session_id": proposal.canonical_duplicate_audit_session_id,
        "canonical_duplicate_proposal_id": proposal.canonical_duplicate_proposal_id,
    }
    severity_band = getattr(proposal, "severity_band", None)
    if severity_band is not None:
        state["severity_band"] = severity_band
    return state


def _original_state_from_proposal(proposal: AuditProposal) -> dict[str, Any]:
    evidence = _proposal_evidence(proposal)
    state = {
        "proposal_exists": True,
        "bbox": proposal.original_bbox,
        "family": proposal.original_family,
        "status": proposal.original_status or "pending",
        "source": proposal.source,
        "confidence": _calibration_confidence_from_evidence(evidence),
        "dino": proposal.dino,
        "vlm": proposal.vlm,
        "evidence": evidence,
        "vlm_notes": proposal.original_vlm_notes,
        "vlm_review_reasons": _proposal_original_vlm_review_reasons(proposal, evidence),
        "reviewer_note": "",
    }
    severity_band = getattr(proposal, "original_severity_band", None)
    if severity_band is not None:
        state["severity_band"] = severity_band
    return state


def _state_from_event(state: dict[str, Any] | None) -> dict[str, Any]:
    state = state or {}
    evidence = _mapping(state.get("evidence"))
    vlm = _mapping(state.get("vlm"))
    review_reasons = _string_list(state.get("vlm_review_reasons"))
    if not review_reasons:
        review_reasons = _review_reasons_from_evidence(evidence)
    exported_state = {
        "proposal_exists": state.get("proposal_exists", True),
        "bbox": state.get("bbox"),
        "family": state.get("family"),
        "status": state.get("status"),
        "source": state.get("source"),
        "confidence": state.get("confidence"),
        "dino": state.get("dino"),
        "vlm": vlm or None,
        "evidence": evidence or None,
        "vlm_notes": state.get("vlm_notes"),
        "vlm_review_reasons": review_reasons,
        "reviewer_note": state.get("reviewer_note"),
    }
    for duplicate_field in (
        "rejection_reason",
        "duplicate_resolution",
        "canonical_duplicate_audit_session_id",
        "canonical_duplicate_proposal_id",
    ):
        if duplicate_field in state:
            exported_state[duplicate_field] = state.get(duplicate_field)
    if state.get("severity_band") is not None:
        exported_state["severity_band"] = state.get("severity_band")
    exported_state["confidence"] = confidence_from_audit_state(exported_state)
    return exported_state


def _latest_event_state_after_snapshot(
    proposal: AuditProposal,
    events: list[AuditEvent],
) -> dict[str, Any] | None:
    """Recover a newer durable event when the mutable proposal snapshot is stale.

    Offline queues can deliver a terminal decision before an older full-session
    sync payload.  The event endpoint correctly retains both records, but an
    old session upsert used to leave the mutable snapshot at ``needs_review``.
    The export must keep the audit trail authoritative for those already saved
    decisions. Client sequence and event ID break timestamp ties so rapid
    offline edits still produce one deterministic final state.
    """
    candidates = [
        event
        for event in events
        if isinstance(event.after_state, dict) and event.after_state
    ]
    if not candidates:
        return None

    latest = max(candidates, key=_event_order_key)
    if not _client_event_is_newer_than_snapshot(
        proposal.updated_at_client,
        latest.created_at_client,
        getattr(latest, "client_sequence", None),
        latest.client_event_id,
    ):
        return None
    return _state_from_event(latest.after_state)


def _client_event_is_newer_than_snapshot(
    snapshot_time: datetime | None,
    event_time: datetime | None,
    event_sequence: int | None = None,
    client_event_id: str | None = None,
) -> bool:
    if event_time is None:
        return False
    if snapshot_time is None:
        return True
    return _client_order_key(
        event_time,
        event_sequence,
        client_event_id,
    ) > _client_order_key(snapshot_time, None, None)


def _final_state_from_proposal_and_events(
    proposal: AuditProposal,
    events: list[AuditEvent],
) -> dict[str, Any]:
    """Export the latest client-visible proposal state without dropping provenance."""
    final = _state_from_proposal(proposal)
    replayed = _latest_event_state_after_snapshot(proposal, events)
    if replayed is None:
        return final

    # Event payloads carry the editable fields but normally omit immutable
    # source/evidence.  Overlay only the values explicitly present so the
    # exported candidate retains its detector and import provenance.
    for field in (
        "proposal_exists",
        "bbox",
        "family",
        "status",
        "severity_band",
        "vlm_notes",
        "vlm_review_reasons",
        "reviewer_note",
        "rejection_reason",
        "duplicate_resolution",
        "canonical_duplicate_audit_session_id",
        "canonical_duplicate_proposal_id",
    ):
        if field in replayed:
            final[field] = replayed[field]
    return final


def _summarize_event(event: AuditEvent) -> dict[str, Any]:
    return {
        "server_event_id": str(getattr(event, "id", "") or "") or None,
        "event_id": event.event_id,
        "client_event_id": event.client_event_id,
        "client_sequence": getattr(event, "client_sequence", None),
        "proposal_id": event.proposal_id,
        "event_type": event.event_type,
        "created_at_client": _iso(event.created_at_client),
        "created_at_server": _iso(getattr(event, "created_at_server", None)),
        "online_state": event.online_state,
        "sync_status": event.sync_status,
        "reason": getattr(event, "reason", None),
        "before": event.before_state,
        "after": event.after_state,
    }


def _deleted_negative_candidates(
    *,
    session: AuditSession,
    base: dict[str, Any],
    session_events: list[AuditEvent],
    events_by_proposal: dict[tuple[str, str], list[AuditEvent]],
    exported_at: str,
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    emitted_proposal_ids: set[str] = set()
    active_import_run_id = str(base.get("audit_import_run_id") or "") or None
    for event in session_events:
        if event.event_type != "box_deleted" or not event.proposal_id:
            continue
        if not _delete_event_matches_active_import(
            event,
            active_import_run_id=active_import_run_id,
        ):
            continue
        if event.proposal_id in emitted_proposal_ids:
            continue
        emitted_proposal_ids.add(event.proposal_id)
        proposal_events = events_by_proposal.get((session.audit_session_id, event.proposal_id), [])
        candidates.append(
            {
                **base,
                "candidate_id": f"{session.audit_session_id}:{event.proposal_id}:deleted",
                "proposal_id": event.proposal_id,
                "training_targets": ["deleted_negative"],
                "original": _state_from_event(event.before_state),
                "final": {"proposal_exists": False},
                "event_ids": [proposal_event.event_id for proposal_event in proposal_events],
                "events": [_summarize_event(proposal_event) for proposal_event in proposal_events],
                "exported_at": exported_at,
            }
        )
    return candidates


_JOB_TITLE_CACHE: dict[str, str] = {}


def _job_store_title(book_key: str) -> str:
    """Last-resort title lookup from the redis job record (comic_title).

    Bulk premium jobs are the only book_key shape stored there; anything else
    (or an unreachable/absent redis) resolves to "" without failing the export.
    """
    if not book_key.startswith("premium_"):
        return ""
    if book_key in _JOB_TITLE_CACHE:
        return _JOB_TITLE_CACHE[book_key]
    title = ""
    try:
        from app.services import job_store

        job = job_store.get_job(book_key) or {}
        title = str(job.get("comic_title") or "").strip()
    except Exception:
        title = ""
    _JOB_TITLE_CACHE[book_key] = title
    return title


def _base_fields(session: AuditSession) -> dict[str, Any]:
    book_key = _book_key(session.audit_session_id)
    source_models = _source_models_mapping(session.source_models)
    return {
        "audit_session_id": session.audit_session_id,
        "audit_session_created_at": _iso(getattr(session, "created_at", None)),
        "audit_session_updated_at": _iso(getattr(session, "updated_at", None)),
        "book_key": book_key,
        "pair_group_key": book_key,
        "collection_item_id": session.collection_item_id,
        "gcd_issue_id": session.gcd_issue_id,
        "rl_group_id": session.rl_group_id,
        "rl_group_index": session.rl_group_index,
        "rl_group_size": session.rl_group_size,
        "title": session.title,
        "issue": session.issue,
        "view": session.view,
        "page_color": session.page_color,
        "image_uri": session.submitted_cover_image_uri or session.image_url,
        "clean_reference_image_uri": session.clean_reference_image_uri,
        "pipeline_version": session.pipeline_version,
        "source_models": session.source_models,
        "resolution_mode": source_models.get("detector_resolution_mode"),
        "audit_import_run_id": source_models.get("audit_import_run_id"),
        "label_source": "human_audit_event_log",
    }


def _proposal_targets(
    proposal: AuditProposal,
    final_state: dict[str, Any],
    events: list[AuditEvent],
) -> list[str]:
    event_types = {event.event_type for event in events}
    targets: set[str] = set()

    if final_state.get("status") == "accepted":
        targets.add("accepted_positive")
    if final_state.get("status") == "rejected":
        if final_state.get("rejection_reason") == "rejected_duplicate":
            targets.add(
                "rejected_duplicate"
                if final_state.get("duplicate_resolution") == "linked"
                else "duplicate_unresolved"
            )
        else:
            targets.add("rejected_negative")
    if final_state.get("status") == "needs_review":
        targets.add("review_deferred")
    if proposal.source == "manual" or "box_added" in event_types:
        targets.add("manual_positive")
    if (
        not _same_bbox(final_state.get("bbox"), proposal.original_bbox)
        or "bbox_moved" in event_types
        or "bbox_resized" in event_types
    ):
        targets.add("localization_correction")
    if final_state.get("family") != proposal.original_family or "family_changed" in event_types:
        targets.add("classification_correction")
    if (
        final_state.get("vlm_notes") != proposal.original_vlm_notes
        or "vlm_notes_edited" in event_types
        or "qa_note_edited" in event_types
    ):
        targets.add("explanation_feedback")

    return sorted(targets)


def _candidate_human_verified(
    *,
    proposal: AuditProposal,
    final_state: dict[str, Any],
    events: list[AuditEvent],
) -> bool:
    evidence = _proposal_evidence(proposal)
    is_auto_resolved = bool(
        evidence.get("audit_auto_accept") is True
        or evidence.get("audit_auto_resolved") is True
    )
    if not is_auto_resolved:
        return True
    for event in events:
        if event.event_type not in HUMAN_VERIFICATION_EVENT_TYPES:
            continue
        if (
            event.event_type == "proposal_accepted"
            and str(event.reason or "").strip() == SAVE_BOOK_AUTO_ACCEPT_REASON
        ):
            continue
        if str(event.reason or "").strip() == FIRST_PASS_AUTO_RESOLVE_REASON:
            continue
        return True
    return False


def _training_tier_eligible(
    candidate: dict[str, Any],
    calibration: dict[str, Any] | None,
) -> bool:
    evidence = _mapping((candidate.get("original") or {}).get("evidence"))
    if evidence.get("auto_accept_training_export_eligible") is True:
        return True
    if not calibration or calibration.get("schema_version") != "premium_auto_accept_calibration.v3":
        return False
    family = str(
        (candidate.get("final") or {}).get("family")
        or (candidate.get("original") or {}).get("family")
        or ""
    ).strip()
    return bool(((calibration.get("families") or {}).get(family) or {}).get(
        "training_export_eligible",
        False,
    ))


def _apply_training_truth_policy(
    candidate: dict[str, Any],
    *,
    include_auto_accepted: bool,
    calibration: dict[str, Any] | None,
) -> dict[str, Any]:
    result = dict(candidate)
    human_verified = bool(candidate.get("human_verified", True))
    tier_eligible = _training_tier_eligible(candidate, calibration)
    result["human_verified"] = human_verified
    result["training_export_eligible"] = bool(
        human_verified or tier_eligible or include_auto_accepted
    )
    if (
        not human_verified
        and not tier_eligible
        and not include_auto_accepted
        and "accepted_positive" in set(candidate.get("training_targets") or [])
    ):
        result["training_targets"] = [
            target
            for target in candidate.get("training_targets") or []
            if target != "accepted_positive"
        ]
        result["excluded_training_targets"] = ["accepted_positive"]
        result["training_truth_exclusion_reason"] = "auto_accepted_not_human_verified"
    return result


def _book_key(audit_session_id: str) -> str:
    return (
        audit_session_id.removeprefix("audit:")
        .removesuffix(":front_flat")
        .removesuffix(":back_flat")
    )


def _session_filter_keys(session: AuditSession) -> set[str]:
    keys = {
        str(session.audit_session_id or ""),
        _book_key(str(session.audit_session_id or "")),
        str(session.collection_item_id or ""),
        str(session.rl_group_id or ""),
    }
    return {key for key in keys if key}


def _split_csv_values(values: list[str] | None) -> set[str]:
    if not values:
        return set()
    parsed: set[str] = set()
    for value in values:
        parsed.update(part.strip() for part in str(value).split(",") if part.strip())
    return parsed


def load_pair_filter_keys(
    path: Path,
    *,
    lanes: set[str] | None = None,
) -> tuple[set[str], dict[str, Any]]:
    keys: set[str] = set()
    holdout_seeds: set[str] = set()
    row_count = 0
    included_rows = 0
    with path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            row_count += 1
            lane = str(row.get("audit_lane") or "").strip()
            if lanes and lane not in lanes:
                continue
            included_rows += 1
            for field in (
                "pair_group_key",
                "premium_job_id",
                "book_key",
                "audit_session_id",
                "collection_item_id",
                "rl_group_id",
            ):
                value = str(row.get(field) or "").strip()
                if value:
                    keys.add(value)
            seed = str(row.get("holdout_seed") or "").strip()
            if seed:
                holdout_seeds.add(seed)
    return keys, {
        "path": str(path),
        "lanes": sorted(lanes or []),
        "row_count": row_count,
        "included_row_count": included_rows,
        "holdout_seeds": sorted(holdout_seeds),
    }


def _should_include_session(
    session: AuditSession,
    *,
    include_keys: set[str] | None,
    exclude_keys: set[str] | None,
) -> bool:
    session_keys = _session_filter_keys(session)
    if include_keys and not (session_keys & include_keys):
        return False
    if exclude_keys and (session_keys & exclude_keys):
        return False
    return True


def build_export(
    db: Session,
    exported_at: str,
    user_id: str | None = None,
    *,
    include_pair_keys: set[str] | None = None,
    exclude_pair_keys: set[str] | None = None,
    filter_metadata: dict[str, Any] | None = None,
    include_auto_accepted: bool = False,
    training_calibration: dict[str, Any] | None = None,
    owner_user_ids: set[str] | None = None,
) -> dict[str, Any]:
    # Retired capture reviews retain evidence, but are excluded from every new
    # candidate export, even when an explicit include-key names the session.
    session_query = db.query(AuditSession).filter(AuditSession.status != "archived").order_by(AuditSession.audit_session_id.asc())
    # Historical offline audit-only snapshots lack capture tables. In the live
    # schema, honor capture exclusion even if another writer changes a session
    # status; ordinary promotion must never undo a retirement admission gate.
    if inspect(db.connection()).has_table(CaptureSubmission.__tablename__):
        excluded_capture = exists().where(
            CaptureSubmission.id == AuditSession.submission_id,
            CaptureSubmission.user_id == AuditSession.user_id,
            CaptureSubmission.retention_state == "excluded",
        )
        session_query = session_query.filter(~excluded_capture)
    proposal_query = db.query(AuditProposal).order_by(AuditProposal.proposal_order.asc(), AuditProposal.proposal_id.asc())
    event_query = db.query(AuditEvent).order_by(
        AuditEvent.created_at_client.asc(),
        AuditEvent.client_sequence.asc().nullsfirst(),
        AuditEvent.client_event_id.asc(),
    )
    if user_id:
        session_query = session_query.filter(AuditSession.user_id == user_id)
        proposal_query = proposal_query.filter(AuditProposal.user_id == user_id)
        event_query = event_query.filter(AuditEvent.user_id == user_id)

    # Training consent (alpha plan M1.6, decision D8): a registered account's audits leave the
    # database as training labels only while that account's latest choice is "yes". The owner's own
    # work and data from before accounts existed are unaffected. See app/services/consent.py.
    without_consent = consent.excluded_from_training(db, owner_user_ids)
    all_sessions = session_query.all()
    skipped_for_consent = [session for session in all_sessions if session.user_id in without_consent]
    sessions = [
        session
        for session in all_sessions
        if session.user_id not in without_consent
        and _should_include_session(
            session,
            include_keys=include_pair_keys,
            exclude_keys=exclude_pair_keys,
        )
    ]
    included_session_ids = {session.audit_session_id for session in sessions}
    proposals_by_session: dict[str, list[AuditProposal]] = defaultdict(list)
    for proposal in proposal_query.all():
        if proposal.audit_session_id in included_session_ids:
            proposals_by_session[proposal.audit_session_id].append(proposal)

    events_by_session: dict[str, list[AuditEvent]] = defaultdict(list)
    events_by_proposal: dict[tuple[str, str], list[AuditEvent]] = defaultdict(list)
    for event in event_query.all():
        if event.audit_session_id not in included_session_ids:
            continue
        events_by_session[event.audit_session_id].append(event)
        if event.proposal_id:
            events_by_proposal[(event.audit_session_id, event.proposal_id)].append(event)

    # Bulk-job audit sessions carry no title of their own; the graded source
    # title (with its slug-encoded grade) lives on the collection item.
    collection_ids = {
        session.collection_item_id
        for session in sessions
        if session.collection_item_id and not (session.title or "").strip()
    }
    collection_titles: dict[str, dict[str, Any]] = {}
    if collection_ids:
        for row in (
            db.query(Collection.id, Collection.title, Collection.issue_number)
            .filter(Collection.id.in_(collection_ids))
            .all()
        ):
            collection_titles[str(row.id)] = {
                "title": row.title,
                "issue": row.issue_number,
            }

    candidates: list[dict[str, Any]] = []
    for session in sessions:
        base = _base_fields(session)
        session_events = events_by_session.get(session.audit_session_id, [])
        # Collection-save events have no proposal id. Preserve them alongside
        # proposal event ids so downstream overlays can prove the full book was
        # durably saved, not merely that individual clicks were observed.
        base["session_event_ids"] = [event.event_id for event in session_events]
        if not (base.get("title") or "").strip():
            fallback = collection_titles.get(str(session.collection_item_id or ""))
            if fallback:
                base["title"] = fallback["title"]
                base["issue"] = base.get("issue") or fallback["issue"]
        if not (base.get("title") or "").strip():
            job_title = _job_store_title(base.get("book_key") or "")
            if job_title:
                base["title"] = job_title
        for proposal in proposals_by_session.get(session.audit_session_id, []):
            proposal_events = events_by_proposal.get((session.audit_session_id, proposal.proposal_id), [])
            final = _final_state_from_proposal_and_events(proposal, proposal_events)
            targets = _proposal_targets(proposal, final, proposal_events)
            if not targets:
                continue
            candidate = {
                    **base,
                    "candidate_id": f"{session.audit_session_id}:{proposal.proposal_id}:current",
                    "proposal_id": proposal.proposal_id,
                    "training_targets": targets,
                    "original": _original_state_from_proposal(proposal),
                    "final": final,
                    "event_ids": [event.event_id for event in proposal_events],
                    "events": [_summarize_event(event) for event in proposal_events],
                    "exported_at": exported_at,
                    "human_verified": _candidate_human_verified(
                        proposal=proposal,
                        final_state=final,
                        events=proposal_events,
                    ),
                }
            candidates.append(
                _apply_training_truth_policy(
                    candidate,
                    include_auto_accepted=include_auto_accepted,
                    calibration=training_calibration,
                )
            )

        candidates.extend(
            _deleted_negative_candidates(
                session=session,
                base=base,
                session_events=session_events,
                events_by_proposal=events_by_proposal,
                exported_at=exported_at,
            )
        )

    status_counts = Counter(
        proposal.status
        for proposals in proposals_by_session.values()
        for proposal in proposals
    )
    event_type_counts = Counter(
        event.event_type
        for events in events_by_session.values()
        for event in events
    )
    resolution_counts = Counter(
        str(session.source_models.get("detector_resolution_mode"))
        for session in sessions
        if isinstance(session.source_models, dict)
        and session.source_models.get("detector_resolution_mode")
    )
    book_counts = Counter(_book_key(session.audit_session_id) for session in sessions)

    return {
        "schema_version": "audit_training_candidates.v1",
        "exported_at": exported_at,
        "source": "audit_postgres_event_log",
        "user_id": user_id,
        "export_filters": filter_metadata or {},
        # Counts only: how much was left out because its account has not agreed to training use.
        "training_consent": {
            "accounts_skipped": len({session.user_id for session in skipped_for_consent}),
            "cases_skipped": len(skipped_for_consent),
        },
        "included_pair_group_keys": sorted(include_pair_keys or []),
        "excluded_pair_group_keys": sorted(exclude_pair_keys or []),
        "case_count": len(sessions),
        "paired_book_count": sum(1 for count in book_counts.values() if count == 2),
        "incomplete_book_keys": sorted(key for key, count in book_counts.items() if count != 2),
        "proposal_count": sum(len(proposals) for proposals in proposals_by_session.values()),
        "event_count": sum(len(events) for events in events_by_session.values()),
        "proposal_status_counts": dict(sorted(status_counts.items())),
        "event_type_counts": dict(sorted(event_type_counts.items())),
        "resolution_mode_counts": dict(sorted(resolution_counts.items())),
        "candidate_count": len(candidates),
        "candidates": candidates,
    }


def filter_candidates_requiring_confidence(
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Return a calibration-primary export containing only scored candidates.

    The legacy audit corpus includes detector proposals whose immutable evidence
    predates confidence provenance.  Filtering at candidate granularity keeps
    every usable audited detector label without pretending an entire session is
    confidence-bearing when only some proposals in it are.
    """
    candidates = list(payload.get("candidates") or [])
    included: list[dict[str, Any]] = []
    excluded_by_family: Counter[str] = Counter()
    excluded_session_ids: set[str] = set()
    for candidate in candidates:
        confidence = confidence_from_audit_state(candidate.get("original") or {})
        if confidence is None:
            confidence = confidence_from_audit_state(candidate.get("final") or {})
        if confidence is not None:
            included.append(candidate)
            continue
        family = str(
            (candidate.get("original") or {}).get("family")
            or (candidate.get("final") or {}).get("family")
            or "unknown"
        ).strip() or "unknown"
        excluded_by_family[family] += 1
        session_id = str(candidate.get("audit_session_id") or "").strip()
        if session_id:
            excluded_session_ids.add(session_id)

    result = dict(payload)
    result["candidates"] = included
    result["candidate_count"] = len(included)
    filters = dict(payload.get("export_filters") or {})
    filters["require_confidence"] = {
        "enabled": True,
        "scope": "candidate",
        "input_candidate_count": len(candidates),
        "included_candidate_count": len(included),
        "excluded_candidate_count": len(candidates) - len(included),
        "excluded_session_count": len(excluded_session_ids),
        "excluded_candidate_count_by_family": dict(sorted(excluded_by_family.items())),
    }
    result["export_filters"] = filters
    return result


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=None, help="Output JSON path. Defaults to artifacts/audit_training_exports/<timestamp>.json")
    parser.add_argument("--user-id", default=None, help="Optional audit user_id filter")
    parser.add_argument(
        "--owner-user-id", action="append", default=None,
        help="An account id that is the owner's own (repeatable). Added to OPERATOR_USER_IDS and DEALER_USER_IDS. "
             "The export stops if there are registered accounts and no owner id is known.",
    )
    parser.add_argument("--exclude-pairs", type=Path, default=None, help="CSV of pair/book keys to exclude from the export")
    parser.add_argument("--exclude-lane", action="append", default=None, help="Audit lane(s) to exclude from --exclude-pairs CSV. Defaults to holdout when --exclude-pairs is set")
    parser.add_argument("--include-pairs", type=Path, default=None, help="CSV of pair/book keys to include in the export")
    parser.add_argument("--include-lane", action="append", default=None, help="Audit lane(s) to include from --include-pairs CSV")
    parser.add_argument(
        "--require-confidence",
        action="store_true",
        help=(
            "Keep only candidates with calibration confidence. Intended for "
            "primary calibration when legacy audit rows predate confidence provenance."
        ),
    )
    parser.add_argument(
        "--calibration",
        type=Path,
        default=DEFAULT_CALIBRATION_PATH,
        help="v3 calibration used to allow training-tier auto-accepted positives",
    )
    parser.add_argument(
        "--include-auto-accepted",
        action="store_true",
        help="Diagnostic override: retain auto-accepted, non-human-verified positives",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    exported_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    safe_timestamp = exported_at.replace(":", "").replace("+", "Z")
    out_path = args.out or DEFAULT_OUT_DIR / f"audit_training_candidates_{safe_timestamp}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    include_pair_keys: set[str] | None = None
    exclude_pair_keys: set[str] | None = None
    filter_metadata: dict[str, Any] = {}
    if args.include_pairs:
        include_lanes = _split_csv_values(args.include_lane)
        include_pair_keys, metadata = load_pair_filter_keys(
            args.include_pairs,
            lanes=include_lanes or None,
        )
        filter_metadata["include_pairs"] = metadata
    if args.exclude_pairs:
        exclude_lanes = _split_csv_values(args.exclude_lane) or {"holdout"}
        exclude_pair_keys, metadata = load_pair_filter_keys(
            args.exclude_pairs,
            lanes=exclude_lanes,
        )
        filter_metadata["exclude_pairs"] = metadata

    engine = create_engine(_database_url())
    training_calibration: dict[str, Any] | None = None
    if args.calibration and args.calibration.exists():
        training_calibration = json.loads(args.calibration.read_text(encoding="utf-8"))
    filter_metadata["training_truth"] = {
        "calibration": str(args.calibration) if args.calibration else None,
        "include_auto_accepted": bool(args.include_auto_accepted),
    }
    from app.core.route_policy import operator_ids

    owner_user_ids = operator_ids() | set(args.owner_user_id or [])
    SessionLocal = sessionmaker(bind=engine)
    with SessionLocal() as db:
        try:
            payload = build_export(
                db,
                exported_at=exported_at,
                user_id=args.user_id,
                include_pair_keys=include_pair_keys,
                exclude_pair_keys=exclude_pair_keys,
                filter_metadata=filter_metadata,
                include_auto_accepted=args.include_auto_accepted,
                training_calibration=training_calibration,
                owner_user_ids=owner_user_ids,
            )
        except consent.OwnerUnknown as exc:
            raise SystemExit(f"{exc} Use --owner-user-id.") from exc
    if args.require_confidence:
        payload = filter_candidates_requiring_confidence(payload)

    out_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    print(json.dumps({
        "out": str(out_path),
        "case_count": payload["case_count"],
        "paired_book_count": payload["paired_book_count"],
        "proposal_count": payload["proposal_count"],
        "event_count": payload["event_count"],
        "candidate_count": payload["candidate_count"],
        "incomplete_book_keys": payload["incomplete_book_keys"],
        "training_consent": payload["training_consent"],
    }, indent=2))


if __name__ == "__main__":
    main()
