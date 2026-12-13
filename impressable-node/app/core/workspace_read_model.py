"""
Workspace Read Model — clean, filtered projections for the grading UI.

This is a pure read layer: it does not modify any pipeline state.  It takes a
completed (or in-progress) PremiumGradeResult and projects it into five
structured views that map directly to the five UI panels:

    1. MetadataConfirmation   — comic identity; user confirms before proceeding
    2. AcceptedDefectsView    — HIGH + CONFIRMED trust tier only, by family
    3. NotesAndSeveritiesView — rubric severity labels + VLM/Gemma description notes
    4. ReviewRequiredView     — MARGINAL tier detections awaiting human decision
    5. GradeReport            — computed grade with category breakdown + confidence

The read model can be built:
  (a) all-at-once from a completed PremiumGradeResult
  (b) incrementally as pipeline stages complete (partial results safe)

Trust tier is derived from DefectEvidence.consensus_count:
    3  → HIGH      (all three stages agree — strongest signal)
    2  → CONFIRMED (two stages agree)
    ≤1 → MARGINAL  (single-stage detection — needs human review)

Only HIGH and CONFIRMED defects appear in AcceptedDefectsView; only MARGINAL
defects appear in ReviewRequiredView.  The GradeCalculator computes the grade
from accepted defects using the CIL pipeline (DefectMapper → ConditionProfile →
compute_grade_from_profile), falling back to the legacy calculate_grade_from_defects
if the CIL pipeline is unavailable.

Example usage
-------------
    result: PremiumGradeResult = job_store.get_result(job_id)
    ws = WorkspaceReadModel.from_result(result, metadata={"title": "Amazing Spider-Man"})

    # Access projections
    ws.metadata          # MetadataConfirmation
    ws.accepted_defects  # AcceptedDefectsView
    ws.notes             # NotesAndSeveritiesView
    ws.review_required   # ReviewRequiredView
    ws.grade_report      # GradeReport

    # Serialise for API response
    ws.to_dict()
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from app.models.premium import (
    CleanReferenceVLMSignal,
    ComicIssueIdentity,
    CoverIdentityEvidence,
    DefectEvidence,
    IdentityMatchVerdict,
    MetadataFieldEdit,
    PremiumGradeResult,
    SeverityLevel,
    SlabMetadata,
    ViewSlot,
)
from app.core.provenance import ProvenanceHeader

# TrustTier is canonical in trust_engine; import from there instead of defining locally.
# workspace_read_model uses HIGH / CONFIRMED / MARGINAL — all present in trust_engine.TrustTier.
from app.services.trust_engine import TrustTier

if TYPE_CHECKING:  # annotation-only names; the functions import them where they run
    from app.core.defect_mapper import SAHIDetection
    from app.models.analysis import Defect


def _trust_tier(evidence: DefectEvidence) -> TrustTier:
    """Classify a DefectEvidence item into its trust tier."""
    if evidence.consensus_count >= 3:
        return TrustTier.HIGH
    elif evidence.consensus_count >= 2:
        return TrustTier.CONFIRMED
    else:
        return TrustTier.MARGINAL


def _is_accepted(evidence: DefectEvidence) -> bool:
    """Return True if evidence should appear in the accepted defects view."""
    if evidence.is_duplicate:
        return False
    if evidence.human_confirmed:
        return True
    tier = _trust_tier(evidence)
    return tier in (TrustTier.HIGH, TrustTier.CONFIRMED)


def _is_review_required(evidence: DefectEvidence) -> bool:
    """Return True if evidence should appear in the review-required view."""
    if evidence.is_duplicate:
        return False
    if evidence.human_confirmed:
        return False
    return _trust_tier(evidence) == TrustTier.MARGINAL


# ---------------------------------------------------------------------------
# Defect family taxonomy
# ---------------------------------------------------------------------------

_DEFECT_FAMILY: Dict[str, str] = {
    "spine_stress": "spine",
    "spine_split": "spine",
    "spine_issue": "spine",
    "corner_wear": "corner",
    "crease_bend": "crease",
    "tear_chip": "tear",
    "missing_piece": "tear",
    "stain": "stain",
    "foxing": "stain",
    "water_damage": "stain",
    "surface_wear": "surface",
    "color_fading": "surface",
    "tape": "structural",
    "staple_detached": "structural",
    "staple_issue": "structural",
    "detached_cover": "structural",
    "writing_marking": "marking",
}


def _family(defect_type: str) -> str:
    return _DEFECT_FAMILY.get(defect_type, "other")


# ---------------------------------------------------------------------------
# Severity helpers
# ---------------------------------------------------------------------------

_SEVERITY_SCORE: Dict[SeverityLevel, int] = {
    SeverityLevel.NEGLIGIBLE: 1,
    SeverityLevel.MINOR: 3,
    SeverityLevel.MODERATE: 5,
    SeverityLevel.MAJOR: 7,
    SeverityLevel.SEVERE: 10,
}

_SEVERITY_LABEL: Dict[SeverityLevel, str] = {
    SeverityLevel.NEGLIGIBLE: "Trace",
    SeverityLevel.MINOR: "Minor",
    SeverityLevel.MODERATE: "Moderate",
    SeverityLevel.MAJOR: "Major",
    SeverityLevel.SEVERE: "Severe",
}


def _severity_score(level: SeverityLevel) -> int:
    return _SEVERITY_SCORE.get(level, 5)


def _severity_label(level: SeverityLevel) -> str:
    return _SEVERITY_LABEL.get(level, "Moderate")


def _location_description(evidence: DefectEvidence) -> str:
    """Build a human-readable location string from proximity zones and bbox."""
    zones = [z.value.replace("_", " ") for z in evidence.proximity_zones]
    if zones:
        return ", ".join(zones)
    # Fallback: describe position from normalized center
    cx, cy = evidence.normalized_center if len(evidence.normalized_center) >= 2 else (0.5, 0.5)
    h = "left" if cx < 0.33 else ("right" if cx > 0.67 else "center")
    v = "top" if cy < 0.33 else ("bottom" if cy > 0.67 else "middle")
    return f"{v}-{h}"


def _canvas_bbox(evidence: DefectEvidence) -> List[float]:
    """Return [x1, y1, x2, y2] in the frontend's 0-1000 audit canvas space."""
    if len(evidence.bbox) < 4:
        return [0.0, 0.0, 12.0, 12.0]

    x, y, w, h = [float(v) for v in evidence.bbox[:4]]
    cx_norm, cy_norm = (
        evidence.normalized_center
        if len(evidence.normalized_center) >= 2
        else (0.0, 0.0)
    )
    center_x = x + (w / 2.0)
    center_y = y + (h / 2.0)
    img_w = center_x / cx_norm if cx_norm > 0 else 0.0
    img_h = center_y / cy_norm if cy_norm > 0 else 0.0

    if img_w <= 0 or img_h <= 0:
        return [x, y, x + w, y + h]

    def scale_x(value: float) -> float:
        return max(0.0, min(1000.0, (value / img_w) * 1000.0))

    def scale_y(value: float) -> float:
        return max(0.0, min(1000.0, (value / img_h) * 1000.0))

    x1 = scale_x(x)
    y1 = scale_y(y)
    x2 = scale_x(x + w)
    y2 = scale_y(y + h)
    if x2 - x1 < 12:
        x2 = min(1000.0, x1 + 12)
    if y2 - y1 < 12:
        y2 = min(1000.0, y1 + 12)
    return [round(x1, 2), round(y1, 2), round(x2, 2), round(y2, 2)]


# ---------------------------------------------------------------------------
# Dimension → category grouping for grade breakdown
# ---------------------------------------------------------------------------

_DIMENSION_CATEGORY: Dict[str, str] = {
    "surface_integrity": "cosmetic",
    "edge_integrity": "cosmetic",
    "corner_integrity": "cosmetic",
    "structural_integrity": "structural",
    "surface_contamination": "cosmetic",
    "manufacturing_anomalies": "structural",
    "derived.spine_integrity": "structural",
    "derived.staple_condition": "completeness",
}


def _dimension_category(dim: str) -> str:
    return _DIMENSION_CATEGORY.get(dim, "cosmetic")


# ---------------------------------------------------------------------------
# Projection 1: MetadataConfirmation
# ---------------------------------------------------------------------------

class MetadataConfirmation(BaseModel):
    """Comic identity presented for user confirmation before grading proceeds."""

    comic_id: str
    title: Optional[str] = None
    issue_number: Optional[str] = None
    publisher: Optional[str] = None
    year: Optional[str] = None
    variant: Optional[str] = None
    view_type: str = "premium_5_photo"
    views_captured: List[str] = Field(default_factory=list)
    page_quality: Optional[str] = None
    identity: Optional[ComicIssueIdentity] = Field(
        None,
        description=(
            "Full comic issue identity (slab/label/cover OCR or user-submitted; "
            "None when no intake stage populated it). Additive alongside the "
            "flattened title/issue_number/publisher/year fields above."
        ),
    )
    slab_metadata: Optional[SlabMetadata] = None
    metadata_edits: List[MetadataFieldEdit] = Field(default_factory=list)
    cover_identity_evidence: Optional[CoverIdentityEvidence] = None
    identity_match_verdict: Optional[IdentityMatchVerdict] = None
    # Set to True once the user (or auto-confirm logic) verifies identity
    confirmed: bool = False


# ---------------------------------------------------------------------------
# Projection 2: AcceptedDefects
# ---------------------------------------------------------------------------

class AcceptedDefectItem(BaseModel):
    """A single accepted defect — HIGH or CONFIRMED trust tier only."""

    id: str
    defect_type: str
    family: str
    trust_tier: TrustTier
    view: str
    location: str              # human-readable region (zones / position)
    bbox: List[float]
    severity_label: str        # Trace / Minor / Moderate / Major / Severe
    severity_score: int        # 1-10
    confidence: float
    color_break: bool
    depth_assessment: Optional[str] = None
    pressing_difficulty: Optional[str] = None
    detection_sources: List[str] = Field(default_factory=list)
    consensus_group_id: Optional[str] = None
    proposal_sources: List[str] = Field(default_factory=list)
    proposal_source_count: int = 0
    fused_group_size: int = 1
    geometry_snap_applied: bool = False
    geometry_snap_source: Optional[str] = None
    geometry_snap_original_bbox: Optional[List[float]] = None
    geometry_snap_reason: Optional[str] = None
    audit_auto_accept: bool = False
    auto_accept_policy_version: Optional[str] = None
    auto_accept_reason: Optional[str] = None
    auto_accept_accept_rate: Optional[float] = None
    auto_accept_labeled_samples: Optional[int] = None
    auto_accept_min_confidence: Optional[float] = None
    crop_artifact_ref: Optional[str] = None   # key into evidence_images dict
    notes: Optional[str] = None               # VLM or Gemma description text
    vlm_description: Optional[str] = None
    vlm_judge_attempted: bool = False
    vlm_verdict: Optional[str] = None
    vlm_visual_evidence: Optional[str] = None
    vlm_review_reasons: List[str] = Field(default_factory=list)
    vlm_box_fit: Optional[str] = None
    vlm_box_edit_hint: Optional[str] = None
    vlm_box_edit_recommended: Optional[bool] = None
    vlm_box_edit_reason: Optional[str] = None
    vlm_corrected_bbox_xywh: Optional[List[float]] = None
    vlm_original_bbox: Optional[List[float]] = None
    vlm_corrected_bbox: Optional[List[float]] = None
    vlm_bbox_edit_applied: bool = False
    vlm_bbox_edit_source: Optional[str] = None
    vlm_bbox_edit_verified: bool = False
    vlm_bbox_edit_verification_required: bool = False
    vlm_bbox_edit_iou: Optional[float] = None
    vlm_bbox_edit_area_ratio: Optional[float] = None
    vlm_bbox_edit_center_shift_px: Optional[float] = None
    vlm_bbox_edit_ignored_reason: Optional[str] = None
    vlm_bbox_edit_verification_reason: Optional[str] = None
    clean_reference_vlm: Optional[CleanReferenceVLMSignal] = None


class DefectFamilyGroup(BaseModel):
    """All accepted defects within one family, ordered worst-first."""

    family: str
    defects: List[AcceptedDefectItem] = Field(default_factory=list)

    @property
    def worst_severity_score(self) -> int:
        return max((d.severity_score for d in self.defects), default=0)


class AcceptedDefectsView(BaseModel):
    """Accepted defects projection — only HIGH/CONFIRMED trust tier items."""

    total_count: int = 0
    families: List[DefectFamilyGroup] = Field(default_factory=list)
    items: List[AcceptedDefectItem] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Projection 3: NotesAndSeverities
# ---------------------------------------------------------------------------

class DefectNote(BaseModel):
    """Per-defect severity with rubric label and any contextual notes."""

    defect_id: str
    defect_type: str
    severity_label: str
    severity_score: int
    view: str
    vlm_note: Optional[str] = None
    vlm_visual_evidence: Optional[str] = None
    vlm_review_reasons: List[str] = Field(default_factory=list)
    gemma_note: Optional[str] = None
    clean_reference_note: Optional[str] = None
    depth_note: Optional[str] = None
    combined_note: str = ""


class NotesAndSeveritiesView(BaseModel):
    """Severity + notes for every accepted defect, feeding grade computation."""

    items: List[DefectNote] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Projection 4: ReviewRequired
# ---------------------------------------------------------------------------

class ReviewReasonCode(str, Enum):
    """Why a detection was flagged for human review."""
    LOW_CONSENSUS = "low_consensus"    # only 1 pipeline stage detected it
    LOW_CONFIDENCE = "low_confidence"  # raw confidence < 0.50
    YOLO_ONLY = "yolo_only"           # VLM and diff both absent
    AMBIGUOUS_TYPE = "ambiguous_type"  # VLM disagreed on defect class
    CLEAN_REFERENCE_CONFLICT = "clean_reference_conflict"


class ReviewDecision(str, Enum):
    """Outcome after a human reviews a flagged detection."""
    ACCEPT = "accept"
    REJECT = "reject"
    CORRECT = "correct"   # accept with a corrected defect type


class ReviewItem(BaseModel):
    """A MARGINAL-tier detection that requires human accept / reject."""

    id: str
    defect_type: str
    family: str
    view: str
    bbox: List[float]
    confidence: float
    reason_codes: List[ReviewReasonCode]
    detection_sources: List[str]         # which stages fired (yolo/vlm/clean_diff)
    consensus_group_id: Optional[str] = None
    proposal_sources: List[str] = Field(default_factory=list)
    proposal_source_count: int = 0
    fused_group_size: int = 1
    geometry_snap_applied: bool = False
    geometry_snap_source: Optional[str] = None
    geometry_snap_original_bbox: Optional[List[float]] = None
    geometry_snap_reason: Optional[str] = None
    audit_auto_accept: bool = False
    auto_accept_policy_version: Optional[str] = None
    auto_accept_reason: Optional[str] = None
    auto_accept_accept_rate: Optional[float] = None
    auto_accept_labeled_samples: Optional[int] = None
    auto_accept_min_confidence: Optional[float] = None
    vlm_description: Optional[str] = None
    vlm_judge_attempted: bool = False
    vlm_verdict: Optional[str] = None
    vlm_visual_evidence: Optional[str] = None
    vlm_review_reasons: List[str] = Field(default_factory=list)
    vlm_box_fit: Optional[str] = None
    vlm_box_edit_hint: Optional[str] = None
    vlm_box_edit_recommended: Optional[bool] = None
    vlm_box_edit_reason: Optional[str] = None
    vlm_corrected_bbox_xywh: Optional[List[float]] = None
    vlm_original_bbox: Optional[List[float]] = None
    vlm_corrected_bbox: Optional[List[float]] = None
    vlm_bbox_edit_applied: bool = False
    vlm_bbox_edit_source: Optional[str] = None
    vlm_bbox_edit_verified: bool = False
    vlm_bbox_edit_verification_required: bool = False
    vlm_bbox_edit_iou: Optional[float] = None
    vlm_bbox_edit_area_ratio: Optional[float] = None
    vlm_bbox_edit_center_shift_px: Optional[float] = None
    vlm_bbox_edit_ignored_reason: Optional[str] = None
    vlm_bbox_edit_verification_reason: Optional[str] = None
    gemma_description: Optional[str] = None
    clean_reference_vlm: Optional[CleanReferenceVLMSignal] = None
    crop_artifact_ref: Optional[str] = None
    # Populated after human review via the API
    decision: Optional[ReviewDecision] = None
    corrected_type: Optional[str] = None   # only used when decision == CORRECT
    corrected_bbox: Optional[List[float]] = None
    user_note: Optional[str] = None


class ReviewRequiredView(BaseModel):
    """MARGINAL-tier detections awaiting human review."""

    total_count: int = 0
    items: List[ReviewItem] = Field(default_factory=list)


class SetAsideSummary(BaseModel):
    """Structured count of proposals excluded from accepted defect cards."""

    total_count: int = 0
    reasons: Dict[str, int] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Projection 5: GradeReport
# ---------------------------------------------------------------------------

class GradeBreakdownCategory(BaseModel):
    """Grade contribution from one structural category."""

    category: str          # structural / cosmetic / completeness
    dimension_score: float  # 0.0 (perfect) – 1.0 (destroyed) — avg of dims
    deduction: float
    worst_defect_types: List[str] = Field(default_factory=list)


class WorstDefect(BaseModel):
    """A top-N defect contributing most to grade reduction."""

    defect_id: str
    defect_type: str
    family: str
    severity_label: str
    severity_score: int
    grade_impact: float     # estimated deduction contribution


class GradeReport(BaseModel):
    """
    Full structured grade report — serializable to JSON and human-readable text.

    This is the contract between the backend pipeline and any consumer
    (frontend summary card, API response, export).
    """

    comic_id: str
    current_grade: Optional[str] = None
    potential_grade: Optional[str] = None
    grade_confidence: Optional[float] = Field(ge=0.0, le=1.0)
    grade_range: Optional[Tuple[float, float]] = None
    grading_status: str = "complete"
    audit_lock_required: bool = False
    audit_locked: bool = False

    # Dimension-level scores (0.0 = perfect, 1.0 = destroyed)
    dimension_scores: Dict[str, float] = Field(default_factory=dict)
    breakdown_by_category: List[GradeBreakdownCategory] = Field(default_factory=list)

    # Top defects driving the grade
    worst_defects: List[WorstDefect] = Field(default_factory=list)

    # Coverage indicators
    defects_accepted: int = 0
    defects_pending_review: int = 0
    views_analyzed: int = 0
    analysis_complete: bool = False

    # Pressing
    pressing_recommendation: Optional[str] = None
    pressing_improvement: Optional[float] = None   # grade points gain if pressed
    pressable_defect_ids: List[str] = Field(default_factory=list)
    non_pressable_defect_ids: List[str] = Field(default_factory=list)
    estimated_current_value: Optional[float] = None
    estimated_pressed_value: Optional[float] = None
    estimated_pressing_cost: Optional[float] = None
    estimated_grading_fee: Optional[float] = None
    pressing_roi_percentage: Optional[float] = None

    # Hard caps applied (tape, spine_issue, etc.)
    caps_applied: List[str] = Field(default_factory=list)

    # Per-defect attribution (mobile Audit contract, cg_points_v1)
    per_defect_attribution: List[Dict[str, Any]] = Field(default_factory=list)
    cap_absorptions: List[Dict[str, Any]] = Field(default_factory=list)
    current_score: Optional[float] = None
    total_deduction: Optional[float] = None
    gross_deduction: Optional[float] = None

    # Pipeline warnings (circuit breaker tripped, incomplete views, etc.)
    warnings: List[str] = Field(default_factory=list)

    # Provenance — which rubric/policy/models produced this grade.
    provenance: Optional[ProvenanceHeader] = Field(
        None,
        description="Provenance header for the pipeline run that produced this grade report.",
    )

    # -----------------------------------------------------------------------
    # Export helpers
    # -----------------------------------------------------------------------

    def to_summary_card(self) -> Dict[str, Any]:
        """Compact dict suitable for a UI summary card."""
        return {
            "grade": self.current_grade,
            "potential_grade": self.potential_grade,
            "confidence": None if self.grade_confidence is None else f"{int(self.grade_confidence * 100)}%",
            "defects_accepted": self.defects_accepted,
            "defects_pending_review": self.defects_pending_review,
            "pressing": self.pressing_recommendation,
        }

    def to_human_readable(self) -> str:
        """Multi-line human-readable report string."""
        lines = [
            f"Grade: {self.current_grade or 'Pending audit'}",
            f"Potential Grade (after pressing/cleaning): {self.potential_grade or 'Pending audit'}",
        ]
        if self.grade_confidence is not None:
            lines.append(f"Confidence: {int(self.grade_confidence * 100)}%")
        if self.grade_range:
            lo, hi = self.grade_range
            lines.append(f"Grade Range: {lo:.1f} – {hi:.1f}")
        lines.append("")

        if self.worst_defects:
            lines.append("Key Defects:")
            for wd in self.worst_defects:
                lines.append(
                    f"  [{wd.severity_label}] {wd.defect_type.replace('_', ' ')}"
                    f" — impact -{wd.grade_impact:.2f}"
                )
            lines.append("")

        if self.breakdown_by_category:
            lines.append("Category Breakdown:")
            for cat in self.breakdown_by_category:
                lines.append(
                    f"  {cat.category.title()}: -{cat.deduction:.2f} "
                    f"(score {cat.dimension_score:.2f})"
                )
            lines.append("")

        if self.caps_applied:
            lines.append(f"Grade Capped By: {', '.join(self.caps_applied)}")
        if self.pressing_recommendation:
            lines.append(f"Pressing: {self.pressing_recommendation}")
        if self.warnings:
            lines.append("")
            for w in self.warnings:
                lines.append(f"⚠  {w}")

        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Internal helpers for CIL conversion
# ---------------------------------------------------------------------------

def _apply_defect_score_caps(result, accepted, rules, caps):
    """Staple-rust score caps on CIL paths (review fix).

    Severity source: DefectEvidence.severity (SeverityLevel) or gemma_severity
    when present. Maps to the configured score_caps bands.
    """
    from app.core.condition_grading import (
        STAPLE_RUST_CLASSES, apply_staple_rust_cap, severity_to_rust_band,
    )
    rust_bands = [severity_to_rust_band(e) for e in accepted
                  if getattr(e, "defect_type", "") in STAPLE_RUST_CLASSES]
    apply_staple_rust_cap(result, rust_bands, rules, caps)


def _attach_bands_to_profile(profile, sahi_dets, evidences=None) -> None:
    """Copy resolved severity bands into the profile's contribution_details
    (map_detections drops custom attributes), and stamp per-view multipliers
    from grading_rules roles.

    evidences: optional parallel list of DefectEvidence carrying the real
    ViewSlot enum (SAHIDetection has no view field).
    """
    from app.core.grading_rules_loader import load_grading_rules

    try:
        rules = load_grading_rules()
        role_map = {
            "front_flat": 1.0,
            "back_flat": float(rules["roles"]["back_cover"]["weight"]),
            "front_angled": 1.0,
            "back_angled": float(rules["roles"]["back_cover"]["weight"]),
            "centerfold": float(rules["roles"]["staples_centerfold"]["weight"]),
        }
    except Exception:
        role_map = {}

    band_by_id = {}
    mult_by_id = {}
    for i, det in enumerate(sahi_dets):
        det_id = str(det.id)
        band = getattr(det, "rules_band", None)
        if band:
            band_by_id[det_id] = band
        if evidences is not None and i < len(evidences):
            view_value = str(
                getattr(evidences[i].view, "value", evidences[i].view) or ""
            )
            mult = role_map.get(view_value)
            if mult is not None and mult != 1.0:
                mult_by_id[det_id] = mult

    if not band_by_id and not mult_by_id:
        return

    all_dims = [
        profile.surface_integrity,
        profile.edge_integrity,
        profile.corner_integrity,
        profile.structural_integrity,
        profile.surface_contamination,
        profile.manufacturing_anomalies,
    ] + list(profile.derived.values())
    for dim in all_dims:
        for detail in dim.contribution_details:
            det_id = str(detail.get("detection_id", ""))
            if det_id in band_by_id and not detail.get("severity_band"):
                detail["severity_band"] = band_by_id[det_id]
            if det_id in mult_by_id:
                detail["view_multiplier"] = mult_by_id[det_id]


def _evidence_to_sahi_detection(e: DefectEvidence) -> "SAHIDetection":
    """Convert a DefectEvidence to a SAHIDetection for the CIL pipeline."""
    from app.core.defect_mapper import SAHIDetection

    # Use Gemma severity if available, else map from SeverityLevel (1-10 scale)
    severity_raw: float
    if e.gemma_severity is not None:
        severity_raw = float(e.gemma_severity)
    else:
        severity_raw = float(_severity_score(e.severity))

    description = e.vlm_description or e.gemma_description

    return SAHIDetection(
        id=e.id,
        defect_type=_structural_remap(e),
        bbox=list(e.bbox),
        severity=severity_raw,
        description=description,
        confidence=e.confidence,
    )


def _structural_remap(e: DefectEvidence) -> str:
    """Route structural-spine and structural-staple defects to the
    spine_issue / staple_detached condition_mapping entries so the CIL
    pipeline applies the harsher dimension weights.

    Historical payloads may still carry spine_split; new premium evidence uses
    spine_issue for the broader structural-spine family.
    """
    is_structural = (
        getattr(e, "depth_assessment", None) == "structural"
        or getattr(e, "pressing_difficulty", None) == "impossible"
    )
    if not is_structural:
        return e.defect_type
    if e.defect_type in {"spine_stress", "spine_split"}:
        return "spine_issue"
    if e.defect_type == "staple_issue":
        return "staple_detached"
    return e.defect_type


def _evidence_to_legacy_defect(e: DefectEvidence) -> "Defect":
    """Convert a DefectEvidence to the legacy Defect schema."""
    from app.models.analysis import Defect
    from app.core.subtype_resolver import resolve_subtype

    sev_map = {
        SeverityLevel.NEGLIGIBLE: "minor",
        SeverityLevel.MINOR: "minor",
        SeverityLevel.MODERATE: "moderate",
        SeverityLevel.MAJOR: "major",
        SeverityLevel.SEVERE: "severe",
    }

    # Resolve subtype + pressability from VLM/Gemma descriptions and the
    # structural-overlay fields. Falls back to a class-default pressable
    # heuristic if no subtypes are registered for this YOLO class.
    resolution = resolve_subtype(
        e.defect_type,
        vlm_description=getattr(e, "vlm_description", None),
        gemma_description=getattr(e, "gemma_description", None),
        depth_assessment=getattr(e, "depth_assessment", None),
        pressing_difficulty=getattr(e, "pressing_difficulty", None),
    )

    if resolution is not None:
        subtype = resolution.subtype
        subtype_name = resolution.name
        pressable = resolution.pressable
        # Map resolver bool -> categorical pressability: True -> "high",
        # False -> "none". Preserves the existing UI semantics while the
        # `pressable` bool is the authoritative value.
        pressability = "high" if pressable else "none"
    else:
        subtype = None
        subtype_name = None
        pressable = e.defect_type in {"spine_stress", "crease_bend", "corner_wear"}
        pressability = "high" if pressable else "none"

    return Defect(
        id=e.id,
        type=e.defect_type,
        severity=sev_map.get(e.severity, "moderate"),
        color_break=e.color_break,
        bbox=list(e.bbox),
        confidence=e.confidence,
        pressability=pressability,
        depth_assessment=getattr(e, "depth_assessment", None),
        pressing_difficulty=getattr(e, "pressing_difficulty", None),
        subtype=subtype,
        subtype_name=subtype_name,
        pressable=pressable,
    )


def _rank_worst_defects(
    accepted: List[DefectEvidence],
    deduction_breakdown: Dict[str, float],
    top_n: int = 5,
) -> List[WorstDefect]:
    """Rank accepted defects by severity score, estimating grade impact."""
    if not accepted:
        return []

    total_deduction = sum(deduction_breakdown.values()) or 1.0

    sorted_evidence = sorted(
        accepted,
        key=lambda e: (_severity_score(e.severity), e.confidence),
        reverse=True,
    )

    result: List[WorstDefect] = []
    for e in sorted_evidence[:top_n]:
        # Rough proportional impact — severity share of total deduction
        sev_frac = _severity_score(e.severity) / 10.0
        impact = round(total_deduction * sev_frac / max(len(accepted), 1), 3)

        result.append(WorstDefect(
            defect_id=e.id,
            defect_type=e.defect_type,
            family=_family(e.defect_type),
            severity_label=_severity_label(e.severity),
            severity_score=_severity_score(e.severity),
            grade_impact=impact,
        ))

    return result


def _build_category_breakdown(
    dimension_scores: Dict[str, float],
    deduction_breakdown: Dict[str, float],
    accepted: List[DefectEvidence],
) -> List[GradeBreakdownCategory]:
    """Group dimension deductions into structural / cosmetic / completeness."""
    if not dimension_scores and not deduction_breakdown:
        # Fall back to family-based grouping when CIL data is absent
        return _family_based_breakdown(accepted)

    category_dims: Dict[str, List[str]] = {}
    for dim in set(list(dimension_scores.keys()) + list(deduction_breakdown.keys())):
        cat = _dimension_category(dim)
        category_dims.setdefault(cat, []).append(dim)

    breakdown: List[GradeBreakdownCategory] = []
    for cat, dims in sorted(category_dims.items()):
        scores = [dimension_scores.get(d, 0.0) for d in dims]
        ded = sum(deduction_breakdown.get(d, 0.0) for d in dims)
        avg_score = sum(scores) / max(len(scores), 1)

        # Find defect types contributing to these dimensions
        defect_types: List[str] = []
        for e in accepted:
            if _dimension_category(_DEFECT_FAMILY.get(e.defect_type, "")) == cat:
                if e.defect_type not in defect_types:
                    defect_types.append(e.defect_type)

        breakdown.append(GradeBreakdownCategory(
            category=cat,
            dimension_score=round(avg_score, 4),
            deduction=round(ded, 3),
            worst_defect_types=defect_types[:3],
        ))

    return sorted(breakdown, key=lambda c: -c.deduction)


def _family_based_breakdown(accepted: List[DefectEvidence]) -> List[GradeBreakdownCategory]:
    """Simple family-based breakdown when CIL pipeline data is unavailable."""
    family_scores: Dict[str, List[int]] = {}
    for e in accepted:
        fam = _family(e.defect_type)
        family_scores.setdefault(fam, []).append(_severity_score(e.severity))

    # Map families to categories
    fam_cat = {
        "spine": "structural", "structural": "structural",
        "corner": "cosmetic", "crease": "cosmetic",
        "tear": "structural", "stain": "cosmetic",
        "surface": "cosmetic", "marking": "cosmetic",
        "other": "cosmetic",
    }

    cat_scores: Dict[str, List[int]] = {}
    cat_types: Dict[str, List[str]] = {}
    for fam, scores in family_scores.items():
        cat = fam_cat.get(fam, "cosmetic")
        cat_scores.setdefault(cat, []).extend(scores)
        for e in accepted:
            if _family(e.defect_type) == fam:
                cat_types.setdefault(cat, [])
                if e.defect_type not in cat_types[cat]:
                    cat_types[cat].append(e.defect_type)

    result = []
    for cat, scores in sorted(cat_scores.items()):
        avg = sum(scores) / (len(scores) * 10)  # normalize to 0-1
        ded = sum(scores) / 10.0 * 0.5          # rough deduction estimate
        result.append(GradeBreakdownCategory(
            category=cat,
            dimension_score=round(avg, 4),
            deduction=round(ded, 3),
            worst_defect_types=cat_types.get(cat, [])[:3],
        ))

    return sorted(result, key=lambda c: -c.deduction)


def _build_review_reason_codes(e: DefectEvidence) -> List[ReviewReasonCode]:
    """Determine why a MARGINAL detection is flagged for review.

    Only called for MARGINAL items (consensus_count <= 1), so LOW_CONSENSUS is
    always appended by the first check.  Additional codes may also fire.
    """
    codes: List[ReviewReasonCode] = []
    if e.consensus_count <= 1:
        codes.append(ReviewReasonCode.LOW_CONSENSUS)
    if e.confidence < 0.50:
        codes.append(ReviewReasonCode.LOW_CONFIDENCE)
    sources = set(e.consensus_sources or [])
    if sources == {"yolo"} or (sources <= {"yolo"} and len(sources) == 1):
        codes.append(ReviewReasonCode.YOLO_ONLY)
    if e.vlm_confidence_adjustment is not None and e.vlm_confidence_adjustment < -0.10:
        codes.append(ReviewReasonCode.AMBIGUOUS_TYPE)
    clean_ref = e.clean_reference_vlm
    if clean_ref is not None and clean_ref.decision == "contradicts_physical_defect":
        codes.append(ReviewReasonCode.CLEAN_REFERENCE_CONFLICT)
    return codes


def _build_combined_note(e: DefectEvidence) -> str:
    """Combine VLM, Gemma, clean-reference, and depth notes."""
    parts = []
    if e.vlm_description:
        parts.append(e.vlm_description)
    if e.vlm_visual_evidence and e.vlm_visual_evidence != e.vlm_description:
        parts.append(f"[VLM evidence: {e.vlm_visual_evidence}]")
    if e.gemma_description and e.gemma_description != e.vlm_description:
        parts.append(f"[Visual: {e.gemma_description}]")
    clean_ref = e.clean_reference_vlm
    if clean_ref is not None and clean_ref.reason:
        decision = clean_ref.decision or "uncertain"
        parts.append(f"[Clean reference {decision}: {clean_ref.reason}]")
    if e.depth_assessment and e.depth_assessment not in ("none", "surface"):
        parts.append(f"Depth: {e.depth_assessment}")
    return " — ".join(parts)


# ---------------------------------------------------------------------------
# GradeCalculator
# ---------------------------------------------------------------------------

class GradeCalculator:
    """Compute a grade from a list of accepted DefectEvidence items.

    Tries the CIL pipeline (DefectMapper → ConditionProfile →
    compute_grade_from_profile) first; falls back to the legacy
    calculate_grade_from_defects if CIL imports fail.
    """

    # Per-view image dimensions (view -> (w, h)) used for extent-based
    # severity resolution. Populated by WorkspaceReadModel.from_result.
    _view_image_dims: Dict[str, Tuple[int, int]] = {}

    def compute(
        self,
        accepted: List[DefectEvidence],
        comic_id: str = "",
        page_quality: Optional[str] = None,
        views_analyzed: int = 0,
        pending_review: int = 0,
        pressing_analysis: Optional[Any] = None,
        warnings: Optional[List[str]] = None,
        views_processed: int = 0,
    ) -> GradeReport:
        """Compute grade and build a GradeReport from accepted defects."""
        import warnings as _warnings_module

        try:
            report = self._compute_via_cil(accepted, page_quality=page_quality)
        except Exception as exc:
            # Legacy fallback is a safety net, not a silent one: surface why
            # it engaged so engine bugs don't hide behind legacy grades.
            _warnings_module.warn(
                f"GradeCalculator CIL path failed ({type(exc).__name__}: {exc}); "
                f"falling back to legacy calculate_grade_from_defects.",
                stacklevel=2,
            )
            report = self._compute_via_legacy(accepted)

        # Patch in context that the calculator can't derive on its own
        report.comic_id = comic_id
        report.defects_pending_review = pending_review
        report.views_analyzed = views_analyzed or views_processed
        report.analysis_complete = True
        report.warnings = list(warnings or [])

        if pressing_analysis is not None:
            report.pressing_recommendation = getattr(
                pressing_analysis, "recommendation", None
            )
            if hasattr(pressing_analysis.recommendation, "value"):
                report.pressing_recommendation = pressing_analysis.recommendation.value
            report.pressing_improvement = getattr(
                pressing_analysis, "estimated_grade_improvement", None
            )
            report.pressable_defect_ids = list(
                getattr(pressing_analysis, "pressable_defects", []) or []
            )
            report.non_pressable_defect_ids = list(
                getattr(pressing_analysis, "non_pressable_defects", []) or []
            )
            report.estimated_current_value = getattr(
                pressing_analysis, "estimated_current_value", None
            )
            report.estimated_pressed_value = getattr(
                pressing_analysis, "estimated_pressed_value", None
            )
            report.estimated_pressing_cost = getattr(
                pressing_analysis, "estimated_pressing_cost", None
            )
            report.estimated_grading_fee = getattr(
                pressing_analysis, "estimated_grading_fee", None
            )
            report.pressing_roi_percentage = getattr(
                pressing_analysis, "roi_percentage", None
            )

        return report

    def _compute_via_cil(
        self,
        accepted: List[DefectEvidence],
        page_quality: Optional[str] = None,
    ) -> GradeReport:
        from app.core.condition_grading import attach_merge_notes, compute_grade_from_profile
        from app.core.defect_mapper import get_defect_mapper
        from app.core.extent_severity import measure_extent

        mapper = get_defect_mapper()
        sahi_dets = [_evidence_to_sahi_detection(e) for e in accepted]

        # Thread extent-derived severity bands into evidence so the engine's
        # band pricing applies (wo20260821A review fix, High-3).
        image_dims = getattr(self, "_view_image_dims", {}) or {}
        for det, ev in zip(sahi_dets, accepted):
            rules_band = None
            try:
                w = float(image_dims.get(str(getattr(getattr(ev, "view", ""), "value", getattr(ev, "view", ""))), (
                    0.0,
                    0.0,
                ))[0])
                h = float(image_dims.get(str(getattr(getattr(ev, "view", ""), "value", getattr(ev, "view", ""))), (
                    0.0,
                    0.0,
                ))[1])
                if w > 0 and h > 0:
                    m = measure_extent(det.defect_type, det.bbox, w, h)
                    rules_band = m.rules_band_id
            except Exception:
                rules_band = None
            if rules_band:
                object.__setattr__(det, "rules_band", rules_band)

        profile, _ev = mapper.map_detections(sahi_dets)

        # Carry resolved bands from SAHIDetection attributes into the
        # profile contribution details (map_detections does not propagate
        # custom attributes) and stamp per-view multipliers from rules roles.
        _attach_bands_to_profile(profile, sahi_dets, evidences=accepted)
        attach_merge_notes(profile, accepted)

        result = compute_grade_from_profile(profile)

        self._apply_caps_to_result(result, page_quality, accepted=accepted)

        worst = _rank_worst_defects(accepted, result.deduction_breakdown)
        breakdown = _build_category_breakdown(
            result.dimension_scores, result.deduction_breakdown, accepted
        )

        return GradeReport(
            comic_id="",
            current_grade=result.current_grade_str,
            current_score=result.current_score,
            total_deduction=result.total_deduction,
            gross_deduction=result.gross_deduction,
            potential_grade=result.potential_grade_str,
            grade_confidence=result.confidence_score,
            grade_range=result.grade_range,
            dimension_scores=result.dimension_scores,
            breakdown_by_category=breakdown,
            worst_defects=worst,
            defects_accepted=len(accepted),
            caps_applied=[c for c in result.caps_applied if c],
            per_defect_attribution=[
                {
                    "detection_id": l.detection_id,
                    "defect_type": l.defect_type,
                    "source_class": l.source_class,
                    "severity_band": l.severity_band,
                    "points": l.points,
                }
                for l in result.per_defect_attribution
            ],
            cap_absorptions=[
                {
                    "category": a.category,
                    "absorbed_points": a.absorbed_points,
                }
                for a in result.cap_absorptions
            ],
        )

    def _apply_caps_to_result(self, result, page_quality, accepted=None):
        """Page-quality + staple-rust score caps on the CIL path."""
        from app.core.condition_grading import reload_rules, apply_score_cap
        from app.core.grading_rules_loader import load_grading_rules

        reload_rules()
        rules = load_grading_rules()
        pq_cap_block = (rules.get("page_quality") or {}).get(page_quality or "")
        cap_score = float(pq_cap_block.get("score_cap", 100.0)) if pq_cap_block else 100.0
        apply_score_cap(result, cap_score, f"page_quality:{page_quality}", result.caps_applied)
        if accepted:
            _apply_defect_score_caps(
                result, accepted, rules, result.caps_applied
            )

    def _compute_via_legacy(self, accepted: List[DefectEvidence]) -> GradeReport:
        from app.core.grading_logic import calculate_grade_from_defects

        defects = [_evidence_to_legacy_defect(e) for e in accepted]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            current, potential, meta = calculate_grade_from_defects(defects)

        worst = _rank_worst_defects(accepted, {})
        breakdown = _family_based_breakdown(accepted)

        caps: List[str] = []
        if meta.get("cap_applied") and meta.get("cap_reason", "none") != "none":
            caps = [meta["cap_reason"]]

        return GradeReport(
            comic_id="",
            current_grade=current,
            potential_grade=potential,
            grade_confidence=0.70,   # legacy doesn't produce a confidence score
            grade_range=None,
            dimension_scores={},
            breakdown_by_category=breakdown,
            worst_defects=worst,
            defects_accepted=len(accepted),
            caps_applied=caps,
        )


# ---------------------------------------------------------------------------
# Projection builders (pure functions)
# ---------------------------------------------------------------------------

def _build_metadata(
    result: PremiumGradeResult,
    extra: Optional[Dict[str, Any]] = None,
) -> MetadataConfirmation:
    """Build MetadataConfirmation from a PremiumGradeResult."""
    extra = extra or {}
    identity = result.identity
    views_captured = [v.view.value for v in result.views]

    return MetadataConfirmation(
        comic_id=result.comic_id,
        title=extra.get("title") or extra.get("comic_name") or (identity.series_name if identity else None),
        issue_number=extra.get("issue_number") or (identity.issue_number if identity else None),
        publisher=extra.get("publisher") or (identity.publisher if identity else None),
        year=extra.get("year")
        or extra.get("publication_year")
        or (str(identity.year) if identity and identity.year is not None else None),
        variant=extra.get("variant"),
        view_type="premium_5_photo",
        views_captured=views_captured,
        page_quality=result.page_quality,
        identity=identity,
        slab_metadata=result.slab_metadata,
        metadata_edits=list(result.metadata_edits or []),
        cover_identity_evidence=result.cover_identity_evidence,
        identity_match_verdict=result.identity_match_verdict,
        confirmed=extra.get("confirmed", False),
    )


def _build_accepted_defects(defects: List[DefectEvidence]) -> AcceptedDefectsView:
    """Build AcceptedDefectsView — only HIGH/CONFIRMED items."""
    accepted_evidence = [e for e in defects if _is_accepted(e)]

    items: List[AcceptedDefectItem] = []
    for e in accepted_evidence:
        # Prefer crop image ref from evidence_images if available
        crop_ref: Optional[str] = None
        if e.evidence_images:
            crop_ref = "masked_crop" if "masked_crop" in e.evidence_images else next(
                iter(e.evidence_images), None
            )

        note = _build_combined_note(e) or None

        items.append(AcceptedDefectItem(
            id=e.id,
            defect_type=e.defect_type,
            family=_family(e.defect_type),
            trust_tier=_trust_tier(e),
            view=e.view.value if isinstance(e.view, ViewSlot) else str(e.view),
            location=_location_description(e),
            bbox=_canvas_bbox(e),
            severity_label=_severity_label(e.severity),
            severity_score=_severity_score(e.severity),
            confidence=e.confidence,
            color_break=e.color_break,
            depth_assessment=e.depth_assessment,
            pressing_difficulty=e.pressing_difficulty,
            detection_sources=list(e.consensus_sources or [e.detection_source or "unknown"]),
            consensus_group_id=e.consensus_group_id,
            proposal_sources=list(e.proposal_sources),
            proposal_source_count=e.proposal_source_count,
            fused_group_size=e.fused_group_size,
            geometry_snap_applied=e.geometry_snap_applied,
            geometry_snap_source=e.geometry_snap_source,
            geometry_snap_original_bbox=e.geometry_snap_original_bbox,
            geometry_snap_reason=e.geometry_snap_reason,
            audit_auto_accept=e.audit_auto_accept,
            auto_accept_policy_version=e.auto_accept_policy_version,
            auto_accept_reason=e.auto_accept_reason,
            auto_accept_accept_rate=e.auto_accept_accept_rate,
            auto_accept_labeled_samples=e.auto_accept_labeled_samples,
            auto_accept_min_confidence=e.auto_accept_min_confidence,
            crop_artifact_ref=crop_ref,
            notes=note,
            vlm_description=e.vlm_description,
            vlm_judge_attempted=e.vlm_judge_attempted,
            vlm_verdict=e.vlm_verdict,
            vlm_visual_evidence=e.vlm_visual_evidence,
            vlm_review_reasons=list(e.vlm_review_reasons),
            vlm_box_fit=e.vlm_box_fit,
            vlm_box_edit_hint=e.vlm_box_edit_hint,
            vlm_box_edit_recommended=e.vlm_box_edit_recommended,
            vlm_box_edit_reason=e.vlm_box_edit_reason,
            vlm_corrected_bbox_xywh=e.vlm_corrected_bbox_xywh,
            vlm_original_bbox=e.vlm_original_bbox,
            vlm_corrected_bbox=e.vlm_corrected_bbox,
            vlm_bbox_edit_applied=e.vlm_bbox_edit_applied,
            vlm_bbox_edit_source=e.vlm_bbox_edit_source,
            vlm_bbox_edit_verified=e.vlm_bbox_edit_verified,
            vlm_bbox_edit_verification_required=e.vlm_bbox_edit_verification_required,
            vlm_bbox_edit_iou=e.vlm_bbox_edit_iou,
            vlm_bbox_edit_area_ratio=e.vlm_bbox_edit_area_ratio,
            vlm_bbox_edit_center_shift_px=e.vlm_bbox_edit_center_shift_px,
            vlm_bbox_edit_ignored_reason=e.vlm_bbox_edit_ignored_reason,
            vlm_bbox_edit_verification_reason=e.vlm_bbox_edit_verification_reason,
            clean_reference_vlm=e.clean_reference_vlm,
        ))

    # Group by family, sort each group worst-first
    family_map: Dict[str, List[AcceptedDefectItem]] = {}
    for item in items:
        family_map.setdefault(item.family, []).append(item)

    families: List[DefectFamilyGroup] = []
    for fam, fam_items in sorted(family_map.items()):
        fam_items_sorted = sorted(fam_items, key=lambda i: -i.severity_score)
        families.append(DefectFamilyGroup(family=fam, defects=fam_items_sorted))

    # Sort families by worst defect severity desc
    families.sort(key=lambda f: -f.worst_severity_score)

    return AcceptedDefectsView(
        total_count=len(items),
        families=families,
        items=sorted(items, key=lambda i: -i.severity_score),
    )


def _build_notes_and_severities(defects: List[DefectEvidence]) -> NotesAndSeveritiesView:
    """Build NotesAndSeveritiesView for all accepted defects."""
    items: List[DefectNote] = []
    for e in defects:
        if not _is_accepted(e):
            continue

        combined = _build_combined_note(e)

        items.append(DefectNote(
            defect_id=e.id,
            defect_type=e.defect_type,
            severity_label=_severity_label(e.severity),
            severity_score=_severity_score(e.severity),
            view=e.view.value if isinstance(e.view, ViewSlot) else str(e.view),
            vlm_note=e.vlm_description,
            vlm_visual_evidence=e.vlm_visual_evidence,
            vlm_review_reasons=list(e.vlm_review_reasons),
            gemma_note=e.gemma_description,
            clean_reference_note=(
                e.clean_reference_vlm.reason if e.clean_reference_vlm is not None else None
            ),
            depth_note=e.depth_assessment if e.depth_assessment not in (None, "none", "surface") else None,
            combined_note=combined,
        ))

    # Sort by severity descending
    items.sort(key=lambda n: -n.severity_score)
    return NotesAndSeveritiesView(items=items)


def _build_review_required(defects: List[DefectEvidence]) -> ReviewRequiredView:
    """Build ReviewRequiredView — only MARGINAL items."""
    marginal = [e for e in defects if _is_review_required(e)]

    items: List[ReviewItem] = []
    for e in marginal:
        crop_ref: Optional[str] = None
        if e.evidence_images:
            crop_ref = "masked_crop" if "masked_crop" in e.evidence_images else next(
                iter(e.evidence_images), None
            )

        items.append(ReviewItem(
            id=e.id,
            defect_type=e.defect_type,
            family=_family(e.defect_type),
            view=e.view.value if isinstance(e.view, ViewSlot) else str(e.view),
            bbox=_canvas_bbox(e),
            confidence=e.confidence,
            reason_codes=_build_review_reason_codes(e),
            detection_sources=list(e.consensus_sources or [e.detection_source or "unknown"]),
            consensus_group_id=e.consensus_group_id,
            proposal_sources=list(e.proposal_sources),
            proposal_source_count=e.proposal_source_count,
            fused_group_size=e.fused_group_size,
            geometry_snap_applied=e.geometry_snap_applied,
            geometry_snap_source=e.geometry_snap_source,
            geometry_snap_original_bbox=e.geometry_snap_original_bbox,
            geometry_snap_reason=e.geometry_snap_reason,
            audit_auto_accept=e.audit_auto_accept,
            auto_accept_policy_version=e.auto_accept_policy_version,
            auto_accept_reason=e.auto_accept_reason,
            auto_accept_accept_rate=e.auto_accept_accept_rate,
            auto_accept_labeled_samples=e.auto_accept_labeled_samples,
            auto_accept_min_confidence=e.auto_accept_min_confidence,
            vlm_description=e.vlm_description,
            vlm_judge_attempted=e.vlm_judge_attempted,
            vlm_verdict=e.vlm_verdict,
            vlm_visual_evidence=e.vlm_visual_evidence,
            vlm_review_reasons=list(e.vlm_review_reasons),
            vlm_box_fit=e.vlm_box_fit,
            vlm_box_edit_hint=e.vlm_box_edit_hint,
            vlm_box_edit_recommended=e.vlm_box_edit_recommended,
            vlm_box_edit_reason=e.vlm_box_edit_reason,
            vlm_corrected_bbox_xywh=e.vlm_corrected_bbox_xywh,
            vlm_original_bbox=e.vlm_original_bbox,
            vlm_corrected_bbox=e.vlm_corrected_bbox,
            vlm_bbox_edit_applied=e.vlm_bbox_edit_applied,
            vlm_bbox_edit_source=e.vlm_bbox_edit_source,
            vlm_bbox_edit_verified=e.vlm_bbox_edit_verified,
            vlm_bbox_edit_verification_required=e.vlm_bbox_edit_verification_required,
            vlm_bbox_edit_iou=e.vlm_bbox_edit_iou,
            vlm_bbox_edit_area_ratio=e.vlm_bbox_edit_area_ratio,
            vlm_bbox_edit_center_shift_px=e.vlm_bbox_edit_center_shift_px,
            vlm_bbox_edit_ignored_reason=e.vlm_bbox_edit_ignored_reason,
            vlm_bbox_edit_verification_reason=e.vlm_bbox_edit_verification_reason,
            gemma_description=e.gemma_description,
            clean_reference_vlm=e.clean_reference_vlm,
            crop_artifact_ref=crop_ref,
        ))

    # Sort by confidence descending (highest-confidence marginals first — most likely real)
    items.sort(key=lambda i: -i.confidence)

    return ReviewRequiredView(total_count=len(items), items=items)


def _build_set_aside_summary(defects: List[DefectEvidence]) -> SetAsideSummary:
    """Summarize non-accepted proposals without exposing model-authored prose."""
    reasons: Dict[str, int] = {}
    total_count = 0
    for evidence in defects:
        if _is_accepted(evidence):
            continue
        total_count += 1
        if evidence.is_duplicate:
            reason = "duplicate"
        elif evidence.vlm_rejected:
            reason = "vlm_rejected"
        elif evidence.heuristic_active_rejected or evidence.heuristic_rejected:
            reason = "heuristic_filtered"
        elif evidence.grade_eligible is False:
            reason = "grade_ineligible"
        else:
            reason = "pending_review"
        reasons[reason] = reasons.get(reason, 0) + 1
    return SetAsideSummary(total_count=total_count, reasons=reasons)


# ---------------------------------------------------------------------------
# WorkspaceReadModel — top-level container
# ---------------------------------------------------------------------------

class WorkspaceReadModel:
    """
    Aggregates all five projections for a single grading session.

    Constructable from:
      (a) a completed PremiumGradeResult via WorkspaceReadModel.from_result()
      (b) incrementally via WorkspaceReadModel.from_partial() as stages complete

    All projections are read-only views; the underlying pipeline data is not
    modified.
    """

    def __init__(
        self,
        metadata: MetadataConfirmation,
        accepted_defects: AcceptedDefectsView,
        notes: NotesAndSeveritiesView,
        review_required: ReviewRequiredView,
        grade_report: GradeReport,
        provenance: Optional[ProvenanceHeader] = None,
        auto_accept_summary: Optional[Dict[str, Any]] = None,
        set_aside_summary: Optional[SetAsideSummary] = None,
    ) -> None:
        self.metadata = metadata
        self.accepted_defects = accepted_defects
        self.notes = notes
        self.review_required = review_required
        self.grade_report = grade_report
        self.provenance = provenance
        self.auto_accept_summary = auto_accept_summary
        self.set_aside_summary = set_aside_summary or SetAsideSummary()

    # -----------------------------------------------------------------------
    # Factory methods
    # -----------------------------------------------------------------------

    @classmethod
    def from_result(
        cls,
        result: PremiumGradeResult,
        metadata: Optional[Dict[str, Any]] = None,
        calculator: Optional[GradeCalculator] = None,
        provenance: Optional[ProvenanceHeader] = None,
    ) -> "WorkspaceReadModel":
        """
        Build a complete WorkspaceReadModel from a finished PremiumGradeResult.

        Args:
            result:     The completed pipeline output.
            metadata:   Optional dict with comic identity fields
                        (title, issue_number, publisher, year, variant, confirmed).
            calculator: Optional GradeCalculator instance (injected for testing).
            provenance: Optional ProvenanceHeader for the run that produced
                        ``result``.  Attached to grade_report and the model
                        itself for downstream consumers.
        """
        calculator = calculator or GradeCalculator()
        all_defects = list(result.defects)

        # Per-view image dimensions feed extent-based severity resolution.
        view_dims: Dict[str, Tuple[int, int]] = {}
        for v in result.views:
            if v.image_width and v.image_height:
                view_key = str(getattr(v.view, "value", v.view))
                view_dims[view_key] = (v.image_width, v.image_height)
        calculator._view_image_dims = view_dims

        meta = _build_metadata(result, metadata)
        accepted = _build_accepted_defects(all_defects)
        notes = _build_notes_and_severities(all_defects)
        review = _build_review_required(all_defects)
        set_aside = _build_set_aside_summary(all_defects)

        accepted_evidence = [e for e in all_defects if _is_accepted(e)]
        if result.grading_status == "confirmed_after_audit" and result.audit_lock is not None:
            # A recalculation here would silently switch rubrics and reintroduce
            # comparison-engine caps, ranges and attributions on older locks.
            grade = GradeReport(
                comic_id=result.comic_id, current_grade=result.current_grade,
                potential_grade=result.potential_grade, grade_confidence=None,
                grade_range=None, analysis_complete=True,
                defects_accepted=len(result.audit_lock.locked_defect_ids),
                views_analyzed=len(result.views), warnings=list(result.warnings),
                pressing_improvement=round(float(result.potential_grade) - float(result.current_grade), 1),
            )
        else:
            grade = calculator.compute(
                accepted=accepted_evidence,
                comic_id=result.comic_id,
                page_quality=result.page_quality,
                views_analyzed=result.views_processed,
                pending_review=review.total_count,
                pressing_analysis=result.pressing if result.pressing else None,
                warnings=list(result.warnings),
                views_processed=result.views_processed,
            )
        if result.grading_status == "slab_label_authoritative":
            grade.current_grade = result.current_grade
            grade.potential_grade = result.potential_grade
            grade.grade_confidence = result.grade_confidence
            grade.grade_range = (
                tuple(result.grade_range) if result.grade_range else None
            )
            grade.dimension_scores = dict(result.dimension_scores)
            grade.breakdown_by_category = []
            grade.worst_defects = []
            grade.defects_accepted = 0
            grade.defects_pending_review = 0
            grade.views_analyzed = result.views_processed
            grade.analysis_complete = True
            grade.pressing_recommendation = None
            grade.pressing_improvement = None
            grade.pressable_defect_ids = []
            grade.non_pressable_defect_ids = []
            grade.estimated_current_value = None
            grade.estimated_pressed_value = None
            grade.estimated_pressing_cost = None
            grade.estimated_grading_fee = None
            grade.pressing_roi_percentage = None
            grade.caps_applied = []
            grade.warnings = list(result.warnings)
            grade.grading_status = result.grading_status
            grade.audit_lock_required = False
            grade.audit_locked = False
        elif _grade_requires_audit_lock(result):
            grade.current_grade = None
            grade.potential_grade = None
            grade.grade_range = None
            grade.pressing_recommendation = None
            grade.pressing_improvement = None
            grade.grading_status = result.grading_status or "pending_audit"
            grade.audit_lock_required = True
        else:
            grade.grading_status = result.grading_status or "complete"
            grade.audit_locked = result.audit_lock is not None
        grade.provenance = provenance

        return cls(
            metadata=meta,
            accepted_defects=accepted,
            notes=notes,
            review_required=review,
            grade_report=grade,
            provenance=provenance,
            auto_accept_summary=result.auto_accept_summary,
            set_aside_summary=set_aside,
        )

    @classmethod
    def from_partial(
        cls,
        comic_id: str,
        defects: List[DefectEvidence],
        metadata: Optional[Dict[str, Any]] = None,
        page_quality: Optional[str] = None,
        views_processed: int = 0,
        warnings: Optional[List[str]] = None,
        calculator: Optional[GradeCalculator] = None,
        provenance: Optional[ProvenanceHeader] = None,
    ) -> "WorkspaceReadModel":
        """
        Build a WorkspaceReadModel incrementally — safe to call before pipeline
        completes.  The grade report will be marked analysis_complete=False.

        Useful for showing partial results to the user as stages complete.
        """
        calculator = calculator or GradeCalculator()

        # Build minimal PremiumGradeResult-like structure
        meta_conf = MetadataConfirmation(
            comic_id=comic_id,
            page_quality=page_quality,
            **(metadata or {}),
        )
        accepted = _build_accepted_defects(defects)
        notes = _build_notes_and_severities(defects)
        review = _build_review_required(defects)
        set_aside = _build_set_aside_summary(defects)

        accepted_evidence = [e for e in defects if _is_accepted(e)]
        grade = calculator.compute(
            accepted=accepted_evidence,
            comic_id=comic_id,
            page_quality=page_quality,
            views_analyzed=views_processed,
            pending_review=review.total_count,
            warnings=list(warnings or []),
        )
        grade.analysis_complete = False   # mark as partial
        grade.grading_status = "partial"
        grade.provenance = provenance

        return cls(
            metadata=meta_conf,
            accepted_defects=accepted,
            notes=notes,
            review_required=review,
            grade_report=grade,
            provenance=provenance,
            set_aside_summary=set_aside,
        )

    # -----------------------------------------------------------------------
    # Serialisation
    # -----------------------------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        """Full dict representation suitable for JSON API responses."""
        d: Dict[str, Any] = {
            "metadata": self.metadata.model_dump(),
            "accepted_defects": self.accepted_defects.model_dump(),
            "notes_and_severities": self.notes.model_dump(),
            "review_required": self.review_required.model_dump(),
            "set_aside_summary": self.set_aside_summary.model_dump(),
            "grade_report": self.grade_report.model_dump(),
        }
        if self.provenance is not None:
            d["provenance"] = self.provenance.model_dump()
        if self.auto_accept_summary is not None:
            d["auto_accept_summary"] = self.auto_accept_summary
        return d

    def __repr__(self) -> str:
        return (
            f"WorkspaceReadModel("
            f"comic_id={self.metadata.comic_id!r}, "
            f"accepted={self.accepted_defects.total_count}, "
            f"review={self.review_required.total_count}, "
            f"grade={self.grade_report.current_grade})"
        )


def _grade_requires_audit_lock(result: PremiumGradeResult) -> bool:
    """Return whether this result is intentionally withheld pending audit lock."""
    return result.grading_status in {"pending_audit", "not_requested"}
