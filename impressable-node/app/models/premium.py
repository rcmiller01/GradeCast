"""
Pydantic models for the Premium Grading pipeline.

These are NEW models that extend the existing quick-grade types
for the 5-image premium workflow.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, model_validator

from app.models.upload_quality import UploadQualityGateEvidence
from app.models.ocr_diagnostics import OCRResponseDiagnostics


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class ViewSlot(str, Enum):
    """The canonical photo slots for premium grading.

    SPINE exists for raw_premium_v1 (deprecated plan, kept for continuity);
    raw_premium_v2 (mobile v1 target) does not use it (PRD Q4).
    """
    FRONT_FLAT = "front_flat"
    BACK_FLAT = "back_flat"
    FRONT_ANGLED = "front_angled"
    BACK_ANGLED = "back_angled"
    CENTERFOLD = "centerfold"
    SPINE = "spine"


class IntakeBookFormat(str, Enum):
    """Visual-intake classification before any grading image is selected."""

    SLAB = "slab"
    RAW = "raw"
    UNCERTAIN = "uncertain"


class IntakeViewSide(str, Enum):
    """Side inferred by the intake VLM; declared upload slots remain canonical."""

    FRONT = "front"
    BACK = "back"
    UNKNOWN = "unknown"


class PressingRecommendation(str, Enum):
    """Pressing feasibility verdict."""
    RECOMMENDED = "recommended"
    POSSIBLE = "possible"
    NOT_RECOMMENDED = "not_recommended"
    UNCERTAIN = "uncertain"


class SeverityLevel(str, Enum):
    """Severity band for a defect."""
    NEGLIGIBLE = "negligible"
    MINOR = "minor"
    MODERATE = "moderate"
    MAJOR = "major"
    SEVERE = "severe"


class ProximityZone(str, Enum):
    """Structural proximity zone on the comic."""
    SPINE = "spine"
    TOP_EDGE = "top_edge"
    BOTTOM_EDGE = "bottom_edge"
    LEFT_EDGE = "left_edge"
    RIGHT_EDGE = "right_edge"
    CENTER = "center"
    CORNER_TL = "corner_tl"
    CORNER_TR = "corner_tr"
    CORNER_BL = "corner_bl"
    CORNER_BR = "corner_br"
    STAPLE_AREA = "staple_area"


class IdentitySource(str, Enum):
    """Where comic issue identity came from."""
    USER_SUBMITTED = "user_submitted"
    FILENAME = "filename"
    VLM_INFERRED = "vlm_inferred"
    GCD_CONFIRMED = "gcd_confirmed"
    COVER_OCR = "cover_ocr"
    LABEL_OCR = "label_ocr"
    CERT_LOOKUP = "cert_lookup"


class IdentityFieldProvenance(str, Enum):
    """How a raw-cover identity value relates to classic OCR evidence."""

    OCR_EXACT = "ocr_exact"
    OCR_NORMALIZED = "ocr_normalized"
    VISUAL_ONLY = "visual_only"


class SlabService(str, Enum):
    """Third-party grading slab service."""
    CGC = "cgc"
    CBCS = "cbcs"
    PGX = "pgx"


class SlabMetadataSource(str, Enum):
    """Highest-priority source used for slab metadata."""
    LABEL_OCR = "label_ocr"
    FILENAME = "filename"
    USER = "user"


class SlabCertLookupEvidence(BaseModel):
    """Additive certificate lookup evidence for a slab label.

    Lookup corroborates visible label OCR. It may fill missing metadata, but
    never silently replaces OCR values; conflicts are listed on the parent
    SlabMetadata.cert_lookup_mismatches field.
    """

    status: str = Field(
        "not_run",
        description="success, skipped_no_valid_cert, skipped_non_cgc, error, etc.",
    )
    cert_no: Optional[str] = None
    service: Optional[str] = None
    title: Optional[str] = None
    issue_no: Optional[str] = None
    publisher: Optional[str] = None
    issue_date: Optional[str] = None
    grade: Optional[str] = None
    page_quality: Optional[str] = None
    restoration: Optional[str] = None
    error: Optional[str] = None
    filled_fields: List[str] = Field(default_factory=list)
    raw: Dict[str, Any] = Field(default_factory=dict)
    summary_text: Optional[str] = None


class IntakeVisionEvidence(BaseModel):
    """Auditable result of the first, format-neutral visual intake read.

    One quick VLM call classifies slab/raw/uncertain, validates the declared
    front/back slot, and extracts the visible identity fields appropriate to
    the image.  The declared upload slot is never silently replaced by the VLM
    side prediction.
    """

    book_format: IntakeBookFormat = IntakeBookFormat.UNCERTAIN
    provider_book_format: IntakeBookFormat = IntakeBookFormat.UNCERTAIN
    format_confidence: float = Field(0.0, ge=0.0, le=1.0)
    view_side: IntakeViewSide = IntakeViewSide.UNKNOWN
    view_confidence: float = Field(0.0, ge=0.0, le=1.0)
    declared_view: Optional[ViewSlot] = None
    declared_side: IntakeViewSide = IntakeViewSide.UNKNOWN
    view_mismatch: bool = False

    holder_present: Optional[bool] = None
    slab_label_present: Optional[bool] = None
    currency_or_price_context: Optional[bool] = None
    upc_context: Optional[bool] = None
    slab_service: Optional[SlabService] = None

    series_title: str = ""
    issue_number: str = ""
    publisher: str = ""
    cover_date: str = ""
    cover_price: str = ""
    variant_notes: str = ""
    grade: Optional[str] = None
    cert_no: Optional[str] = None
    page_quality: Optional[str] = None
    restoration: Optional[str] = None
    raw_lines: List[str] = Field(default_factory=list)
    field_confidence: Dict[str, float] = Field(default_factory=dict)

    decision_reasons: List[str] = Field(default_factory=list)
    rejection_reasons: List[str] = Field(default_factory=list)
    input_paths: Dict[str, str] = Field(default_factory=dict)
    model: str = "local_stub"
    latency_ms: float = 0.0
    error: Optional[str] = None
    raw_payload: Dict[str, Any] = Field(default_factory=dict)


class ComicIssueIdentity(BaseModel):
    """Issue identity supplied at intake and verified separately."""

    series_name: Optional[str] = Field(None, description="Series/title name")
    issue_number: Optional[str] = Field(None, description="Issue number")
    publisher: Optional[str] = Field(None, description="Publisher name")
    year: Optional[int] = Field(None, description="Publication or cover year")
    source: IdentitySource = Field(
        IdentitySource.USER_SUBMITTED,
        description="Where this identity came from",
    )
    verification_state: str = Field(
        "unverified",
        description=(
            "GCD/visual verification state: unverified, gcd_confirmed, "
            "gcd_not_found, gcd_conflict, visual_confirmed (clean-cover VLM "
            "match at/above the confidence floor), visual_conflict "
            "(clean-cover VLM found a different issue)"
        ),
    )
    gcd_issue_id: Optional[int] = None
    gcd_series_id: Optional[int] = None
    needs_user_confirmation: bool = Field(
        False,
        description=(
            "Set when clean-cover identity validation came back uncertain — "
            "the audit UI should let the user promote this to confirmed"
        ),
    )
    notes: Optional[str] = None


class SlabMetadata(BaseModel):
    """Slab label metadata detected at intake.

    Label OCR is authoritative when present. Filename/user values are retained
    only as lower-priority fallbacks or mismatch signals.
    """

    is_slabbed: bool = False
    slab_service: Optional[SlabService] = None
    cert_no: Optional[str] = None
    label_grade: Optional[str] = None
    label_page_quality: Optional[str] = None
    label_restoration: Optional[str] = None
    label_variant_notes: List[str] = Field(default_factory=list)
    label_raw_lines: List[str] = Field(default_factory=list)
    label_confidence: Optional[float] = Field(None, ge=0.0, le=1.0)
    metadata_source: Optional[SlabMetadataSource] = None
    grade_mismatch: bool = False
    label_crop_paths: Dict[str, str] = Field(default_factory=dict)
    rejected_cert_candidates: List[str] = Field(
        default_factory=list,
        description=(
            "cert_no candidates read off the slab label that failed "
            "plausibility validation (e.g. an issue number mistaken for a "
            "cert) and were dropped to None rather than accepted "
            "(WO-2026-07-10-G). Audit trail only; never used as a cert_no "
            "fallback."
        ),
    )
    cert_lookup: Optional[SlabCertLookupEvidence] = Field(
        None,
        description="Opt-in CGC certificate lookup evidence; additive only.",
    )
    cert_lookup_mismatches: List[str] = Field(
        default_factory=list,
        description=(
            "Fields where cert lookup disagreed with visible label OCR or "
            "already-established identity; audit-only, never auto-resolved."
        ),
    )


class MetadataFieldEdit(BaseModel):
    """Tracked user edit to a single identity/slab_metadata field.

    OCR/lookup values are the metadata source of truth but are editable by
    the user. Every edit preserves the pre-edit value and its source here —
    audit data even if never surfaced in the UI (same split philosophy as
    DefectEvidence's vlm_review_reasons / original_* fields). The ledger is
    append-only: a second edit of the same field adds a new entry rather than
    replacing the first.
    """

    field: str = Field(
        ...,
        description="Dotted path to the edited field, e.g. 'identity.series_name' or 'slab_metadata.cert_no'",
    )
    original_value: Optional[str] = Field(
        None, description="Value before this edit (None if the field was unset)"
    )
    original_source: Optional[str] = Field(
        None,
        description="Source of the pre-edit value, e.g. cover_ocr, label_ocr, user_submitted",
    )
    new_value: Optional[str] = Field(None, description="Value applied by this edit")
    edited_by: str = Field("user", description="Who made the edit, e.g. 'user'")
    edited_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp the edit was recorded",
    )


class CoverIdentityOCRRegion(BaseModel):
    """One normalized classic-OCR region carried in intake evidence."""

    text: str
    normalized_bbox: tuple[float, float, float, float] = Field(
        description="Normalized x, y, width, height in the source pass"
    )
    confidence: float = Field(0.0, ge=0.0, le=1.0)
    region_type: str = "other"
    source_pass: str = Field(description="full_cover or title_band")


class CoverIdentityBarcodeEvidence(BaseModel):
    """Deterministic UPC/EAN decode evidence from the front cover."""

    symbology: str
    digits: str
    source_crop: str = Field(description="full_cover or bottom_band")


class CoverIdentityEvidence(BaseModel):
    """Raw-cover OCR identity evidence for a single front-cover read.

    Produced by app.services.cover_identity_ocr (WO-2026-07-09-D2).
    Evidence, not ground truth: printed cover titles can be story
    blurbs/inner titles rather than canonical series names, and cover_date
    is prone to hallucination (see low_trust_fields).
    """

    series_title: str = ""
    issue_number: str = ""
    publisher: str = ""
    cover_date: str = ""
    cover_price: str = ""
    variant_notes: str = ""
    raw_lines: List[str] = Field(default_factory=list)
    field_confidence: Dict[str, float] = Field(
        default_factory=dict,
        description="Per-field OCR confidence, where the provider reported one",
    )
    field_provenance: Dict[str, IdentityFieldProvenance] = Field(
        default_factory=dict,
        description=(
            "Per-field relation to classic OCR: ocr_exact, ocr_normalized, "
            "or visual_only"
        ),
    )
    ocr_engine: str = Field(
        "", description="RapidOCR/ONNX Runtime versions plus model-bundle sha256"
    )
    ocr_regions: List[CoverIdentityOCRRegion] = Field(default_factory=list)
    ocr_latency_ms: float = Field(0.0, ge=0.0)
    barcode: Optional[CoverIdentityBarcodeEvidence] = None
    mode_used: str = Field(
        "title_band",
        description=(
            "Which read produced this evidence: title_band | full | "
            "full_plus_title_band"
        ),
    )
    low_trust_fields: List[str] = Field(
        default_factory=lambda: ["cover_date"],
        description="Fields that should never be treated as ground truth",
    )
    error: Optional[str] = Field(
        None, description="OCR/transport error, if the read failed or was unreachable"
    )
    response_diagnostics: Optional[OCRResponseDiagnostics] = None
    fusion_fallback_reason: Optional[str] = Field(
        None,
        description="Why optional local OCR was skipped before a hosted-only fallback",
    )


class IdentityMatchVerdict(BaseModel):
    """VLM verdict on whether a user's cover photo matches a clean reference.

    Produced by app.services.cover_identity_validation (WO-2026-07-09-D3).
    Identity evidence, like CoverIdentityEvidence — orchestration decides
    what to do with it (apply canonical values, flag a conflict, or ask the
    user to confirm); this model never mutates session state itself.
    """

    verdict: str = Field(
        "uncertain", description="same_issue | different_issue | uncertain"
    )
    confidence: float = Field(0.0, ge=0.0, le=1.0)
    matched_elements: List[str] = Field(
        default_factory=list,
        description="Subset of logo_trade_dress, cover_art, issue_number, cover_date, price_box",
    )
    mismatch_reasons: List[str] = Field(default_factory=list)
    response_diagnostics: Optional[OCRResponseDiagnostics] = None
    model: str = "local_stub"
    latency_ms: float = 0.0
    error: Optional[str] = Field(
        None, description="Transport/parse error, if the validation call failed"
    )


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------

class PremiumUploadRequest(BaseModel):
    """Metadata sent alongside each photo upload."""
    comic_id: str = Field(..., description="Unique comic identifier")
    view: ViewSlot = Field(..., description="Which slot this image fills")
    identity: Optional[ComicIssueIdentity] = None


class PremiumGradeRequest(BaseModel):
    """Trigger the full premium grading pipeline for a comic."""
    comic_id: str = Field(..., description="The comic to grade")
    # Optional user-provided metadata
    page_quality: Optional[str] = None
    notes: Optional[str] = None
    identity: Optional[ComicIssueIdentity] = None


# ---------------------------------------------------------------------------
# Evidence schemas
# ---------------------------------------------------------------------------

class GeometryMetrics(BaseModel):
    """Computed geometry of a defect instance."""
    area_px: float = Field(0.0, description="Defect area in pixels")
    area_pct: float = Field(0.0, description="Defect area as % of image")
    length_px: float = Field(0.0, description="Major axis length")
    width_px: float = Field(0.0, description="Minor axis length")
    aspect_ratio: float = Field(1.0, description="length / width")
    perimeter_px: float = Field(0.0, description="Contour perimeter (if mask)")


class CleanReferenceVLMSignal(BaseModel):
    """Advisory clean-reference VLM signal for a defect candidate.

    This is not a hard accept/reject decision. It records whether a VLM
    comparison against a clean same-issue cover supports the candidate as
    physical damage, contradicts it as printed/art/reference-matching signal,
    or is too uncertain because the reference is weak or mismatched.
    """

    reference_available: bool = Field(
        False, description="Whether a clean/reference cover was available"
    )
    reference_source: Optional[str] = Field(
        None, description="Reference provider or cache source"
    )
    reference_path: Optional[str] = Field(
        None, description="Local or object-store path for the reference image"
    )
    reference_url: Optional[str] = Field(
        None, description="External reference URL, when available"
    )
    reference_id: Optional[str] = Field(
        None, description="Catalog ID or provider key for the reference candidate"
    )
    view_side: Optional[str] = Field(
        None, description="Reference side: front, back, or unknown"
    )
    gcd_issue_id: Optional[int] = Field(
        None, description="GCD issue ID used to validate the reference"
    )
    gcd_series_id: Optional[int] = Field(
        None, description="GCD series ID used to validate the reference"
    )
    match_quality: Optional[str] = Field(
        None, description="VLM-rated reference match quality: good, partial, poor, wrong, none"
    )
    decision: Optional[str] = Field(
        None,
        description=(
            "Advisory decision: confirms_physical_defect, "
            "contradicts_physical_defect, uncertain, or not_available"
        ),
    )
    confidence: Optional[float] = Field(
        None, ge=0.0, le=1.0, description="VLM confidence in the advisory decision"
    )
    suggested_bbox: Optional[List[float]] = Field(
        None, description="Optional suggested [x, y, w, h] bbox in image pixels"
    )
    reason: Optional[str] = Field(
        None, description="Short explanation of the reference comparison"
    )
    alignment_status: Optional[str] = Field(
        None,
        description="Clean-reference alignment status: homography, resized, failed, or skipped",
    )
    alignment_quality: Optional[float] = Field(
        None,
        ge=0.0,
        le=1.0,
        description="Normalized alignment quality score when available",
    )
    homography_clean_to_scan: Optional[List[List[float]]] = Field(
        None,
        description="3x3 matrix mapping clean/aligned coordinates back to scan coordinates",
    )
    bbox_space: Optional[str] = Field(
        None, description="Coordinate space for suggested_bbox, when supplied"
    )
    provenance: Optional[str] = Field(
        None, description="Reference comparison provenance tag"
    )


class DefectSeverityAssessment(BaseModel):
    """Structured severity evidence for one defect instance."""

    level: SeverityLevel = Field(
        SeverityLevel.MINOR,
        description="Final severity band carried on the defect",
    )
    score_1_to_10: Optional[float] = Field(
        None,
        ge=0.0,
        le=10.0,
        description="Optional continuous severity estimate where 1 is trace/minor and 10 is severe",
    )
    source: str = Field(
        "heuristic",
        description="Primary severity source: heuristic, vlm, hybrid_cv, manual, or unknown",
    )
    method: str = Field(
        "geometry_heuristic",
        description="Method or lane that produced the severity estimate",
    )
    confidence: Optional[float] = Field(
        None,
        ge=0.0,
        le=1.0,
        description="Confidence in the severity estimate when available",
    )
    model: Optional[str] = Field(
        None,
        description="Model id for VLM-derived severity, e.g. Qwen, Gemini, or Sonnet",
    )
    rationale: Optional[str] = Field(
        None,
        description="Short visual or model rationale for the severity estimate",
    )
    evidence_sources: List[str] = Field(
        default_factory=list,
        description="Supporting inputs used for severity, e.g. vlm, geometry, dino_reference, sam3_geometry",
    )
    color_break: Optional[bool] = Field(
        None,
        description="Whether color break contributed to the severity assessment",
    )
    deduction_points_suggested: Optional[float] = Field(
        None,
        description="Optional model-suggested grading deduction associated with the severity",
    )


class CoverFootprintEvidence(BaseModel):
    """Nominal comic-cover footprint in detector-image coordinates.

    Only a resolved footprint may suppress a proposal. Ambiguous and
    unavailable footprints remain visible in telemetry and always fail open.
    """

    state: str = Field(
        "unavailable",
        description="resolved, ambiguous, or unavailable",
    )
    source: str = Field(
        "none",
        description=(
            "reference_homography, slab_book_window, image_quadrilateral, "
            "explicit_polygon, or none"
        ),
    )
    polygon_xy: List[List[float]] = Field(
        default_factory=list,
        description="Convex nominal cover polygon as detector-image [x, y] points",
    )
    image_width: int = Field(0, ge=0)
    image_height: int = Field(0, ge=0)
    mask_rle: Optional[str] = Field(
        None,
        description="Optional binary footprint mask in COCO RLE form",
    )
    image_to_cover_homography: Optional[List[List[float]]] = Field(
        None,
        description="3x3 matrix mapping detector-image coordinates into cover coordinates",
    )
    cover_to_image_homography: Optional[List[List[float]]] = Field(
        None,
        description="3x3 matrix mapping clean/cover coordinates into detector-image coordinates",
    )
    reason: Optional[str] = Field(
        None,
        description="Why this source resolved, failed, or remained ambiguous",
    )
    geometry_version: str = Field(
        "cover-footprint-v1",
        description="Version of the footprint extraction and relation contract",
    )


class SlabBookWindowEvidence(BaseModel):
    """Geometry for a comic cover extracted from a slab photograph.

    ``polygon_xy`` is always expressed in the retained full-slab image's
    coordinate space. Detector and VLM evidence for a resolved window use the
    perspective-corrected crop coordinate space instead.
    """

    state: str = Field("unavailable", description="resolved or unavailable")
    source: str = Field(
        "none",
        description="dominant_cover_quadrilateral, label_band_body_frame, or none",
    )
    polygon_xy: List[List[float]] = Field(
        default_factory=list,
        description="Cover/window polygon in full-slab image [x, y] coordinates",
    )
    source_image_width: int = Field(0, ge=0)
    source_image_height: int = Field(0, ge=0)
    crop_width: int = Field(0, ge=0)
    crop_height: int = Field(0, ge=0)
    perspective_rectified: bool = False
    reason: Optional[str] = None
    geometry_version: str = Field(
        "slab-book-window-v1",
        description="Version of the slab book-window extraction contract",
    )


class DefectEvidence(BaseModel):
    """Single defect instance with full evidence package.

    This is the core output of the premium segmentation model — richer
    than the quick-grade Defect schema and carries geometry for the
    rules engine.
    """
    id: str = Field(..., description="Unique defect instance ID")
    defect_type: str = Field(..., description="Class name from taxonomy")
    class_id: int = Field(..., description="Numeric class index")
    view: ViewSlot = Field(..., description="Which view this came from")

    # Detection
    bbox: List[float] = Field(..., description="[x, y, w, h] absolute pixels")
    confidence: float = Field(0.0, ge=0.0, le=1.0)
    origin_detection_id: Optional[str] = Field(
        None,
        description="Stable pre-finalization detection/candidate id used for audit joins",
    )
    origin_candidate_id: Optional[str] = Field(
        None,
        description="Original candidate id emitted by the proposal/judge harness",
    )
    family_packet_id: Optional[str] = Field(
        None,
        description="Spatial packet that jointly judged this proposal",
    )
    family_packet_schema_version: Optional[str] = None
    family_packet_member_ids: List[str] = Field(default_factory=list)
    family_packet_relationship: Optional[str] = Field(
        None,
        description=(
            "Per-member packet relationship: same_continuous_defect, "
            "co_located_distinct, or separate. Classification correction is "
            "carried separately. Archived v1 evidence may contain reclassify."
        ),
    )
    family_packet_canonical_candidate_id: Optional[str] = None
    family_packet_continuous_group_id: Optional[str] = Field(
        None,
        description=(
            "Audit-only deterministic group id for a validated continuous "
            "relationship; it is not necessarily eligible for final merging"
        ),
    )
    family_packet_consolidation_eligible: Optional[bool] = Field(
        None,
        description="Whether this member may be automatically consolidated after judging",
    )
    final_continuous_defect_id: Optional[str] = None
    final_continuous_defect_member_ids: List[str] = Field(default_factory=list)

    # Post-judge same-family combine (locked_same_family_combine, Robert 2026-10-11; v2 2026-10-19;
    # v3 and v4 2026-10-22)
    merged_member_ids: List[str] = Field(
        default_factory=list,
        description="Same-view, same-family evidence ids this box absorbed in the locked merge",
    )
    merged_member_boxes: List[List[float]] = Field(
        default_factory=list,
        description="Pre-combine [x, y, w, h] boxes: this defect's own first, then each absorbed member",
    )
    merge_policy: Optional[str] = Field(
        None, description="Locked merge policy that grew this box, when one did",
    )
    merge_capped_member_ids: List[str] = Field(
        default_factory=list,
        description=(
            "Absorbed members held back from widening the box: judge-rejected, or over a quarter of "
            "the view. Records tagged v3 also list refolded members here (see merge_refolded_member_ids)"
        ),
    )
    merge_refolded_member_ids: List[str] = Field(
        default_factory=list,
        description=(
            "Absorbed members released past the growth cap, then folded in because the final box "
            "wholly covers them (v4; issue #156). They do not widen the box and are also in "
            "merged_member_ids, never in merge_capped_member_ids"
        ),
    )
    merge_released_member_ids: List[str] = Field(
        default_factory=list,
        description="Members that would grow the box past the growth cap, released as their own boxes",
    )
    merge_released_from: Optional[str] = Field(
        None, description=(
            "The combined box this defect was released from (over the growth cap and not inside its final box)"
        ),
    )

    # Mask (optional — present when premium model produces it)
    mask_rle: Optional[str] = Field(
        None, description="Run-length encoded mask (COCO RLE)"
    )
    mask_quality_score: Optional[float] = Field(
        None, ge=0.0, le=1.0,
        description="Mask2Former bouncer quality score (0=rejected, 1=perfect mask)",
    )

    # Severity
    severity: SeverityLevel = Field(SeverityLevel.MINOR)
    severity_assessment: DefectSeverityAssessment = Field(
        default_factory=DefectSeverityAssessment,
        description="Structured severity source, score, rationale, and supporting evidence",
    )
    color_break: bool = Field(False, description="Whether a color break is present")

    # Geometry
    geometry: GeometryMetrics = Field(default_factory=GeometryMetrics)

    # Location
    proximity_zones: List[ProximityZone] = Field(
        default_factory=list,
        description="Structural zones this defect overlaps",
    )
    normalized_center: List[float] = Field(
        default_factory=lambda: [0.5, 0.5],
        description="[x, y] center in 0-1 coords",
    )

    # Evidence images (base64-encoded JPEGs from bouncer evidence packets)
    evidence_images: Optional[Dict[str, str]] = Field(
        None,
        description=(
            "Base64-encoded evidence images: "
            "'overlay' (mask on crop), 'masked_crop' (tight defect region)"
        ),
    )

    # Harness artifact IDs for the crops generated around this defect.
    # Keys are CropVariant values: "tight", "context", "zoom".
    # Consumers can resolve PIL images via the per-run ArtifactStore.
    crop_artifact_ids: Optional[Dict[str, str]] = Field(
        None,
        description=(
            "Harness CropArtifact IDs keyed by variant "
            "('tight', 'context', 'zoom')"
        ),
    )

    # Source tracking (three-stage pipeline)
    detection_source: Optional[str] = Field(
        None, description="Primary source: yolo, vlm, clean_diff, fused"
    )
    detector_confidence: Optional[float] = Field(
        None,
        ge=0.0,
        le=1.0,
        description="Original detector/proposer confidence before VLM adjustment",
    )
    pre_fusion_confidence: Optional[float] = Field(
        None,
        ge=0.0,
        le=1.0,
        description="Best member confidence before same-view proposal fusion boost",
    )
    post_fusion_confidence: Optional[float] = Field(
        None,
        ge=0.0,
        le=1.0,
        description="Detector/proposer confidence after same-view proposal fusion",
    )

    # Three-stage consensus metadata
    consensus_sources: List[str] = Field(
        default_factory=list,
        description="Which stages confirmed this defect: yolo, vlm, clean_diff",
    )
    consensus_count: int = Field(
        0, ge=0, le=3,
        description="Number of stages that confirmed this defect (0-3)",
    )
    consensus_group_id: Optional[str] = Field(
        None,
        description="Stable ID for the same-view proposal group that emitted this defect",
    )
    proposal_sources: List[str] = Field(
        default_factory=list,
        description="Detector/proposer sources fused into this candidate",
    )
    proposal_source_count: int = Field(
        0,
        ge=0,
        description="Distinct detector/proposer source count before VLM/diff consensus",
    )
    fused_group_size: int = Field(
        1,
        ge=1,
        description="Raw proposal count collapsed into this candidate",
    )
    fused_member_sources: List[str] = Field(
        default_factory=list,
        description="Proposal-source identity for every aligned raw fusion member",
    )
    fused_member_confidences: List[float] = Field(
        default_factory=list,
        description="Raw confidence for every aligned fusion member",
    )
    fused_member_classes: List[str] = Field(
        default_factory=list,
        description="Detector class for every aligned fusion member",
    )
    fused_member_detection_ids: List[str] = Field(
        default_factory=list,
        description="Detection ID for every aligned fusion member; blank when unavailable",
    )
    independent_corroboration: bool = Field(
        False,
        description=(
            "True only when at least two distinct proposal-source identities "
            "contributed to this same-view candidate"
        ),
    )
    geometry_snap_attempted: bool = Field(
        False,
        description="True when a structural-family bbox snapper was called",
    )
    geometry_snap_applied: bool = Field(
        False,
        description="True when the bbox was replaced by accepted snapped geometry",
    )
    geometry_snap_source: Optional[str] = Field(
        None,
        description="Geometry snap source, e.g. sam_box_prompt",
    )
    geometry_snap_original_bbox: Optional[List[float]] = Field(
        None,
        description="Original bbox before accepted geometry snapping",
    )
    geometry_snap_reason: Optional[str] = Field(
        None,
        description="Reason or note returned by the geometry snapper",
    )
    geometry_snap_reject_reason: Optional[str] = Field(
        None,
        description="Validation reason when a snap was rejected",
    )
    geometry_snap_iou: Optional[float] = Field(
        None,
        description="IoU between original proposal bbox and snapped bbox",
    )
    geometry_snap_area_ratio: Optional[float] = Field(
        None,
        description="Snapped bbox area divided by original proposal bbox area",
    )
    cover_footprint_relation: Optional[str] = Field(
        None,
        description="Proposal relation to the nominal cover: inside, boundary, outside, or unknown",
    )
    cover_footprint_source: Optional[str] = Field(
        None,
        description="Footprint source used to classify this proposal",
    )
    cover_footprint_gate_bypassed: bool = Field(
        False,
        description="True when a protected human/gold proposal survived an outside relation",
    )
    audit_auto_accept: bool = Field(
        False,
        description="True when an audit-derived calibration policy promoted this defect",
    )
    auto_accept_policy_version: Optional[str] = Field(
        None,
        description="Version of the audit calibration policy that promoted this defect",
    )
    auto_accept_reason: Optional[str] = Field(
        None,
        description="Machine-readable reason from the audit calibration policy",
    )
    auto_accept_accept_rate: Optional[float] = Field(
        None,
        description="Historical accepted rate for this family in the calibration export",
    )
    auto_accept_labeled_samples: Optional[int] = Field(
        None,
        description="Number of detector-originated labeled samples behind the calibration",
    )
    auto_accept_min_confidence: Optional[float] = Field(
        None,
        description="Confidence floor applied by the audit calibration policy",
    )
    auto_accept_training_export_eligible: bool = Field(
        False,
        description="True when the v3 training-truth tier also qualified this family",
    )
    auto_accept_training_min_confidence: Optional[float] = Field(
        None,
        description="Confidence floor for v3 training-truth eligibility",
    )
    auto_accept_severity_gate_passed: Optional[bool] = Field(
        None,
        description="Per-family v3 severity agreement gate used by audit import",
    )

    # Stage 2 VLM assessment (populated when VLM is available)
    vlm_severity: Optional[str] = Field(
        None, description="VLM-assessed severity (overrides heuristic when present)"
    )
    vlm_description: Optional[str] = Field(
        None, description="VLM natural-language defect description"
    )
    vlm_confidence_adjustment: Optional[float] = Field(
        None, description="VLM adjustment to detection confidence (-0.2 to +0.2)"
    )
    vlm_adjusted_confidence: Optional[float] = Field(
        None,
        ge=0.0,
        le=1.0,
        description="Confidence after VLM judge adjustment, when a judge ran",
    )
    vlm_judge_attempted: bool = Field(
        False, description="True when the family-lane VLM judge was attempted"
    )
    vlm_verdict: Optional[str] = Field(
        None, description="Family-lane VLM verdict: confirm, reject, uncertain, or abstain"
    )
    vlm_judge_call_count: int = Field(
        0,
        ge=0,
        description="Number of primary VLM calls used for this final judge verdict",
    )
    vlm_judge_visual_pass: Optional[str] = Field(
        None,
        description="Visual pass that produced the current VLM fields: single, context, zoom, disagreement_critic, or final",
    )
    vlm_qwen_codex_flow: Optional[str] = Field(
        None,
        description="Qwen-Codex flow identifier when context/zoom/disagreement arbitration ran",
    )
    vlm_final_judge_source: Optional[str] = Field(
        None,
        description="Arbitration source for the final VLM verdict, such as context_zoom_agreement or edge_consensus",
    )
    vlm_arbitration_reason: Optional[str] = Field(
        None,
        description="Short explanation of how context, zoom, critic, and edge policy produced the final verdict",
    )
    vlm_edge_consensus_required: bool = Field(
        False,
        description="True when the class required edge/staple consensus before accepting zoom-only damage",
    )
    vlm_edge_consensus_met: bool = Field(
        False,
        description="True when the Qwen-Codex edge consensus policy accepted physical edge/staple damage",
    )
    vlm_context_verdict: Optional[str] = Field(
        None, description="Context-first Qwen-Codex pass verdict"
    )
    vlm_context_visual_evidence: Optional[str] = Field(
        None, description="Context-first Qwen-Codex pass visual evidence"
    )
    vlm_context_reason: Optional[str] = Field(
        None, description="Context-first Qwen-Codex pass reason"
    )
    vlm_zoom_verdict: Optional[str] = Field(
        None, description="Zoom/enhanced Qwen-Codex pass verdict"
    )
    vlm_zoom_visual_evidence: Optional[str] = Field(
        None, description="Zoom/enhanced Qwen-Codex pass visual evidence"
    )
    vlm_zoom_reason: Optional[str] = Field(
        None, description="Zoom/enhanced Qwen-Codex pass reason"
    )
    vlm_critic_verdict: Optional[str] = Field(
        None, description="Disagreement critic verdict when context and zoom disagreed"
    )
    vlm_critic_visual_evidence: Optional[str] = Field(
        None, description="Disagreement critic visual evidence when run"
    )
    vlm_critic_reason: Optional[str] = Field(
        None, description="Disagreement critic reason when run"
    )
    vlm_visual_packet_ids: Optional[Dict[str, str]] = Field(
        None,
        description="Generated visual packet artifact IDs keyed by context, zoom, and critic",
    )
    vlm_visual_evidence: Optional[str] = Field(
        None, description="Short direct visual evidence returned by the VLM judge"
    )
    vlm_review_reasons: List[str] = Field(
        default_factory=list,
        description="Structured short reasons the VLM judge gave for human review",
    )
    vlm_color_fading_human_audit_required: bool = Field(
        False,
        description="True when the unconditional color-fading review policy applies",
    )
    vlm_color_fading_review_policy_version: Optional[str] = Field(
        None,
        description="Version of the unconditional color-fading review policy",
    )
    vlm_color_fading_judge_verdict_audit_only: Optional[str] = Field(
        None,
        description="Preserved judge verdict that cannot affect color-fading grading",
    )
    vlm_color_fading_automated_grade_excluded: bool = Field(
        False,
        description="True when color-fading evidence is excluded from automated grading",
    )
    vlm_corrected_from: Optional[str] = Field(
        None, description="Detector/proposer class before VLM class correction"
    )
    vlm_corrected_class: Optional[str] = Field(
        None, description="Canonical class selected by the VLM judge"
    )
    vlm_class_correction_reason: Optional[str] = Field(
        None, description="VLM reason attached to a class correction"
    )
    vlm_class_correction_ignored: bool = Field(
        False,
        description="True when a VLM class correction was recorded but intentionally not applied",
    )
    vlm_ignored_corrected_from: Optional[str] = Field(
        None,
        description="Original class for an ignored VLM class correction",
    )
    vlm_ignored_corrected_class: Optional[str] = Field(
        None,
        description="Canonical class proposed by the VLM but ignored by policy",
    )
    vlm_ignored_class_correction_reason: Optional[str] = Field(
        None,
        description="VLM reason attached to an ignored class correction",
    )
    vlm_rejected_model_claim: Optional[str] = Field(
        None,
        description="Model-proposed class claim rejected by human-grounded policy",
    )
    vlm_reclass_protection_reason: Optional[str] = Field(
        None,
        description="Policy reason for ignoring a VLM class correction",
    )
    vlm_alternative_classification: Optional[str] = Field(
        None,
        description="VLM alternative classification hint, e.g. foxing judged as stain/print_noise",
    )
    vlm_box_fit: Optional[str] = Field(
        None,
        description="VLM assessment of whether the proposal box fits the visible defect",
    )
    vlm_box_edit_hint: Optional[str] = Field(
        None,
        description="VLM hint for possible box edit action",
    )
    vlm_box_edit_recommended: Optional[bool] = Field(
        None,
        description="True when the VLM recommends human review of the proposal box placement",
    )
    vlm_box_edit_reason: Optional[str] = Field(
        None,
        description="Short VLM reason for the box edit hint",
    )
    vlm_corrected_bbox_xywh: Optional[List[float]] = Field(
        None,
        description="Validated VLM-suggested replacement [x, y, w, h] bbox in image pixels",
    )
    vlm_original_bbox: Optional[List[float]] = Field(
        None,
        description="Original bbox before an applied VLM bbox correction",
    )
    vlm_corrected_bbox: Optional[List[float]] = Field(
        None,
        description="Validated VLM corrected bbox before or after application",
    )
    vlm_bbox_edit_applied: bool = Field(
        False,
        description="True when the VLM corrected bbox replaced the proposal bbox",
    )
    vlm_bbox_edit_source: Optional[str] = Field(
        None,
        description="Source/policy path that applied the VLM bbox edit",
    )
    vlm_bbox_edit_verified: bool = Field(
        False,
        description="True when a second VLM pass verified the bbox edit before application",
    )
    vlm_bbox_edit_verification_required: bool = Field(
        False,
        description="True when bbox edit policy required a second VLM verification pass",
    )
    vlm_bbox_edit_iou: Optional[float] = Field(
        None,
        description="IoU between original and VLM-corrected bbox",
    )
    vlm_bbox_edit_area_ratio: Optional[float] = Field(
        None,
        description="Corrected bbox area divided by original bbox area",
    )
    vlm_bbox_edit_center_shift_px: Optional[float] = Field(
        None,
        description="Center shift in pixels between original and VLM-corrected bbox",
    )
    vlm_bbox_edit_ignored_reason: Optional[str] = Field(
        None,
        description="Reason a VLM corrected bbox was not applied",
    )
    vlm_bbox_edit_verification_reason: Optional[str] = Field(
        None,
        description="Reason returned by the second-pass bbox verifier",
    )
    vlm_required_missing: bool = Field(
        False,
        description="True when policy required VLM confirmation but no verdict was available",
    )
    vlm_required_missing_overridden: bool = Field(
        False,
        description="True when audit calibration explicitly overrode missing VLM confirmation",
    )
    vlm_rejected: bool = Field(
        False, description="True when the VLM judge explicitly rejected this proposal"
    )
    heuristic_rejected: bool = Field(
        False, description="True when the heuristic engine rejected this proposal"
    )
    heuristic_active_rejected: bool = Field(
        False,
        description="True when an active heuristic rejection blocked grading eligibility",
    )

    # Gemma describe fields (populated by class-selective Gemma describe service)
    gemma_description: Optional[str] = Field(
        None, description="Gemma visual description of the defect crop"
    )
    gemma_suggested_class: Optional[str] = Field(
        None, description="Gemma suggested class passed into the final judge"
    )
    gemma_severity: Optional[int] = Field(
        None, ge=0, le=10,
        description="Gemma severity estimate (1-10 scale, 0=not a defect)"
    )
    gemma_likely_defect: Optional[bool] = Field(
        None, description="Gemma assessment: is this a real defect?"
    )
    gemma_location: Optional[str] = Field(
        None, description="Gemma location description within crop"
    )

    # Depth assessment (populated from angled image comparison)
    depth_assessment: Optional[str] = Field(
        None, description="Physical depth: none, surface, shallow, deep, structural"
    )
    pressing_difficulty: Optional[str] = Field(
        None, description="Pressing difficulty: easy, moderate, difficult, impossible"
    )
    depth_confidence: Optional[float] = Field(
        None, ge=0.0, le=1.0,
        description="Confidence of depth assessment from angled view"
    )

    # Stage 3 clean diff stats (populated when diff is available)
    diff_stats: Optional[Dict[str, float]] = Field(
        None, description="Clean cover diff statistics (mean_de, max_de, ssim)",
    )

    # Reference existence-evidence flags. These corroborate a detector box for
    # trust-tier purposes but never count toward the grading consensus bar,
    # which requires a VLM verdict.
    clean_diff_evidence: bool = Field(
        False,
        description="Clean-cover diff region overlapped this detection (existence corroboration)",
    )
    dino_reference_evidence: bool = Field(
        False,
        description="DINO reference anomaly overlapped this detection (existence corroboration)",
    )
    matched_diff_iou: Optional[float] = Field(
        None, description="IoU of the matched clean-diff region"
    )
    matched_dino_iou: Optional[float] = Field(
        None, description="IoU of the strongest matched DINO anomaly component"
    )
    matched_dino_overlap_min: Optional[float] = Field(
        None,
        description="Overlap-over-min-area of the strongest matched DINO anomaly component",
    )

    # DINO clean-reference anomaly metadata. These are populated only for real
    # DINO-originated proposals or detector boxes explicitly carrying DINO
    # heatmap support.
    dino_anomaly_rank: Optional[int] = Field(
        None, ge=1, description="DINO proposal rank within the view"
    )
    dino_anomaly_score: Optional[float] = Field(
        None, description="Raw DINO clean-vs-scan anomaly score"
    )
    dino_anomaly_percentile: Optional[float] = Field(
        None, ge=0.0, le=100.0, description="DINO score percentile within the view"
    )
    dino_component_pad: Optional[float] = Field(
        None, description="Normalized pad applied when forming the DINO component box"
    )
    dino_model_id: Optional[str] = Field(
        None, description="DINO model used for the reference anomaly proposal"
    )
    dino_proposal_mode: Optional[str] = Field(
        None, description="DINO proposal mode: raw_tile, component, or patch_component"
    )
    dino_tile_count: Optional[int] = Field(
        None, ge=1, description="Number of DINO tiles/patches in the proposal"
    )
    dino_tile_indices: Optional[List[int]] = Field(
        None, description="DINO tile or patch indices that formed this proposal"
    )
    dino_heat_score: Optional[float] = Field(
        None, description="Highest overlapping DINO tile score for this detection bbox"
    )
    dino_heat_percentile: Optional[float] = Field(
        None,
        ge=0.0,
        le=100.0,
        description="Percentile of the highest overlapping DINO tile score",
    )
    dino_heat_tile_index: Optional[int] = Field(
        None, description="Tile or patch index for the highest overlapping DINO heat"
    )
    dino_heat_overlap_min: Optional[float] = Field(
        None,
        description="Overlap-over-min-area between bbox and the selected DINO heat tile",
    )
    dino_heat_iou: Optional[float] = Field(
        None, description="IoU between bbox and the selected DINO heat tile"
    )

    # Advisory clean-reference VLM signal. This helps explain why a defect was
    # surfaced but intentionally does not override human review or bbox edits.
    clean_reference_vlm: Optional[CleanReferenceVLMSignal] = Field(
        None, description="Advisory VLM signal from clean-reference comparison"
    )
    grade_eligible: Optional[bool] = Field(
        None,
        description=(
            "Pipeline grade gate decision. False means the defect may be shown for "
            "review/evidence but did not enter grade computation."
        ),
    )
    human_confirmed: bool = Field(
        False,
        description="True when a human audit lock accepted this exact defect snapshot",
    )
    needs_human_review: bool = Field(
        False,
        description="True when the pipeline surfaced this evidence for human QA outside grade computation",
    )
    human_review_reason_codes: List[str] = Field(
        default_factory=list,
        description="Machine-readable reasons this evidence should be surfaced for human QA",
    )
    gemini_review_recommended: bool = Field(
        False,
        description="True when Gemini verification is recommended for this candidate or zero-confirm cover signal",
    )
    zero_confirm_review_rank: Optional[int] = Field(
        None,
        ge=1,
        description="Rank within the zero-confirm human-QA candidate ordering, when applicable",
    )
    zero_confirm_suppressed: bool = Field(
        False,
        description=(
            "True when a zero-confirm cover surfaced this candidate in telemetry "
            "but did not promote it into the bounded human-QA top-K"
        ),
    )

    # Dedup metadata
    is_duplicate: bool = Field(False, description="Flagged as same-view or cross-view duplicate")
    primary_view: Optional[ViewSlot] = Field(
        None, description="If duplicate, which view is canonical"
    )


class ViewEvidence(BaseModel):
    """All defect evidence for one view."""
    view: ViewSlot
    original_filename: Optional[str] = Field(
        None,
        description="Client-provided filename retained for provenance",
    )
    canonical_filename: Optional[str] = Field(
        None,
        description="Identity-derived export/display filename; storage is not renamed",
    )
    image_width: int
    image_height: int
    native_image_width: Optional[int] = None
    native_image_height: Optional[int] = None
    working_image_width: Optional[int] = None
    working_image_height: Optional[int] = None
    used_native_image: bool = False
    resolution_mode: str = "working"
    cover_footprint: Optional[CoverFootprintEvidence] = Field(
        None,
        description="Nominal cover coordinates used by the topology-only proposal gate",
    )
    slab_book_window: Optional[SlabBookWindowEvidence] = Field(
        None,
        description="Full-slab geometry used to derive the detector-facing comic crop",
    )
    quality_gate: Optional[UploadQualityGateEvidence] = Field(
        None,
        description="Upload-time image-quality report, verdict, and acknowledgment provenance",
    )
    defects: List[DefectEvidence] = Field(default_factory=list)
    inference_ms: float = 0.0


class VLMAssessment(BaseModel):
    """Holistic VLM assessment for the full comic (Stage 3 output)."""
    overall_impression: Optional[str] = Field(
        None, description="CGC-style condition summary"
    )
    grade_modifier: float = Field(
        0.0, description="VLM adjustment to computed grade (-0.5 to +0.5)"
    )
    missed_defects: List[str] = Field(
        default_factory=list,
        description="Defects the VLM spotted that detection models missed",
    )
    grade_confidence: float = Field(
        0.5, ge=0.0, le=1.0,
        description="VLM confidence in the grade assessment",
    )
    advisory_provenance: str = Field(
        "holistic_vlm_advisory",
        description="Distinct provenance so holistic hints are not rendered as detected evidence",
    )
    missed_defect_hints: List[str] = Field(
        default_factory=list,
        description="Advisory missed-defect hints; not detector evidence",
    )


class PressingAnalysis(BaseModel):
    """Pressing feasibility assessment with optional ROI valuation."""
    recommendation: PressingRecommendation = PressingRecommendation.UNCERTAIN
    overall_score: float = Field(
        0.0, ge=0.0, le=1.0, description="0=no benefit, 1=highly pressable"
    )
    pressable_defects: List[str] = Field(
        default_factory=list,
        description="Defect IDs that could benefit from pressing",
    )
    non_pressable_defects: List[str] = Field(
        default_factory=list,
        description="Defect IDs that cannot be improved by pressing",
    )
    notes: List[str] = Field(default_factory=list)
    estimated_grade_improvement: Optional[float] = None

    # ROI valuation (populated when live pricing is available)
    estimated_current_value: Optional[float] = Field(
        None, description="FMV at current grade (from live pricing or static curve)"
    )
    estimated_pressed_value: Optional[float] = Field(
        None, description="FMV at projected post-press grade"
    )
    estimated_pressing_cost: float = Field(
        15.0, description="Estimated pressing service cost (CPR average)"
    )
    estimated_grading_fee: float = Field(
        45.0, description="Estimated CGC grading + shipping fee"
    )
    roi_percentage: Optional[float] = Field(
        None, description="Projected ROI as percentage"
    )
    roi_recommendation: Optional[str] = Field(
        None, description="hold | press | press_and_grade | sell_raw"
    )
    pricing_source: Optional[str] = Field(
        None, description="live | static | mixed"
    )


# ---------------------------------------------------------------------------
# Bouncer health metrics (SLO monitoring)
# ---------------------------------------------------------------------------

class BouncerHealthMetrics(BaseModel):
    """Per-job health metrics for the M2F bouncer gate.

    Tracked for SLO monitoring:
    - override_share > 0.35 sustained → distribution shift / model regression
    - rejection_rate sudden spikes → YOLO drift or new defect patterns
    """
    m2f_selected: int = 0
    m2f_kept: int = 0
    m2f_rejected: int = 0
    m2f_no_detect: int = 0
    critical_overrides: int = 0
    passthrough_count: int = 0

    # Ratios (computed)
    rejection_rate: float = 0.0
    override_share: float = 0.0

    # SLO flags
    override_share_alarm: bool = Field(
        False, description="True if override_share > SLO threshold (0.35)"
    )


# ---------------------------------------------------------------------------
# Response schemas
# ---------------------------------------------------------------------------

class PremiumJobStatus(BaseModel):
    """Status of an async premium grading job."""
    job_id: str
    comic_id: str
    status: str = "pending"  # pending | processing | complete | failed
    progress: float = 0.0  # 0.0 to 1.0
    message: Optional[str] = None
    triage_stage: Optional[str] = None
    triage_candidates_total: Optional[int] = None
    triage_candidates_remaining: Optional[int] = None
    result: Optional[Dict[str, Any]] = None


class AuditLockProvenance(BaseModel):
    """Immutable audit snapshot used to calculate a confirmed grade revision."""

    source_grade_record_id: str
    audit_session_ids: List[str] = Field(default_factory=list)
    locked_defect_ids: List[str] = Field(default_factory=list)
    locked_at: datetime
    locked_by: str
    schema_version: str = "audit-grade-lock-v1"


class PremiumGradeResult(BaseModel):
    """Full premium grading result (the money shot)."""
    model_config = {"protected_namespaces": ()}

    comic_id: str

    # Grades
    current_grade: str
    potential_grade: str
    grade_confidence: Optional[float] = Field(0.0, ge=0.0, le=1.0)
    grade_confidence_status: Optional[str] = Field(
        None,
        description="Structured grade confidence state, e.g. normal or degraded_no_vlm",
    )
    grade_range: Optional[List[float]] = None  # [min, max]
    identity: Optional[ComicIssueIdentity] = None
    slab_metadata: Optional[SlabMetadata] = None
    intake_evidence_by_view: Dict[str, IntakeVisionEvidence] = Field(
        default_factory=dict,
        description="Format-neutral slab/raw, view-side, and OCR intake evidence by view",
    )
    metadata_edits: List[MetadataFieldEdit] = Field(
        default_factory=list,
        description="Append-only ledger of tracked user edits to identity/slab_metadata fields",
    )
    cover_identity_evidence: Optional[CoverIdentityEvidence] = Field(
        None,
        description="Raw-cover OCR identity evidence (read-only audit data; None when the intake stage did not run)",
    )
    identity_match_verdict: Optional[IdentityMatchVerdict] = Field(
        None,
        description="Clean-cover VLM identity match verdict (read-only audit data; None when the stage did not run)",
    )

    # Page quality (from centerfold assessment)
    page_quality: Optional[str] = Field(
        None,
        description="Paper quality: white/off-white/cream/tan/brown (from centerfold)",
    )

    # Dimension scores (0.0 = perfect, 1.0 = destroyed)
    dimension_scores: Dict[str, float] = Field(default_factory=dict)

    # Per-view evidence
    views: List[ViewEvidence] = Field(default_factory=list)

    # Aggregated defects (deduplicated across views)
    defects: List[DefectEvidence] = Field(default_factory=list)
    defect_count: int = 0
    grade_input_defect_ids: List[str] = Field(
        default_factory=list,
        description=(
            "Exact serialized defect IDs supplied to grade computation. Review-only, "
            "rejected, duplicate, and unselected detector proposals are excluded."
        ),
    )

    # Pressing
    pressing: PressingAnalysis = Field(default_factory=PressingAnalysis)

    # VLM holistic assessment (Stage 3, optional)
    vlm_assessment: Optional[VLMAssessment] = Field(
        None, description="Holistic VLM assessment (Stage 3)"
    )

    # Bouncer health metrics (SLO monitoring)
    bouncer_health: Optional[BouncerHealthMetrics] = None

    # Evidence bundle path (sampled 1-per-N jobs for debugging/retraining)
    evidence_bundle_path: Optional[str] = Field(
        None, description="Path to persisted evidence bundle (sampled)"
    )

    # Warnings (circuit breakers, incomplete analysis)
    warnings: List[str] = Field(
        default_factory=list,
        description="Pipeline warnings — e.g. VLM circuit breaker tripped",
    )

    # Job/action semantics. These distinguish defect audit runs from grade runs.
    job_mode: Optional[str] = Field(
        None, description="Finalization mode, e.g. premium_grade or audit_single"
    )
    pipeline_action: Optional[str] = Field(
        None, description="Requested action: auditing or grading"
    )
    grade_scope: Optional[str] = Field(
        None, description="Scope of grade output, e.g. full_book or audit_only"
    )
    grading_status: Optional[str] = Field(
        None, description="Grade status, e.g. complete or not_requested"
    )
    audit_lock: Optional[AuditLockProvenance] = Field(
        None,
        description="Immutable human-audit snapshot that produced this grade revision",
    )

    # Metadata
    model_version: str = "premium-v0.3.0"
    pipeline_ms: float = 0.0
    views_processed: int = 0

    # Versioning (populated by pipeline)
    model_versions: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "Model/checkpoint metadata: yolo_sha256, m2f_sha256, "
            "model_role_policy, proposal_enhancer_model, vlm_judge_model, "
            "acquisition_target_families, vlm_taxonomy_policy, "
            "pipeline_action, and structured detector provenance such as "
            "rfdetr_specialists"
        ),
    )
    policy_version: Optional[str] = Field(
        None, description="Pipeline policy version (e.g. 'v4')"
    )
    telemetry_snapshot: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "Key metrics: vlm_calls, vlm_ms, budget_expanded, capped, "
            "cap_reason, pipeline_ms"
        ),
    )
    auto_accept_summary: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "Per-family audit auto-accept evaluations, acceptances, and rejection reasons"
        ),
    )

    @model_validator(mode="after")
    def sync_count(self) -> "PremiumGradeResult":
        if self.grading_status == "confirmed_after_audit" and self.audit_lock:
            self.defect_count = len(self.audit_lock.locked_defect_ids)
        else:
            if self.grade_confidence is None:
                raise ValueError("A worker result requires grade confidence")
            self.defect_count = len(self.defects)
        return self


# Fix forward reference for PremiumJobStatus
PremiumJobStatus.model_rebuild()


class ViewUploadStatus(BaseModel):
    """Status of a single view upload within a session."""
    view: ViewSlot
    uploaded: bool = False
    filename: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    native_width: Optional[int] = None
    native_height: Optional[int] = None
    resized_from_native: bool = False
    validation_errors: List[str] = Field(default_factory=list)
    original_filename: Optional[str] = None
    canonical_filename: Optional[str] = None
    intake_evidence: Optional[IntakeVisionEvidence] = None
    slab_metadata: Optional[SlabMetadata] = None
    slab_book_window: Optional[SlabBookWindowEvidence] = None
    quality_gate: Optional[UploadQualityGateEvidence] = None
    grading_ready: bool = True
    # wo20260822H: session's current slot plan at response time, AFTER any
    # slab auto-switch. Clients compare this to their declared plan and MUST
    # re-fetch the slot plan + re-render remaining required slots when it
    # differs (entire client obligation; no push, no polling change).
    effective_plan: Optional[str] = None
    # wo20260822H scope item 6 (design choice: additive boolean, not error-
    # string matching): True means intake could not resolve raw vs slab for
    # this view, grading is held, and the client should surface "confirm book
    # format" instead of silently stalling. Resolution UX stays at SetReview
    # per capture ADR Decision 11.
    intake_classification_blocked: bool = False


class PremiumSessionStatus(BaseModel):
    """Status of all 5 view uploads for a premium session."""
    comic_id: str
    identity: Optional[ComicIssueIdentity] = None
    slab_metadata: Optional[SlabMetadata] = None
    # wo20260822H: current plan plus audit of any server-side slab auto-switch.
    slot_plan: Optional[str] = Field(
        None,
        description="Session's current slot plan (post-switch effective plan)",
    )
    plan_switched_at: Optional[datetime] = Field(
        None,
        description="UTC timestamp of the slab-detected auto plan switch",
    )
    plan_switch_reason: Optional[str] = Field(
        None,
        description='Why the plan was switched server-side; "slab_detected" for wo20260822H auto-switches',
    )
    intake_evidence_by_view: Dict[str, IntakeVisionEvidence] = Field(
        default_factory=dict,
        description="Format-neutral intake evidence retained for every interpreted view",
    )
    metadata_edits: List[MetadataFieldEdit] = Field(
        default_factory=list,
        description="Append-only ledger of tracked user edits to identity/slab_metadata fields",
    )
    cover_identity_evidence: Optional[CoverIdentityEvidence] = Field(
        None,
        description="Raw-cover OCR identity evidence (read-only audit data; None when the intake stage did not run)",
    )
    identity_match_verdict: Optional[IdentityMatchVerdict] = Field(
        None,
        description="Clean-cover VLM identity match verdict (read-only audit data; None when the stage did not run)",
    )
    views: List[ViewUploadStatus] = Field(default_factory=list)
    ready_to_grade: bool = False
    required_views: List[ViewSlot] = Field(
        default_factory=lambda: [ViewSlot.FRONT_FLAT, ViewSlot.BACK_FLAT]
    )
    optional_views: List[ViewSlot] = Field(
        default_factory=lambda: [
            ViewSlot.FRONT_ANGLED,
            ViewSlot.BACK_ANGLED,
            ViewSlot.CENTERFOLD,
        ]
    )

    @model_validator(mode="after")
    def check_readiness(self) -> "PremiumSessionStatus":
        uploaded_views = {
            v.view for v in self.views if v.uploaded and v.grading_ready
        }
        self.ready_to_grade = all(
            rv in uploaded_views for rv in self.required_views
        )
        return self


# ---------------------------------------------------------------------------
# Grade record versioning & draft workflow schemas
# ---------------------------------------------------------------------------

class ModelVersions(BaseModel):
    """Model checkpoint hashes used for a grade."""
    yolo_sha256: str = Field(..., description="SHA256 of YOLO weights file")
    m2f_sha256: str = Field(..., description="SHA256 of M2F model.safetensors")
    vlm_model: str = Field(..., description="VLM model identifier")


class TelemetrySnapshot(BaseModel):
    """Key pipeline metrics captured at grade time."""
    vlm_calls: int = 0
    vlm_ms: float = 0.0
    budget_expanded: bool = False
    capped: bool = False
    cap_reason: Optional[str] = None
    pipeline_ms: float = 0.0


class GradeRecordResponse(BaseModel):
    """Response schema for a premium grade record."""
    model_config = {"protected_namespaces": ()}

    id: str
    comic_id: str
    status: str  # draft | confirmed | superseded
    current_grade: Optional[str] = None
    potential_grade: Optional[str] = None
    grade_confidence: Optional[float] = None
    model_versions: Optional[Dict[str, Any]] = None
    policy_version: Optional[str] = None
    telemetry_snapshot: Optional[Dict[str, Any]] = None
    version: int = 1
    confirmed_at: Optional[str] = None
    created_at: str
    feedback_count: int = 0
    grading_status: Optional[str] = None
    audit_locked: bool = False


class GradeRecordDetailResponse(BaseModel):
    """Full grade record including the complete grade result."""
    model_config = {"protected_namespaces": ()}

    id: str
    comic_id: str
    status: str
    grade_result: Dict[str, Any]
    model_versions: Optional[Dict[str, Any]] = None
    policy_version: Optional[str] = None
    telemetry_snapshot: Optional[Dict[str, Any]] = None
    version: int = 1
    confirmed_at: Optional[str] = None
    created_at: str
    feedbacks: List[Dict[str, Any]] = Field(default_factory=list)
    grading_status: Optional[str] = None
    audit_locked: bool = False


class FeedbackRequest(BaseModel):
    """Request to mark a grade or defect as incorrect."""
    feedback_type: str = Field(
        ...,
        description=(
            "One of: incorrect_grade, incorrect_defect, "
            "missing_defect, false_positive"
        ),
    )
    defect_id: Optional[str] = Field(
        None, description="Specific defect ID if applicable"
    )
    notes: Optional[str] = Field(
        None, description="User notes explaining the issue"
    )


class FeedbackResponse(BaseModel):
    """Response after recording feedback."""
    id: str
    grade_record_id: str
    feedback_type: str
    created_at: str
    total_feedbacks: int
