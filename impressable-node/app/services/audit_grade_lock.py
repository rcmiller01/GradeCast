"""Build confirmed premium-grade revisions from locked human audit snapshots.

The locked grade is the level table's grade of the boxes the tester kept (alpha plan Track G; Robert,
12 Nov 2026, decision 4: "Yes, wire it now"), read the way round 3 passed on the 97 books: a box kept as
``spine_issue`` ("Spine damage") is graded as ``spine_stress`` (ticks). Today's engine still runs, and its
grade is kept in the record beside the level grade for comparison; nobody is shown it. When the level
grade cannot be worked out the audit is not locked.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Dict, Iterable, Sequence

from sqlalchemy.orm import Session

from app.core.audit_guide import AuditGuideError, book_paper, reviewed_band, scoring_state, valid_answer
from app.core.bbox import VIRTUAL_CANVAS_SIZE, sanitize_virtual_bbox
from app.core.audit_levels import grade_levels
from app.core.level_grading import LevelItem
from app.core.workspace_read_model import GradeCalculator, WorkspaceReadModel
from app.models.db_models import AuditProposal, AuditSession, PremiumGradeRecord
from app.models.premium import (
    AuditLockProvenance,
    DefectEvidence,
    PremiumGradeResult,
    SeverityLevel,
    ViewSlot,
)
from app.services.cross_side_link_shadow import POLICY as CROSS_SIDE_POLICY
from app.services.cross_side_link_shadow import cover_frames, cross_side_link_shadow
from app.services.harness_pipeline import harness_pipeline
from app.services.audit_view_matches import Mark, SIDES, match_observations, review_matches
from app.services.premium_pipeline import classify_proximity_zones, compute_geometry, score_pressing_likelihood

logger = logging.getLogger(__name__)

_CLASS_IDS = {
    "spine_stress": 0,
    "corner_wear": 1,
    "crease_bend": 2,
    "tear_chip": 3,
    "stain": 4,
    "foxing": 5,
    "surface_wear": 6,
    "edge_wear": 6,        # Robert, 13 Nov: its own kind, read as wear by the older engine kept for comparison
    "writing_marking": 7,
    "tape": 8,
    "spine_split": 9,
    "spine_roll": 9,       # offered in the guided audit since 12 Nov (Robert)
    "spine_issue": 9,
    "staple_detached": 10,
    "detached_cover": 11,
    "missing_piece": 12,
    "water_damage": 13,
    "color_fading": 14,
    "staple_issue": 15,
}
_SEVERITY_BY_BAND = {
    1: SeverityLevel.NEGLIGIBLE,
    2: SeverityLevel.MINOR,
    3: SeverityLevel.MODERATE,
    4: SeverityLevel.MAJOR,
    5: SeverityLevel.SEVERE,
}
_UNRESOLVED_STATUSES = {"pending", "needs_review"}
# A box the reviewer kept as a note. The review rules mark it grade-ineligible
# (capture_audit_queue.validate_cases), so a lock lists it and does not grade it.
NOTE_FAMILY = "custom"
# Round 3's reading (the level table scoring rule, round 3), confirmed by Robert on 12 Nov:
# a spine box the tester kept as general "Spine damage" is graded as ticks.
SPINE_ISSUE_READ_AS = "spine_stress"
# A detached cover with no band of its own: off one staple reads as Major, off altogether as Severe.
_BAND_BY_ATTACHMENT_STATE = {"one_staple": 4, "detached": 5, "detached_split": 5}


class AuditGradeLockError(ValueError):
    """A user-facing validation failure while locking audit evidence."""

    def __init__(self, detail: str, *, status_code: int = 409):
        super().__init__(detail)
        self.status_code = status_code


@dataclass(frozen=True)
class AuditGradeLockResult:
    record: PremiumGradeRecord
    result: PremiumGradeResult
    grade_report: Dict[str, object]


async def lock_audited_grade(
    db: Session,
    *,
    user_id: str,
    source_grade_record_id: str,
    audit_session_ids: Sequence[str],
    collection_item_id: str | None = None,
    enrich_pricing: bool = True,
    review_cases: list[dict] | None = None,
    capture_store=None,
) -> AuditGradeLockResult:
    """Create an audited grade revision without replaying visual inference.

    The source record stays intact as the model-run audit trail.  Accepted audit
    proposal snapshots are the only cover defects admitted to the new revision.
    ``enrich_pricing=False`` leaves every price source unasked: the pressing
    recommendation is then scored from severity alone, with no value attached.
    """
    requested_ids = _unique_ids(audit_session_ids)
    if not requested_ids:
        raise AuditGradeLockError("At least one audit session is required.", status_code=422)

    source = (
        db.query(PremiumGradeRecord)
        .filter(
            PremiumGradeRecord.id == source_grade_record_id,
            PremiumGradeRecord.user_id == user_id,
        )
        .first()
    )
    if source is None:
        raise AuditGradeLockError("Source grade record was not found.", status_code=404)
    if source.status == "superseded":
        raise AuditGradeLockError("This provisional grade has already been locked.")

    try:
        source_result = PremiumGradeResult.model_validate(source.grade_result)
    except Exception as exc:
        raise AuditGradeLockError(
            "Source grade record does not contain a replayable premium result.",
            status_code=422,
        ) from exc

    sessions = _load_sessions(db, user_id=user_id, audit_session_ids=requested_ids)
    _validate_sessions(sessions, requested_ids)
    audited_views = {ViewSlot(session.view) for session in sessions}
    _validate_source_coverage(source_result, audited_views)

    proposals = _load_proposals(db, user_id=user_id, sessions=sessions)
    _validate_proposals(proposals)
    try:
        choices = review_matches(review_cases or [])
        if source.submission_id:
            from app.services.capture_alignment import recover_at_lock
            await recover_at_lock(db, capture_store, source, source_result, sessions, proposals, choices)
        locked_defects, scored, matches = _resolve_observations(
            source_result, sessions, proposals, choices)
    except ValueError as exc:
        raise AuditGradeLockError(str(exc), status_code=422) from exc
    active_defects = [defect for defect in locked_defects if not defect.is_duplicate]

    prior_paper = (source.telemetry_snapshot or {}).get("paper") or {}
    original_paper = prior_paper.get("original", source_result.page_quality)
    try:
        # A reopened draft holds the last correction. Clearing it must also work
        # when the original worker had no reading at all.
        effective_paper = book_paper((s.page_color for s in sessions), original_paper)
    except AuditGuideError as exc:
        raise AuditGradeLockError(str(exc), status_code=422) from exc
    # Only mutate the parsed copy. The worker result and earlier locks are immutable.
    source_result.page_quality = effective_paper
    level, level_reading = _level_grade(scored, sessions, active_defects, effective_paper)
    link_shadow = _cross_side_shadow(scored, sessions, active_defects, source_result)
    locked_grade = level.grade
    locked_potential = level.after_pressing.grade if level.after_pressing else level.grade

    pressing = score_pressing_likelihood(active_defects)
    calculator = GradeCalculator()
    calculated = calculator.compute(
        accepted=active_defects,
        comic_id=source_result.comic_id,
        page_quality=source_result.page_quality,
        views_analyzed=len(source_result.views),
        pending_review=0,
        pressing_analysis=pressing,
        warnings=list(source_result.warnings),
        views_processed=len(source_result.views),
    )

    # This enriches the confirmed severity-based pressing recommendation only.
    # It does not perform detector or VLM inference.
    if enrich_pricing:
        await harness_pipeline._enrich_pressing_with_roi(
            pressing=pressing,
            current_grade=locked_grade,
            potential_grade=locked_potential,
            comic_id=source_result.comic_id,
        )

    locked_at = datetime.now(timezone.utc)
    confirmed = source_result.model_copy(deep=True)
    confirmed.defects = locked_defects
    confirmed.defect_count = len(active_defects)
    _replace_view_defects(confirmed, locked_defects, audited_views)
    confirmed.current_grade = locked_grade
    confirmed.potential_grade = locked_potential
    # The level table does not estimate uncertainty or independent dimension scores.
    confirmed.grade_confidence = None
    confirmed.grade_confidence_status = "unavailable_after_audit"
    confirmed.grade_range = None
    confirmed.dimension_scores = {}
    confirmed.pressing = pressing
    confirmed.grading_status = "confirmed_after_audit"
    confirmed.audit_lock = AuditLockProvenance(
        source_grade_record_id=source.id,
        audit_session_ids=requested_ids,
        locked_defect_ids=[defect.id for defect in active_defects],
        locked_at=locked_at,
        locked_by=user_id,
    )

    result_payload = confirmed.model_dump(mode="json")
    revision = PremiumGradeRecord(
        user_id=user_id,
        comic_id=source.comic_id,
        collection_item_id=collection_item_id or source.collection_item_id,
        status="draft",
        grade_result=result_payload,
        current_grade=Decimal(confirmed.current_grade),
        potential_grade=Decimal(confirmed.potential_grade),
        grade_confidence=None,
        model_versions=confirmed.model_versions or source.model_versions or {},
        policy_version=confirmed.policy_version or source.policy_version,
        # The level table's reading of the same audit rides here, beside the grade and outside the
        # result itself. No route that serves a tester reads it.
        telemetry_snapshot={
            **{key: value for key, value in (confirmed.telemetry_snapshot or {}).items() if key != "shadow_level_grade"},
            "level_grade": level_reading,
            "audit_view_matches": matches,
            "paper": {"original": original_paper, "effective": effective_paper,
                      "reviewed": {s.view: s.page_color for s in sessions}},
            # What counting a defect seen on the front and the back once would give (Robert, 14 Nov: shadow it).
            "cross_side_link_shadow": link_shadow,
            # Today's engine on the same boxes, kept for comparison until the fresh run decides; shown to nobody.
            "comparison_metrics": {
                "source": "previous_engine_grade",
                "grade_confidence": calculated.grade_confidence,
                "grade_range": list(calculated.grade_range) if calculated.grade_range else None,
                "dimension_scores": calculated.dimension_scores,
            },
            "previous_engine_grade": {"current_grade": calculated.current_grade or "10.0",
                                      "potential_grade": calculated.potential_grade or "10.0"},
        },
        version=source.version + 1,
        previous_version_id=source.id,
    )
    db.add(revision)
    source.status = "superseded"
    for session in sessions:
        session.status = "complete"
        session.updated_at = locked_at
    db.flush()

    workspace = WorkspaceReadModel.from_result(confirmed).to_dict()
    return AuditGradeLockResult(
        record=revision,
        result=confirmed,
        grade_report=dict(workspace["grade_report"]),
    )


def _level_grade(
    proposals: Sequence[AuditProposal],
    sessions: Sequence[AuditSession],
    active_defects: Sequence[DefectEvidence],
    page_quality: str | None,
):
    """The level table's grade of the audited defects, and the record of how it was read.

    It reads what the audit recorded on each kept box: kind, band, how many defects the box holds, whether
    the colour is broken, and a detached cover's state. A defect counted once by the lock is counted once
    here. A box kept as ``spine_issue`` is read as ticks (``SPINE_ISSUE_READ_AS``). This is the locked
    grade, so when it cannot be worked out the lock stops: no other engine's grade is put in its place.
    """
    try:
        items = [item for _view, _proposal, item in _level_entries(proposals, sessions, active_defects)]
        result = grade_levels(items, page_quality)
    except Exception as exc:  # reported to the tester as a lock that did not happen
        logger.error("level grade could not be worked out: %s: %s", type(exc).__name__, exc)
        raise AuditGradeLockError(
            "the grade could not be worked out from this audit. Nothing was locked; try again, "
            "and report a problem if it keeps happening.", status_code=409) from exc
    pressed = result.after_pressing
    reading = {
        "table_version": result.table_version,
        "grade": result.grade,
        "score": result.score,
        "steps": result.steps,
        "held_by": result.held_by,
        "items": len(items),
        "spine_issue_read_as": SPINE_ISSUE_READ_AS,
        "paper_points": result.paper_points,
        "kinds": [{"kind": line.kind, "level": line.level, "points": line.points} for line in result.kinds],
        "after_pressing": {"grade": pressed.grade, "score": pressed.score, "gain": pressed.gain,
                           "pressed": len(pressed.pressed_ids)} if pressed else None,
        "ungraded": list(result.ungraded),
        "notes": list(result.notes),
    }
    return result, reading


def _level_entries(
    proposals: Sequence[AuditProposal],
    sessions: Sequence[AuditSession],
    active_defects: Sequence[DefectEvidence],
) -> list[tuple[str, AuditProposal, LevelItem]]:
    """Each graded box as (view, proposal, level item): what the level table reads, and what the shadow links."""
    views = {session.audit_session_id: ViewSlot(session.view) for session in sessions}
    active = {(defect.view, defect.id) for defect in active_defects}
    return [
        (
            views[proposal.audit_session_id].value,
            proposal,
            LevelItem(
                id=str(proposal.proposal_id),
                kind=SPINE_ISSUE_READ_AS if str(proposal.family) == "spine_issue" else str(proposal.family),
                band=int(_band(proposal) or 0),
                # A spine-damage box's band already comes from its tick count (Robert, 13 Nov), so the count is
                # not added again: it is one run of ticks at that band.
                count=1 if str(proposal.family) == "spine_issue" else int(proposal.defect_count or 1),
                colour_broken=proposal.color_break,
                state=scoring_state(proposal.family, proposal.attachment_state),
            ),
        )
        for proposal in proposals
        if proposal.status == "accepted"
        and proposal.family != NOTE_FAMILY
        and (views.get(proposal.audit_session_id), proposal.proposal_id) in active
    ]


def _cross_side_shadow(
    proposals: Sequence[AuditProposal],
    sessions: Sequence[AuditSession],
    active_defects: Sequence[DefectEvidence],
    source_result: PremiumGradeResult,
) -> dict:
    """The front/back link shadow for the record. A shadow that fails says so there and never stops the lock."""
    try:
        return cross_side_link_shadow(
            _level_entries(proposals, sessions, active_defects),
            cover_frames(source_result),
            source_result.page_quality,
            grader=grade_levels,
        )
    except Exception as exc:  # noqa: BLE001 - shadow only: recorded, logged, the lock goes on
        logger.warning("cross-side link shadow failed: %s: %s", type(exc).__name__, exc)
        return {"policy": CROSS_SIDE_POLICY, "error": f"{type(exc).__name__}: {exc}"}


def _unique_ids(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(str(value).strip() for value in values if str(value).strip()))


def _load_sessions(
    db: Session,
    *,
    user_id: str,
    audit_session_ids: Sequence[str],
) -> list[AuditSession]:
    return (
        db.query(AuditSession)
        .filter(
            AuditSession.user_id == user_id,
            AuditSession.audit_session_id.in_(audit_session_ids),
        )
        .all()
    )


def _validate_sessions(
    sessions: Sequence[AuditSession],
    requested_ids: Sequence[str],
) -> None:
    found_ids = {session.audit_session_id for session in sessions}
    missing = [session_id for session_id in requested_ids if session_id not in found_ids]
    if missing:
        raise AuditGradeLockError(
            f"Audit session not found: {', '.join(missing)}.", status_code=404
        )
    views = [session.view for session in sessions]
    if len(set(views)) != len(views):
        raise AuditGradeLockError("Only one audit session per cover view can be locked.", status_code=422)
    archived = [session.audit_session_id for session in sessions if session.status == "archived"]
    if archived:
        raise AuditGradeLockError(
            f"Archived audit sessions cannot be locked: {', '.join(archived)}.",
            status_code=422,
        )


def _validate_source_coverage(
    source_result: PremiumGradeResult,
    audited_views: set[ViewSlot],
) -> None:
    uncovered = sorted(
        {
            defect.view.value
            for defect in source_result.defects
            if not defect.is_duplicate and defect.view not in audited_views
        }
    )
    if uncovered:
        raise AuditGradeLockError(
            "Audit lock requires every primary defect view. Missing sessions for: "
            + ", ".join(uncovered)
            + ".",
            status_code=422,
        )


def _load_proposals(
    db: Session,
    *,
    user_id: str,
    sessions: Sequence[AuditSession],
) -> list[AuditProposal]:
    session_ids = [session.audit_session_id for session in sessions]
    return (
        db.query(AuditProposal)
        .filter(
            AuditProposal.user_id == user_id,
            AuditProposal.audit_session_id.in_(session_ids),
        )
        .order_by(AuditProposal.proposal_order.asc(), AuditProposal.created_at.asc())
        .all()
    )


def _band(proposal: AuditProposal) -> int | None:
    return reviewed_band(proposal.family, proposal.severity_band, getattr(proposal, "defect_count", None))


def _validate_proposals(proposals: Sequence[AuditProposal]) -> None:
    unresolved = [proposal.proposal_id for proposal in proposals if proposal.status in _UNRESOLVED_STATUSES]
    if unresolved:
        raise AuditGradeLockError(
            "Resolve every pending proposal before locking: " + ", ".join(unresolved)
        )
    invalid = [
        proposal.proposal_id
        for proposal in proposals
        if proposal.status == "accepted"
        and proposal.family != NOTE_FAMILY
        and (
            not proposal.family
            or not valid_answer(proposal.family, _band(proposal), proposal.attachment_state)
            or not proposal.bbox
        )
    ]
    if invalid:
        raise AuditGradeLockError(
            "Reopen the audit and check family, severity, tick count, size, attachment and box for: " + ", ".join(invalid),
            status_code=422,
        )


def _build_locked_defects(
    source_result: PremiumGradeResult,
    sessions: Sequence[AuditSession],
    proposals: Sequence[AuditProposal],
) -> list[DefectEvidence]:
    originals = {(defect.view, defect.id): defect for defect in source_result.defects}
    dimensions = {
        view.view: (view.image_width, view.image_height)
        for view in source_result.views
        if view.image_width > 0 and view.image_height > 0
    }
    session_views = {session.audit_session_id: ViewSlot(session.view) for session in sessions}
    grouped: dict[str, list[AuditProposal]] = defaultdict(list)
    for proposal in proposals:
        if proposal.status == "accepted" and proposal.family != NOTE_FAMILY:
            grouped[proposal.audit_session_id].append(proposal)

    locked: list[DefectEvidence] = []
    for session_id, accepted in grouped.items():
        view = session_views[session_id]
        image_dimensions = dimensions.get(view)
        if image_dimensions is None:
            raise AuditGradeLockError(
                f"Source grade is missing image dimensions for {view.value}.",
                status_code=422,
            )
        for proposal in accepted:
            locked.append(
                _proposal_to_defect(
                    proposal,
                    view=view,
                    image_dimensions=image_dimensions,
                    original=originals.get((view, proposal.proposal_id)),
                )
            )
    return sorted(locked, key=lambda d: (d.view.value, d.id))


def _resolve_observations(source_result, sessions, proposals, choices=None):
    """Make one scoring copy for the level table, linked reading and visible result."""
    locked = _build_locked_defects(source_result, sessions, proposals)
    views = {s.audit_session_id: s.view for s in sessions}
    marks = [Mark.from_proposal(views[p.audit_session_id], p) for p in proposals
             if p.status == "accepted" and p.family != NOTE_FAMILY]
    sizes = {v.view.value: (v.image_width, v.image_height) for v in source_result.views}
    registrations = (source_result.telemetry_snapshot or {}).get("audit_registrations") or {}
    resolved, trace = match_observations(marks, registrations, sizes, choices)
    counted = {p.key: p for p in resolved}
    for d in locked:
        chosen = counted.get((d.view.value, d.id))
        if chosen is None:
            d.is_duplicate = True
            d.grade_eligible = False
            d.primary_view = ViewSlot(SIDES[d.view.value])
        else:
            band = _BAND_BY_ATTACHMENT_STATE.get(chosen.attachment_state, chosen.severity_band)
            d.severity = _SEVERITY_BY_BAND[band]
            d.color_break = bool(chosen.color_break)
            if d.color_break:
                d.pressing_difficulty = None
    return locked, resolved, trace


def _proposal_to_defect(
    proposal: AuditProposal,
    *,
    view: ViewSlot,
    image_dimensions: tuple[int, int],
    original: DefectEvidence | None,
) -> DefectEvidence:
    family = str(proposal.family or "")
    if family not in _CLASS_IDS:
        raise AuditGradeLockError(
            f"Accepted proposal {proposal.proposal_id} has unsupported family '{family}'.",
            status_code=422,
        )
    band = _band(proposal)
    if family == "detached_cover":
        # The audit asks no severity for this family (a detached cover): its state says how bad it is.
        band = _BAND_BY_ATTACHMENT_STATE.get(proposal.attachment_state)
    if band not in _SEVERITY_BY_BAND or not proposal.bbox:
        raise AuditGradeLockError(
            f"Accepted proposal {proposal.proposal_id} is incomplete.", status_code=422
        )

    defect = original.model_copy(deep=True) if original is not None else DefectEvidence(
        id=proposal.proposal_id,
        defect_type=family,
        class_id=_CLASS_IDS[family],
        view=view,
        bbox=[0.0, 0.0, 1.0, 1.0],
        confidence=_proposal_confidence(proposal),
        detection_source=proposal.source or "human_audit",
    )
    defect.defect_type = family
    defect.class_id = _CLASS_IDS[family]
    defect.view = view
    defect.bbox = _audit_bbox_to_image_bbox(proposal.bbox, image_dimensions)
    x, y, width, height = defect.bbox
    if width <= 0 or height <= 0:
        raise AuditGradeLockError("A kept box has no area. Redraw it before finishing.", status_code=422)
    iw, ih = image_dimensions
    defect.normalized_center = [(x + width / 2) / iw, (y + height / 2) / ih]
    defect.geometry = compute_geometry(defect.bbox, iw, ih)
    defect.proximity_zones = classify_proximity_zones(defect.bbox, iw, ih, view)
    # A worker mask is tied to its original box, which stays in the source record.
    defect.mask_rle = None
    defect.mask_quality_score = None
    defect.severity = _SEVERITY_BY_BAND[band]
    defect.color_break = bool(proposal.color_break)
    defect.grade_eligible = True
    defect.human_confirmed = True
    defect.needs_human_review = False
    defect.human_review_reason_codes = []
    defect.is_duplicate = False
    defect.primary_view = None
    return defect


def _proposal_confidence(proposal: AuditProposal) -> float:
    vlm = proposal.vlm if isinstance(proposal.vlm, dict) else {}
    raw = vlm.get("confidence") if isinstance(vlm, dict) else None
    try:
        return max(0.0, min(1.0, float(raw)))
    except (TypeError, ValueError):
        return 1.0


def _audit_bbox_to_image_bbox(
    bbox: Sequence[float],
    image_dimensions: tuple[int, int],
) -> list[float]:
    x1, y1, x2, y2 = sanitize_virtual_bbox(bbox, size=VIRTUAL_CANVAS_SIZE)
    width, height = image_dimensions
    return [
        round((x1 / VIRTUAL_CANVAS_SIZE) * width, 3),
        round((y1 / VIRTUAL_CANVAS_SIZE) * height, 3),
        round(((x2 - x1) / VIRTUAL_CANVAS_SIZE) * width, 3),
        round(((y2 - y1) / VIRTUAL_CANVAS_SIZE) * height, 3),
    ]


def _replace_view_defects(
    result: PremiumGradeResult,
    defects: Sequence[DefectEvidence],
    audited_views: set[ViewSlot],
) -> None:
    by_view: dict[ViewSlot, list[DefectEvidence]] = defaultdict(list)
    for defect in defects:
        by_view[defect.view].append(defect)
    for view in result.views:
        if view.view in audited_views:
            view.defects = list(by_view[view.view])
