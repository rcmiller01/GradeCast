"""
Premium Grading Pipeline Service.

Implements the three-stage detection pipeline:
  Stage 1: YOLO26s + SAHI (proposal generation, high recall)
           Reuses existing SAHIDetector. Optionally refined by Mask2Former.
  Stage 2: Proposal enhancement + heuristics (context-aware)
           The current role policy uses GPT-5-mini as the proposal enhancer,
           preserving detector and enhancer provenance before heuristic routing.
  Stage 3: VLM judge/corrector
           The current role policy uses Gemini via OpenRouter to correct
           family/bbox/routing and decide review/training eligibility.
           Acquisition may target a narrow family set; the enhancer stays
           target-focused while the judge can correct against the full taxonomy.
  Optional clean cover diff (pixel-level ground truth)
           Compares front_flat scan against clean reference cover from
           CoverBrowser CDN (cached to S3). Uses CleanCoverDiffService.

Three-way fusion engine merges all stages with consensus scoring:
  3/3 stages agree → HIGH CONFIDENCE (boost to 0.90+)
  2/3 stages agree → CONFIRMED (boost to 0.85+)
  1/3 stage only  → keep if above threshold, else drop

Also handles:
  - Photo validation (5-slot schema with resolution checks)
  - Image preprocessing + resizing
  - ROI extraction from YOLO proposals
  - Evidence aggregation across views
  - Cross-view deduplication
  - Pressing likelihood scoring

Historical note: THREE_STAGE_PIPELINE.md is now retained for the rebuilt
Fast Grade pipeline contract. The live premium audit architecture is owned by
harness_pipeline.py and the current architecture decision docs.

IMPORTANT: This file does NOT import or modify any training code.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import hashlib
import logging
import math
import os
import re
import shutil
import time
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from PIL import Image, ImageOps

from app.core.condition_grading import round_to_valid_grade
from app.models.analysis import Defect
from app.models.pipeline_records import (
    ChallengerRecord,
    DecisionRecord,
    DetectorRecord,
    FamilyResult,
    ScoutRecord,
    SeverityRecord,
    StageRecord,
)
from app.models.premium import (
    BouncerHealthMetrics,
    CleanReferenceVLMSignal,
    ComicIssueIdentity,
    CoverIdentityEvidence,
    DefectEvidence,
    DefectSeverityAssessment,
    GeometryMetrics,
    IdentityMatchVerdict,
    IdentitySource,
    IntakeBookFormat,
    IntakeVisionEvidence,
    MetadataFieldEdit,
    PressingAnalysis,
    PressingRecommendation,
    PremiumGradeResult,
    PremiumSessionStatus,
    ProximityZone,
    SeverityLevel,
    SlabBookWindowEvidence,
    SlabMetadata,
    ViewEvidence,
    VLMAssessment,
    ViewSlot,
    ViewUploadStatus,
)
from app.services.artifact_store import ArtifactStore
from app.services.cover_identity_ocr import (
    extract_cover_identity,
    intake_identity_ocr_enabled,
)
from app.services.cover_identity_validation import (
    identity_match_min_confidence,
    validate_identity_against_reference,
)
from app.services.intake_vision import (
    IntakeVisionService,
    build_canonical_filename,
    cover_identity_from_intake,
    intake_vision_enabled,
    slab_metadata_from_intake,
)
from app.services.defect_class_relationships import (
    family_key_for_class,
    normalize_class_name,
)
from app.services.slab_intake import (
    SlabIntakeResult,
    SlabIntakeService,
    slab_intake_enabled,
)
from app.services.slab_metadata import merge_slab_metadata, parse_slab_label_identity
from app.services.upload_quality_gate import get_upload_quality_gate

logger = logging.getLogger(__name__)


def _format_cgc_grade(value: float) -> str:
    return f"{round_to_valid_grade(value):.1f}"


def _parse_grade(value: str) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _plain_str(value: Any) -> Optional[str]:
    """Stringify a metadata field value, unwrapping str-Enum members to their value.

    session["identity"]/session["slab_metadata"] are populated from
    model_dump() output, which keeps Enum fields (e.g. IdentitySource,
    SlabMetadataSource) as Enum instances in Python mode. str(enum_member)
    yields "ClassName.MEMBER" rather than the plain value, so unwrap via
    .value first.
    """
    if value is None:
        return None
    return str(getattr(value, "value", value))


def _year_from_issue_date(value: Any) -> Optional[int]:
    if value is None:
        return None
    match = re.search(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)", str(value))
    if not match:
        return None
    return int(match.group(1))


def _identity_values_differ(left: Any, right: Any) -> bool:
    return str(left).strip().lower() != str(right).strip().lower()


def _session_is_slab_detected(session: Dict[str, Any]) -> bool:
    """True when slab intake has already recorded an is_slabbed session.

    Used to gate the raw-cover identity OCR stage (WO-2026-07-09-D2) off for
    slabbed books, where slab label OCR is the authoritative identity path.
    """
    metadata = session.get("slab_metadata")
    if not metadata:
        return False
    return bool(metadata.get("is_slabbed"))


def slab_label_grade_bypass_enabled() -> bool:
    """Return whether confirmed slabs stop after authoritative label intake."""

    return os.getenv("SLAB_LABEL_GRADE_BYPASS_ENABLED", "0").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def slab_auto_switch_enabled() -> bool:
    """wo20260822H: whether a confirmed slab detection re-plans the session.

    Companion gate to SLAB_INTAKE_ENABLED (which governs whether slab
    detection runs at upload at all): SLAB_AUTO_SWITCH governs only what a
    CONFIRMED detection does — re-plan the session toward its declared plan's
    one-way ``slab_switches_to`` target. Default ON; setting it OFF preserves
    the previous detect-but-do-not-replan behavior as a rollback path.
    """

    return os.getenv("SLAB_AUTO_SWITCH", "1").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _apply_holistic_grade_experiment(
    *,
    current_grade: str,
    potential_grade: str,
    grade_confidence: float,
    vlm_assessment: VLMAssessment,
) -> tuple[str, str, float]:
    """Apply the default-off holistic grade experiment without illegal grades."""
    next_confidence = min(grade_confidence, vlm_assessment.grade_confidence)
    current_num = _parse_grade(current_grade)
    potential_num = _parse_grade(potential_grade)
    if current_num is None:
        return current_grade, potential_grade, next_confidence

    next_current = round_to_valid_grade(current_num + vlm_assessment.grade_modifier)
    next_potential = (
        round_to_valid_grade(potential_num)
        if potential_num is not None
        else None
    )
    if next_potential is not None and next_potential < next_current:
        next_potential = next_current

    return (
        _format_cgc_grade(next_current),
        _format_cgc_grade(next_potential) if next_potential is not None else potential_grade,
        next_confidence,
    )

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

UPLOAD_DIR = Path(os.getenv(
    "PREMIUM_UPLOAD_DIR",
    str(Path(__file__).resolve().parents[2] / "data" / "premium_uploads"),
))

MIN_LONG_SIDE = 800       # Reject if too small
TARGET_LONG_SIDE = 1200   # Resize to this
MAX_FILE_MB = 20          # Max upload size
DEFAULT_DETECTOR_TARGET_LONG_SIDE = 2400
DEFAULT_DETECTOR_MAX_PIXELS = 6_000_000
DEFAULT_SAHI_SLICE_SIZE = 512
DEFAULT_SAHI_OVERLAP_RATIO = 0.2


def _positive_int_env(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def adaptive_detector_dimensions(
    width: int,
    height: int,
    *,
    target_long_side: Optional[int] = None,
    max_pixels: Optional[int] = None,
) -> tuple[int, int, float]:
    """Choose a bounded detector size without imposing a capture resolution.

    Small captures pass through unchanged and are never upscaled. Larger phone
    images retain their aspect ratio while honoring both a configurable long
    side target and pixel budget.
    """
    width = max(1, int(width))
    height = max(1, int(height))
    target = target_long_side or _positive_int_env(
        "PREMIUM_DETECTOR_TARGET_LONG_SIDE",
        DEFAULT_DETECTOR_TARGET_LONG_SIDE,
    )
    pixel_budget = max_pixels or _positive_int_env(
        "PREMIUM_DETECTOR_MAX_PIXELS",
        DEFAULT_DETECTOR_MAX_PIXELS,
    )
    scale = min(
        1.0,
        target / max(width, height),
        math.sqrt(pixel_budget / (width * height)),
    )
    detector_width = max(1, int(round(width * scale)))
    detector_height = max(1, int(round(height * scale)))
    return detector_width, detector_height, min(
        detector_width / width,
        detector_height / height,
    )


def estimate_sahi_slices(
    width: int,
    height: int,
    *,
    slice_size: int = DEFAULT_SAHI_SLICE_SIZE,
    overlap_ratio: float = DEFAULT_SAHI_OVERLAP_RATIO,
) -> int:
    """Estimate the number of fixed SAHI tiles for resolution telemetry."""
    stride = max(1.0, slice_size * (1.0 - overlap_ratio))
    columns = max(1, math.ceil(max(0, width - slice_size) / stride) + 1)
    rows = max(1, math.ceil(max(0, height - slice_size) / stride) + 1)
    return columns * rows

# -- Grade versioning -------------------------------------------------------

CURRENT_POLICY_VERSION = "v4"
CURRENT_MODEL_ROLE_POLICY_VERSION = "premium-vlm-role-policy-2026-05-23"
DEFAULT_PROPOSAL_DETECTORS = "rfdetr,yoloe,yolo_sahi"
DEFAULT_PROPOSAL_ENHANCER_PROVIDER = "openai"
DEFAULT_PROPOSAL_ENHANCER_MODEL = "gpt-5-mini"
DEFAULT_VLM_JUDGE_PROVIDER = "openrouter"
DEFAULT_VLM_JUDGE_MODEL = "google/gemini-3.1-flash-image-preview"
DEFAULT_ACQUISITION_TARGET_FAMILIES = "water_damage,tape"
DEFAULT_VLM_TAXONOMY_POLICY = "target_enhancer_open_judge_16_family_plus_reject_buckets"
ENABLE_HOLISTIC_GRADE_ADJUSTMENT = (
    os.getenv("PREMIUM_ENABLE_HOLISTIC_GRADE_ADJUSTMENT", "0").lower()
    in {"1", "true", "yes", "on"}
)
DEFAULT_DINO_REFERENCE_MODEL = "facebook/dinov3-vits16-pretrain-lvd1689m"
V3_DIFF_COORDINATE_WIDTH = 1200.0

_sha256_cache: Dict[str, tuple[int, int, str]] = {}
DINO_REFERENCE_STATUS_CONTEXT: ContextVar[Optional[List[Dict[str, Any]]]] = ContextVar(
    "dino_reference_status_context",
    default=None,
)
DINO_REFERENCE_TILE_HEAT_CONTEXT: ContextVar[Optional[Dict[str, List[Dict[str, Any]]]]] = ContextVar(
    "dino_reference_tile_heat_context",
    default=None,
)
CLEAN_REFERENCE_DIFF_STATUS_CONTEXT: ContextVar[Optional[List[Dict[str, Any]]]] = ContextVar(
    "clean_reference_diff_status_context",
    default=None,
)


def _file_sha256(path: str) -> str:
    """Compute SHA256 of a file with module-level caching."""
    try:
        stat = os.stat(path)
        cache_key = (int(stat.st_mtime_ns), int(stat.st_size))
        cached = _sha256_cache.get(path)
        if cached is not None and cached[:2] == cache_key:
            return cached[2]
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        digest = h.hexdigest().upper()
        _sha256_cache[path] = (cache_key[0], cache_key[1], digest)
        return digest
    except (OSError, FileNotFoundError):
        return "UNAVAILABLE"


def _prepare_clean_diff_detections_for_fusion(
    diff_detections: List[Dict[str, Any]],
    *,
    view_slot: ViewSlot,
    img_w: int,
    img_h: int,
) -> List[Dict[str, Any]]:
    prepared: List[Dict[str, Any]] = []
    for detection in diff_detections:
        det = dict(detection)
        det["view"] = view_slot.value
        det["img_w"] = img_w
        det["img_h"] = img_h

        bbox = det.get("bbox")
        if str(det.get("bbox_space") or "").lower() not in {"image", "image_xyxy"}:
            try:
                x1, y1, x2, y2 = [float(value) for value in list(bbox or [])[:4]]
            except (TypeError, ValueError):
                prepared.append(det)
                continue

            source_w = _positive_float(
                det.get("coordinate_width")
                or det.get("bbox_coordinate_width")
                or det.get("source_width"),
                default=V3_DIFF_COORDINATE_WIDTH,
            )
            source_h = _positive_float(
                det.get("coordinate_height")
                or det.get("bbox_coordinate_height")
                or det.get("source_height"),
                default=source_w * (img_h / max(img_w, 1)),
            )
            scale_x = img_w / source_w
            scale_y = img_h / source_h
            det["source_bbox"] = [x1, y1, x2, y2]
            det["bbox"] = [
                max(0.0, min(float(img_w), x1 * scale_x)),
                max(0.0, min(float(img_h), y1 * scale_y)),
                max(0.0, min(float(img_w), x2 * scale_x)),
                max(0.0, min(float(img_h), y2 * scale_y)),
            ]

        det["bbox_space"] = "image_xyxy"
        prepared.append(det)
    return prepared


def _positive_float(value: Any, *, default: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _record_dino_reference_status(status: str, **details: Any) -> None:
    records = DINO_REFERENCE_STATUS_CONTEXT.get()
    if records is None:
        return
    record: Dict[str, Any] = {"status": status}
    record.update({key: value for key, value in details.items() if value is not None})
    records.append(record)


def _record_clean_reference_diff_status(status: str, **details: Any) -> None:
    """Record clean-diff stage telemetry without affecting stage behavior."""
    records = CLEAN_REFERENCE_DIFF_STATUS_CONTEXT.get()
    if records is None:
        return
    try:
        record: Dict[str, Any] = {"status": status}
        record.update({key: value for key, value in details.items() if value is not None})
        records.append(record)
    except Exception:
        logger.debug("Unable to append clean-reference diff telemetry", exc_info=True)


def _record_dino_reference_tile_heat(
    view_slot: ViewSlot | str,
    records: List[Dict[str, Any]],
) -> None:
    heat_by_view = DINO_REFERENCE_TILE_HEAT_CONTEXT.get()
    if heat_by_view is None:
        return
    view_name = view_slot.value if isinstance(view_slot, ViewSlot) else str(view_slot)
    heat_by_view[view_name] = [dict(record) for record in records]


# Defect types that respond to pressing
PRESSABLE_DEFECT_TYPES = {
    "spine_stress", "crease_bend", "corner_wear",
}

# Defect types that do NOT respond to pressing
NON_PRESSABLE_DEFECT_TYPES = {
    "tear_chip", "stain", "foxing", "writing_marking", "surface_wear",
    "tape", "spine_issue", "staple_detached", "detached_cover",
    "missing_piece", "water_damage", "color_fading", "staple_issue",
}

# After the taxonomy folds (spine_stress/spine_tick/spine_split ->
# spine_issue, staple_detached -> staple_issue), the severity band carries
# the distinction the old class split encoded: stress ticks land at
# NEGLIGIBLE-MODERATE, structural splits/attachment failure at MAJOR/SEVERE.
# Grading (condition_mapping.json keys) and pressability keep their
# per-class calibration by selecting the legacy key from the severity band;
# without this, folded spine ticks inherit spine_issue's structural grading
# weights and lose pressability.
MERGED_FAMILY_SEVERITY_SPLIT = {
    "spine_issue": {"low": "spine_stress", "high": "spine_issue"},
    "staple_issue": {"low": "staple_issue", "high": "staple_detached"},
}


def merged_family_grading_type(defect_type: Any, severity: Any) -> str:
    split = MERGED_FAMILY_SEVERITY_SPLIT.get(str(defect_type or ""))
    if not split:
        return str(defect_type or "")
    is_high = severity in (SeverityLevel.MAJOR, SeverityLevel.SEVERE)
    return split["high"] if is_high else split["low"]

# Proximity zone mapping based on normalized bbox center
# (x, y) in [0, 1] range
ZONE_BOUNDS = {
    ProximityZone.SPINE:       (0.00, 0.00, 0.12, 1.00),
    ProximityZone.TOP_EDGE:    (0.00, 0.00, 1.00, 0.08),
    ProximityZone.BOTTOM_EDGE: (0.00, 0.92, 1.00, 1.00),
    ProximityZone.LEFT_EDGE:   (0.00, 0.00, 0.08, 1.00),
    ProximityZone.RIGHT_EDGE:  (0.92, 0.00, 1.00, 1.00),
    ProximityZone.CORNER_TL:   (0.00, 0.00, 0.15, 0.15),
    ProximityZone.CORNER_TR:   (0.85, 0.00, 1.00, 0.15),
    ProximityZone.CORNER_BL:   (0.00, 0.85, 0.15, 1.00),
    ProximityZone.CORNER_BR:   (0.85, 0.85, 1.00, 1.00),
    ProximityZone.STAPLE_AREA: (0.00, 0.20, 0.12, 0.80),
    ProximityZone.CENTER:      (0.20, 0.20, 0.80, 0.80),
}

# YOLO class names (must match data.yaml order — 16-class taxonomy)
YOLO_CLASS_NAMES = [
    "spine_stress",       # 0
    "corner_wear",        # 1
    "crease_bend",        # 2
    "tear_chip",          # 3
    "stain",              # 4
    "foxing",             # 5
    "surface_wear",       # 6
    "writing_marking",    # 7
    "tape",               # 8
    "spine_issue",        # 9
    "staple_detached",    # 10
    "detached_cover",     # 11
    "missing_piece",      # 12
    "water_damage",       # 13
    "color_fading",       # 14
    "staple_issue",       # 15
]

# ---------------------------------------------------------------------------
# Ablation mode: controls which pipeline variant runs
# ---------------------------------------------------------------------------
#   "bouncer"        — YOLO → M2F quality gate → VLM (default, production)
#   "bouncer_no_gate"— YOLO → M2F evidence (no rejection) → VLM
#   "legacy"         — YOLO → VLM directly (pre-bouncer behaviour)
PIPELINE_MODE = os.getenv("PREMIUM_PIPELINE_MODE", "bouncer")

# ---------------------------------------------------------------------------
# Bouncer config (Mask2Former quality gate)
# ---------------------------------------------------------------------------

# Budget-based top-K: total M2F invocations per view, split by class priority
M2F_TOP_K_PER_VIEW = 15          # kept for backward compat (eval harness reads it)
M2F_BUDGET_BASE = 10             # default budget (matches AR@10 headline metric)
M2F_BUDGET_EXPANDED = 15         # moderate expansion (was 20; keeps calls under SLO)
M2F_BUDGET_EXPANDED_MAX = 20     # reserved for high_value + high_uncertainty only
M2F_BUDGET_CRITICAL_RATIO = 0.6  # 60% of budget for critical classes
M2F_BUDGET_NONCRITICAL_RATIO = 0.4

# Adaptive K expansion triggers — require 2+ signals to expand (hysteresis)
# Individual signals are counted; expansion fires only when signal_count >= 2
# (or >= 1 in foxing audit mode, but with a stricter confidence threshold).
ADAPTIVE_K_LOW_CONF_THRESHOLD = 0.30   # Median YOLO conf below this → signal (was 0.35)
ADAPTIVE_K_RISK_ZONE_RATIO = 0.60      # If >=60% detections in risk zones → signal (was 0.50)
ADAPTIVE_K_MIN_SIGNALS = 2             # Require 2+ signals to expand (normal mode)
ADAPTIVE_K_MIN_SIGNALS_FOXING = 1      # Foxing mode: 1 signal sufficient

# Tail-mass gate: only expand if ranks 11-15 have enough confidence
# to justify the extra M2F invocations.  Sum of YOLO confidences for
# detections at indices [10..14] must exceed this threshold.
TAIL_MASS_THRESHOLD = 1.0              # ~0.2 avg confidence across 5 tail items

# Legacy aliases (used internally in budget select)
M2F_BUDGET_TOTAL = M2F_BUDGET_BASE
M2F_BUDGET_CRITICAL = int(M2F_BUDGET_BASE * M2F_BUDGET_CRITICAL_RATIO)
M2F_BUDGET_NONCRITICAL = M2F_BUDGET_BASE - M2F_BUDGET_CRITICAL

# Zone priority scoring: bonus added to YOLO confidence for ranking
# Spine/corner detections get boosted so they win ties within their budget
ZONE_PRIORITY_BONUS = {
    ProximityZone.SPINE: 0.10,
    ProximityZone.CORNER_TL: 0.08,
    ProximityZone.CORNER_TR: 0.08,
    ProximityZone.CORNER_BL: 0.08,
    ProximityZone.CORNER_BR: 0.08,
    ProximityZone.STAPLE_AREA: 0.05,
    ProximityZone.TOP_EDGE: 0.03,
    ProximityZone.BOTTOM_EDGE: 0.03,
}

# Risk zones that trigger budget expansion (spine + all corners)
ADAPTIVE_K_RISK_ZONES = {
    ProximityZone.SPINE,
    ProximityZone.CORNER_TL, ProximityZone.CORNER_TR,
    ProximityZone.CORNER_BL, ProximityZone.CORNER_BR,
}

# Bouncer threshold: minimum mask quality to pass to VLM
M2F_QUALITY_THRESHOLD = 0.35

# ROI crop padding for M2F inference
M2F_CROP_CONTEXT_RATIO = 0.3

# Per-class M2F confidence thresholds for crop inference.
# Tuned from Phase 1 sweep: Run 2 (eos=0.02) is the base model.
# Classes where Run 1 was stronger get raised thresholds to keep precision.
# Classes where Run 2 excels get lowered thresholds to maximize recall.
M2F_CLASS_CONFIDENCE: dict[str, float] = {
    # Tighter: Run 1 had stronger AR@10 for these classes
    "spine_stress":    0.20,
    "corner_wear":     0.20,
    "foxing":          0.20,
    # Looser: Run 2 shines on these (crease_bend AR@10 0.458 vs 0.078)
    "crease_bend":     0.10,
    "stain":           0.10,
    "writing_marking": 0.12,
    # Balanced
    "tear_chip":       0.15,
    "surface_wear":    0.15,
}
M2F_DEFAULT_CROP_CONFIDENCE = 0.15  # For new taxonomy classes not in dict

# Include base64 evidence images in DefectEvidence (disable for batch mode)
INCLUDE_EVIDENCE_IMAGES = True

# Critical-class override: these classes bypass the quality gate when YOLO
# confidence is high OR when the class is inherently hard to segment (diffuse
# regions, subtle texture). They still get evidence if M2F found something.
CRITICAL_CLASSES = {"stain", "corner_wear", "foxing", "surface_wear"}

# YOLO confidence above which a critical-class detection bypasses the gate
CRITICAL_CLASS_CONF_OVERRIDE = 0.45

# ---------------------------------------------------------------------------
# Foxing audit mode — higher-res crops, expanded budget, specialized VLM prompt.
# Buys time to decide whether foxing becomes a texture model.
# ---------------------------------------------------------------------------
FOXING_AUDIT_MODE = True
FOXING_CONTEXT_RATIO = 0.5   # vs default 0.3 — larger context reveals speckle pattern
FOXING_DENSITY_TRIGGER = 4   # >=N foxing YOLO detections → expansion signal (was 2→3→4)

# ---------------------------------------------------------------------------
# Heuristics engine — class-specific CV feature extraction
# Three modes: "off" (disabled), "log" (observe only), "active" (routing)
# ---------------------------------------------------------------------------
HEURISTICS_MODE = os.getenv("ENABLE_HEURISTICS_STAGE", "off").lower()

# ---------------------------------------------------------------------------
# Operating targets (provisional SLOs for telemetry-driven tuning)
# These are the knobs you tune: thresholds, top-K expansion triggers,
# foxing density trigger — telemetry tells you when you're off-target.
# ---------------------------------------------------------------------------
SLO_VLM_CALLS_P95 = 9          # per-image total VLM call count p95 (8 defect + 1 holistic)
SLO_VLM_MS_P95 = 30000         # per-image VLM latency p95 target (ms)
SLO_BUDGET_EXPANDED_PCT = 40   # alert if >40% of jobs expand top-K budget
SLO_PREDS_PER_CROP_P95 = 40    # preds/crop p95 target (cost proxy)
# Note: cap_rate is observability, not a failure SLO.  Alert only on
# week-over-week spikes, not on absolute %.  Capped images still get
# the top-8 priority-scored defect calls, so quality is preserved.

# ---------------------------------------------------------------------------
# Passthrough priority queue (Option A: controls VLM spend on proposal tails)
# ---------------------------------------------------------------------------

# Priority levels assigned by bouncer:
#   "high"   — M2F refined + quality passed
#   "medium" — critical-class override (bypassed gate)
#   "low"    — passthrough (not selected for M2F)

# Max low-priority detections that get VLM verification per image
VLM_MAX_LOW_PRIORITY = 3

# Min YOLO confidence for low-priority detections to qualify for VLM
VLM_LOW_PRIORITY_MIN_CONF = 0.50

# ---------------------------------------------------------------------------
# Health alarm SLO thresholds
# ---------------------------------------------------------------------------

# override_share > this for a single job triggers alarm flag on the result.
# Sustained violations (>35% for a week) indicate distribution shift,
# YOLO drift, or M2F regression.
OVERRIDE_SHARE_SLO_THRESHOLD = 0.35

# ---------------------------------------------------------------------------
# Evidence bundle sampling
# ---------------------------------------------------------------------------

# Persist 1 out of every N premium jobs to disk for debugging + retraining.
# Set to 0 to disable.
EVIDENCE_BUNDLE_SAMPLE_RATE = 100

# Directory for persisted evidence bundles (relative to repo root or absolute)
EVIDENCE_BUNDLE_DIR = os.getenv(
    "EVIDENCE_BUNDLE_DIR",
    str(Path(__file__).resolve().parents[2] / "evidence_bundles"),
)


# ---------------------------------------------------------------------------
# Adaptive budget helper
# ---------------------------------------------------------------------------

def _compute_adaptive_budget(
    detections: List[Dict[str, Any]],
    img_w: int,
    img_h: int,
    session_meta: Optional[Dict[str, Any]] = None,
    view: Optional[ViewSlot] = None,
) -> Tuple[int, int, str]:
    """Compute M2F budget dynamically based on detection uncertainty.

    Returns (critical_budget, noncritical_budget, expansion_reason).
    Default K=10 (matches AR@10 headline metric).

    Expansion policy (hysteresis):
      - Normal mode: requires 2+ independent signals to expand (K=15).
        Only escalates to K=20 for high_value + high_uncertainty.
      - Foxing audit mode: requires 1+ signal, but uses stricter
        confidence threshold.
      - Each trigger contributes a "signal" to the count.
    """
    budget = M2F_BUDGET_BASE
    reasons: List[str] = []

    if not detections:
        crit = int(budget * M2F_BUDGET_CRITICAL_RATIO)
        return crit, budget - crit, "default"

    # -- Collect expansion signals ----------------------------------------

    # Signal 1: Low median YOLO confidence → uncertain detections
    confs = sorted(d.get("confidence", 0) for d in detections)
    median_conf = confs[len(confs) // 2]
    is_uncertain = median_conf < ADAPTIVE_K_LOW_CONF_THRESHOLD
    if is_uncertain:
        reasons.append(f"low_median_conf({median_conf:.2f})")

    # Signal 2: High-value book flag from session metadata
    is_high_value = bool(session_meta and session_meta.get("high_value"))
    if is_high_value:
        reasons.append("high_value_book")

    # Signal 3: >=50% detections in risk zones (spine/corners)
    risk_count = 0
    for d in detections:
        bbox = d.get("bbox", [0, 0, 0, 0])
        zones = classify_proximity_zones(bbox, img_w, img_h, view)
        if any(z in ADAPTIVE_K_RISK_ZONES for z in zones):
            risk_count += 1
    is_risk_heavy = (
        len(detections) > 0
        and risk_count / len(detections) >= ADAPTIVE_K_RISK_ZONE_RATIO
    )
    if is_risk_heavy:
        reasons.append(f"risk_zone_heavy({risk_count}/{len(detections)})")

    # Signal 4 (Foxing Audit): >=N foxing YOLO detections
    is_foxing_dense = False
    if FOXING_AUDIT_MODE:
        foxing_count = sum(
            1 for d in detections
            if d.get("class_name", "") == "foxing"
        )
        if foxing_count >= FOXING_DENSITY_TRIGGER:
            is_foxing_dense = True
            reasons.append(f"foxing_audit({foxing_count})")

    # -- Apply expansion gating -------------------------------------------

    signal_count = len(reasons)
    min_signals = (
        ADAPTIVE_K_MIN_SIGNALS_FOXING if FOXING_AUDIT_MODE and is_foxing_dense
        else ADAPTIVE_K_MIN_SIGNALS
    )

    if signal_count >= min_signals:
        # Tail-mass gate: only expand if ranks 11-15 carry enough
        # confidence to justify extra M2F invocations.
        sorted_confs = sorted(
            (d.get("confidence", 0) for d in detections), reverse=True
        )
        tail_start = M2F_BUDGET_BASE       # items beyond the base budget
        tail_end = M2F_BUDGET_EXPANDED      # up to the expanded ceiling
        tail_confs = sorted_confs[tail_start:tail_end]
        tail_mass = sum(tail_confs)

        if tail_mass >= TAIL_MASS_THRESHOLD:
            # Tier 2 expansion (K=20): only for high_value + uncertain
            if is_high_value and is_uncertain:
                budget = M2F_BUDGET_EXPANDED_MAX
            else:
                budget = M2F_BUDGET_EXPANDED
            reasons.append(f"tail_mass({tail_mass:.2f})")
        else:
            # Signals present but tail too thin to justify expansion
            reasons.append(f"tail_gate_blocked({tail_mass:.2f}<{TAIL_MASS_THRESHOLD})")

    reason = "+".join(reasons) if reasons else "default"
    if signal_count < min_signals and reasons:
        reason = f"suppressed({reason})"  # signals present but below threshold

    crit = int(budget * M2F_BUDGET_CRITICAL_RATIO)
    noncrit = budget - crit
    return crit, noncrit, reason


# ---------------------------------------------------------------------------
# In-memory job store (replace with Redis/DynamoDB in prod)
# ---------------------------------------------------------------------------

_sessions: Dict[str, Dict[str, Any]] = {}   # comic_id → session data
_jobs: Dict[str, Dict[str, Any]] = {}        # job_id → job status


class SlotPlanConflict(Exception):
    """Session plan conflict (wo20260822A): re-declaration or bad switch."""

    def __init__(self, message: str, *, declared: str, session: Optional[str]):
        super().__init__(message)
        self.declared = declared
        self.session = session


# ---------------------------------------------------------------------------
# Photo Validation
# ---------------------------------------------------------------------------

class PhotoValidator:
    """Validate uploaded images for the premium pipeline."""

    @staticmethod
    def validate_image(
        file_bytes: bytes,
        filename: str,
        view: ViewSlot,
        *,
        allow_low_resolution: bool = False,
    ) -> Tuple[bool, List[str], Optional[Image.Image]]:
        """Validate an uploaded image.

        Returns (is_valid, errors, pil_image_or_None).
        """
        errors: List[str] = []

        # Size check
        size_mb = len(file_bytes) / (1024 * 1024)
        if size_mb > MAX_FILE_MB:
            errors.append(f"File too large: {size_mb:.1f} MB (max {MAX_FILE_MB} MB)")

        # Format check
        try:
            import io
            img = Image.open(io.BytesIO(file_bytes))
            img = ImageOps.exif_transpose(img)
            img.load()  # Force decode after normalizing orientation
            img = img.copy()
        except Exception as e:
            errors.append(f"Invalid image format: {e}")
            return False, errors, None

        # Resolution check
        w, h = img.size
        long_side = max(w, h)
        if long_side < MIN_LONG_SIDE and not allow_low_resolution:
            errors.append(
                f"Resolution too low: {w}x{h} "
                f"(need {MIN_LONG_SIDE}px on long side)"
            )

        # Aspect ratio sanity (comics are roughly 2:3)
        aspect = max(w, h) / max(min(w, h), 1)
        if aspect > 4.0:
            errors.append(
                f"Unusual aspect ratio {aspect:.1f}:1 — "
                "expected a comic cover, not a panorama"
            )

        if errors:
            return False, errors, img

        return True, [], img

    @staticmethod
    def resize_to_target(img: Image.Image) -> Image.Image:
        """Resize so the long side = TARGET_LONG_SIDE, preserving aspect."""
        w, h = img.size
        long_side = max(w, h)
        if long_side <= TARGET_LONG_SIDE:
            return img  # Already small enough

        scale = TARGET_LONG_SIDE / long_side
        new_w = int(w * scale)
        new_h = int(h * scale)
        return img.resize((new_w, new_h), Image.LANCZOS)

    @staticmethod
    def detector_working_copy(img: Image.Image) -> tuple[Image.Image, Dict[str, Any]]:
        """Create the adaptive, inference-only derivative and its telemetry."""
        source_width, source_height = img.size
        target_long_side = _positive_int_env(
            "PREMIUM_DETECTOR_TARGET_LONG_SIDE",
            DEFAULT_DETECTOR_TARGET_LONG_SIDE,
        )
        max_pixels = _positive_int_env(
            "PREMIUM_DETECTOR_MAX_PIXELS",
            DEFAULT_DETECTOR_MAX_PIXELS,
        )
        detector_width, detector_height, scale = adaptive_detector_dimensions(
            source_width,
            source_height,
            target_long_side=target_long_side,
            max_pixels=max_pixels,
        )
        if (detector_width, detector_height) == (source_width, source_height):
            detector_image = img
            mode = "native"
        else:
            detector_image = img.resize(
                (detector_width, detector_height),
                Image.LANCZOS,
            )
            mode = "adaptive"
        return detector_image, {
            "detector_width": detector_width,
            "detector_height": detector_height,
            "detector_source_width": source_width,
            "detector_source_height": source_height,
            "detector_scale": round(scale, 6),
            "detector_resolution_mode": mode,
            "detector_target_long_side": target_long_side,
            "detector_max_pixels": max_pixels,
            "estimated_sahi_slices": estimate_sahi_slices(
                detector_width,
                detector_height,
            ),
        }

    @staticmethod
    def native_suffix(filename: str) -> str:
        suffix = Path(filename or "").suffix.lower()
        if suffix in {".jpg", ".jpeg", ".png", ".webp"}:
            return suffix
        return ".jpg"

    @staticmethod
    def save_normalized_native(img: Image.Image, path: Path) -> None:
        suffix = path.suffix.lower()
        if suffix in {".jpg", ".jpeg"}:
            save_img = img.convert("RGB") if img.mode != "RGB" else img
            save_img.save(str(path), "JPEG", quality=95)
            return
        if suffix == ".png":
            img.save(str(path), "PNG")
            return
        if suffix == ".webp":
            save_img = img.convert("RGB") if img.mode not in {"RGB", "RGBA"} else img
            save_img.save(str(path), "WEBP", quality=95)
            return

        save_img = img.convert("RGB") if img.mode != "RGB" else img
        save_img.save(str(path), "JPEG", quality=95)


# ---------------------------------------------------------------------------
# ROI Extraction
# ---------------------------------------------------------------------------

class ROIExtractor:
    """Extract defect ROI crops from YOLO proposal boxes.

    Strangler-fig: delegates geometry to CropService so there is one
    canonical implementation.  The static method API is preserved for
    backward compatibility with existing call sites.
    """

    @staticmethod
    def extract_roi_crop(
        img: Image.Image,
        bbox: List[float],
        context_ratio: float = 0.3,
        min_crop_px: int = 64,
    ) -> Tuple[Image.Image, List[float]]:
        """Crop an ROI around a detection with context padding.

        Delegates to CropService.extract_only() so that geometry lives in
        exactly one place (CropService) and both code paths remain identical.

        Args:
            img: Full image
            bbox: [x, y, w, h] in absolute pixels (COCO format)
            context_ratio: Extra padding around the bbox
            min_crop_px: Minimum crop dimension

        Returns:
            (cropped_image, adjusted_bbox_in_crop)
        """
        from app.services.crop_service import get_crop_service
        return get_crop_service().extract_only(
            img, bbox, context_ratio=context_ratio, min_crop_px=min_crop_px,
        )


# ---------------------------------------------------------------------------
# Evidence Construction
# ---------------------------------------------------------------------------

def classify_proximity_zones(
    bbox: List[float],
    img_w: int,
    img_h: int,
    view: Optional[ViewSlot] = None,
) -> List[ProximityZone]:
    """Determine which structural zones a defect overlaps."""
    x, y, w, h = bbox
    cx = (x + w / 2) / img_w
    cy = (y + h / 2) / img_h
    is_back_view = view in {ViewSlot.BACK_FLAT, ViewSlot.BACK_ANGLED}

    zones = []
    for zone, (zx1, zy1, zx2, zy2) in ZONE_BOUNDS.items():
        zone_cx = 1.0 - cx if is_back_view and zone in {
            ProximityZone.SPINE,
            ProximityZone.STAPLE_AREA,
        } else cx
        if zx1 <= zone_cx <= zx2 and zy1 <= cy <= zy2:
            zones.append(zone)

    if not zones:
        zones.append(ProximityZone.CENTER)

    return zones


def _sahi_xyxy_to_xywh(bbox: List[float]) -> List[float]:
    """Convert SAHI/YOLO [x1, y1, x2, y2] output to COCO [x, y, w, h]."""
    x1, y1, x2, y2 = [float(v) for v in bbox]
    return [x1, y1, max(0.0, x2 - x1), max(0.0, y2 - y1)]


def _xywh_to_normalized_xyxy(
    bbox: List[float],
    img_w: int,
    img_h: int,
) -> List[float]:
    """Convert COCO [x, y, w, h] pixels to normalized [x1, y1, x2, y2]."""
    x, y, w, h = [float(v) for v in bbox]
    return [
        max(0.0, min(1.0, x / max(img_w, 1))),
        max(0.0, min(1.0, y / max(img_h, 1))),
        max(0.0, min(1.0, (x + w) / max(img_w, 1))),
        max(0.0, min(1.0, (y + h) / max(img_h, 1))),
    ]


def compute_geometry(
    bbox: List[float],
    img_w: int,
    img_h: int,
    mask_rle: Optional[str] = None,
) -> GeometryMetrics:
    """Compute geometric measurements for a defect.

    When mask_rle is available (from Mask2Former Stage 2), uses the actual
    mask area and perimeter for more accurate geometry. Falls back to
    bbox-based estimates otherwise.
    """
    x, y, w, h = bbox

    # Default: bbox-based estimates
    area_px = w * h
    length = max(w, h)
    width = min(w, h)
    perimeter = 2 * (w + h)

    # If we have a mask, compute more accurate geometry
    if mask_rle is not None:
        try:
            import json as _json
            rle_dict = _json.loads(mask_rle) if isinstance(mask_rle, str) else mask_rle
            # Compute mask area from RLE counts (odd-indexed runs are foreground)
            counts = rle_dict.get("counts", [])
            mask_area = sum(counts[i] for i in range(1, len(counts), 2))
            if mask_area > 0:
                area_px = float(mask_area)
                # Estimate perimeter from mask (approximate using 4*sqrt(area))
                import math
                perimeter = 4.0 * math.sqrt(area_px)
        except Exception:
            pass  # Fallback to bbox-based area

    area_pct = (area_px / (img_w * img_h)) * 100 if img_w * img_h > 0 else 0
    aspect = length / max(width, 1)

    return GeometryMetrics(
        area_px=round(area_px, 1),
        area_pct=round(area_pct, 4),
        length_px=round(length, 1),
        width_px=round(width, 1),
        aspect_ratio=round(aspect, 2),
        perimeter_px=round(perimeter, 1),
    )


def classify_severity(
    defect_type: str,
    geometry: GeometryMetrics,
    color_break: bool = False,
) -> SeverityLevel:
    """Heuristic severity classification based on defect size and type."""
    area_pct = geometry.area_pct

    # Color breaks automatically bump severity
    if color_break:
        if area_pct > 1.0:
            return SeverityLevel.SEVERE
        if area_pct > 0.3:
            return SeverityLevel.MAJOR
        return SeverityLevel.MODERATE

    # HIGH-IMPACT structural defects: smaller areas still very severe
    if defect_type in ("spine_issue", "detached_cover", "missing_piece"):
        if area_pct > 1.0:
            return SeverityLevel.SEVERE
        if area_pct > 0.3:
            return SeverityLevel.MAJOR
        if area_pct > 0.05:
            return SeverityLevel.MODERATE
        return SeverityLevel.MINOR

    # TAPE: always at least moderate (CGC considers tape a restoration marker)
    if defect_type == "tape":
        if area_pct > 2.0:
            return SeverityLevel.SEVERE
        if area_pct > 0.5:
            return SeverityLevel.MAJOR
        return SeverityLevel.MODERATE

    # STAPLE defects: significant even when small
    if defect_type in ("staple_detached", "staple_issue"):
        if area_pct > 1.0:
            return SeverityLevel.SEVERE
        if area_pct > 0.3:
            return SeverityLevel.MAJOR
        if area_pct > 0.05:
            return SeverityLevel.MODERATE
        return SeverityLevel.MINOR

    # tear_chip and stain: tighter bands (more impactful per unit area)
    if defect_type in ("tear_chip", "stain"):
        if area_pct > 2.0:
            return SeverityLevel.SEVERE
        if area_pct > 0.5:
            return SeverityLevel.MAJOR
        if area_pct > 0.1:
            return SeverityLevel.MODERATE
        return SeverityLevel.MINOR

    # WATER_DAMAGE: significant even at moderate sizes
    if defect_type == "water_damage":
        if area_pct > 3.0:
            return SeverityLevel.SEVERE
        if area_pct > 1.0:
            return SeverityLevel.MAJOR
        if area_pct > 0.2:
            return SeverityLevel.MODERATE
        return SeverityLevel.MINOR

    # CREASE_BEND: linear deformation — area alone is unreliable because a
    # narrow crease crossing the full cover has a tiny area_pct but is visually
    # prominent.  Use aspect_ratio to distinguish linear creases from compact folds.
    #
    # Rubric anchor (color_break already handled above):
    #   trace    = surface impression only; no ridge under normal light
    #   minor    = visible ridge, NO paper deformation (fibers still flat)
    #   moderate = paper deformation present, NO color break
    #   major    = paper deformation WITH color break (ink compressed/lifted)
    #   severe   = multiple color-breaking creases / structural compromise
    #
    # Linear crease (aspect_ratio > 3): cross-cover lines are more visible per
    # unit area → tighter severity bands.  Compact fold (aspect_ratio ≤ 3):
    # more generous bands since folded area is spatially contained.
    if defect_type == "crease_bend":
        linear = geometry.aspect_ratio > 3.0
        if linear:
            if area_pct > 2.0:
                return SeverityLevel.SEVERE
            if area_pct > 0.4:
                return SeverityLevel.MAJOR
            if area_pct > 0.08:     # visible ridge across cover → at least moderate
                return SeverityLevel.MODERATE
            if area_pct > 0.015:
                return SeverityLevel.MINOR
            return SeverityLevel.NEGLIGIBLE
        else:
            if area_pct > 3.0:
                return SeverityLevel.SEVERE
            if area_pct > 0.8:
                return SeverityLevel.MAJOR
            if area_pct > 0.2:
                return SeverityLevel.MODERATE
            if area_pct > 0.04:
                return SeverityLevel.MINOR
            return SeverityLevel.NEGLIGIBLE

    # Generic fallback (spine_stress, corner_wear,
    # foxing, surface_wear, writing_marking, color_fading)
    if area_pct > 5.0:
        return SeverityLevel.SEVERE
    if area_pct > 1.5:
        return SeverityLevel.MAJOR
    if area_pct > 0.3:
        return SeverityLevel.MODERATE
    if area_pct > 0.05:
        return SeverityLevel.MINOR
    return SeverityLevel.NEGLIGIBLE


def _stable_defect_id_from_detection(detection: Dict[str, Any]) -> str:
    for key in ("defect_id", "id"):
        value = str(detection.get(key) or "").strip()
        if value.startswith("def_"):
            return value

    raw = str(
        detection.get("detection_id")
        or detection.get("candidate_id")
        or detection.get("proposal_id")
        or ""
    ).strip()
    safe = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in raw).strip("_")
    if safe:
        return f"def_{safe[:48]}"
    return f"def_{uuid.uuid4().hex[:8]}"


def build_defect_evidence(
    detection: Dict[str, Any],
    view: ViewSlot,
    img_w: int,
    img_h: int,
) -> DefectEvidence:
    """Convert a raw detection dict into a rich DefectEvidence object."""
    def first_present(*keys: str) -> Any:
        for key in keys:
            value = detection.get(key)
            if value is not None:
                return value
        return None

    def string_list(value: Any) -> List[str]:
        if value is None:
            return []
        if isinstance(value, str):
            value = [value]
        try:
            return [str(item) for item in value if str(item or "").strip()]
        except TypeError:
            text = str(value).strip()
            return [text] if text else []

    def optional_float(value: Any) -> Optional[float]:
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def severity_score_for(level: SeverityLevel) -> float:
        return {
            SeverityLevel.NEGLIGIBLE: 1.0,
            SeverityLevel.MINOR: 3.0,
            SeverityLevel.MODERATE: 5.5,
            SeverityLevel.MAJOR: 8.0,
            SeverityLevel.SEVERE: 10.0,
        }.get(level, 3.0)

    def normalize_severity_level(value: Any) -> Optional[SeverityLevel]:
        if value is None:
            return None
        label = str(value).strip().lower()
        if label == "trace":
            return SeverityLevel.NEGLIGIBLE
        try:
            return SeverityLevel(label)
        except ValueError:
            return None

    bbox = detection["bbox"]  # [x, y, w, h] COCO absolute
    class_id = detection.get("class_id", 0)
    defect_type = detection.get("class_name")
    if defect_type is None:
        if 0 <= class_id < len(YOLO_CLASS_NAMES):
            defect_type = YOLO_CLASS_NAMES[class_id]
        else:
            defect_type = f"class_{class_id}"
    confidence = detection.get("confidence", 0.0)
    mask_rle = detection.get("mask_rle")
    color_break = detection.get("color_break", False)

    geometry = compute_geometry(bbox, img_w, img_h, mask_rle)
    severity = classify_severity(defect_type, geometry, color_break)
    zones = classify_proximity_zones(bbox, img_w, img_h, view)

    cx = (bbox[0] + bbox[2] / 2) / max(img_w, 1)
    cy = (bbox[1] + bbox[3] / 2) / max(img_h, 1)

    # VLM fields (populated by Stage 2 VLM verification)
    vlm_severity = detection.get("vlm_severity")
    vlm_severity_label = first_present("vlm_severity_label", "severity_label")
    vlm_severity_score = optional_float(
        first_present(
            "vlm_severity_score_1_to_10",
            "severity_score_1_to_10",
            "vlm_severity_score",
            "severity_score",
        )
    )
    vlm_severity_rationale = first_present(
        "vlm_severity_rationale",
        "severity_rationale",
        "vlm_visual_evidence",
        "vlm_description",
    )
    vlm_deduction_points_suggested = optional_float(
        first_present("vlm_deduction_points_suggested", "deduction_points_suggested")
    )
    vlm_description = detection.get("vlm_description")
    vlm_conf_adj = detection.get("vlm_confidence_adjustment")
    vlm_corrected_from = detection.get("vlm_corrected_from")
    vlm_corrected_class = detection.get("vlm_corrected_class")
    vlm_class_correction_reason = detection.get("vlm_class_correction_reason")
    vlm_class_correction_ignored = bool(detection.get("vlm_class_correction_ignored"))
    vlm_ignored_corrected_from = detection.get("vlm_ignored_corrected_from")
    vlm_ignored_corrected_class = detection.get("vlm_ignored_corrected_class")
    vlm_ignored_class_correction_reason = detection.get(
        "vlm_ignored_class_correction_reason"
    )
    vlm_rejected_model_claim = detection.get("vlm_rejected_model_claim")
    vlm_reclass_protection_reason = detection.get("vlm_reclass_protection_reason")
    vlm_alternative_classification = detection.get("vlm_alternative_classification")
    vlm_box_fit = detection.get("vlm_box_fit")
    vlm_box_edit_hint = detection.get("vlm_box_edit_hint")
    vlm_box_edit_recommended = detection.get("vlm_box_edit_recommended")
    vlm_box_edit_reason = detection.get("vlm_box_edit_reason")
    vlm_corrected_bbox_xywh = detection.get("vlm_corrected_bbox_xywh")
    vlm_original_bbox = detection.get("vlm_original_bbox")
    vlm_corrected_bbox = detection.get("vlm_corrected_bbox")

    # If VLM provided severity, prefer it over heuristic
    normalized_vlm_severity = normalize_severity_level(vlm_severity)
    normalized_vlm_label = normalize_severity_level(vlm_severity_label)
    if normalized_vlm_severity is not None:
        severity = normalized_vlm_severity
    elif normalized_vlm_label is not None:
        severity = normalized_vlm_label

    # Bouncer fields (populated by M2F quality gate)
    mask_quality_score = detection.get("mask_quality_score")
    evidence_images = detection.get("evidence_images")

    # Gemma describe fields (populated by class-selective Gemma service)
    gemma_description = detection.get("gemma_description")
    gemma_suggested_class = detection.get("gemma_suggested_class")
    gemma_severity = detection.get("gemma_severity")
    gemma_likely_defect = detection.get("gemma_likely_defect")
    gemma_location = detection.get("gemma_location")

    clean_reference_vlm = detection.get("clean_reference_vlm")
    if isinstance(clean_reference_vlm, dict):
        clean_reference_vlm = CleanReferenceVLMSignal(**clean_reference_vlm)
    elif clean_reference_vlm is None and (
        detection.get("clean_reference_available")
        or detection.get("clean_reference_decision")
        or detection.get("clean_reference_match_quality")
    ):
        clean_reference_suggested_bbox = detection.get("clean_reference_suggested_bbox")
        if isinstance(clean_reference_suggested_bbox, str):
            try:
                clean_reference_suggested_bbox = [
                    float(part.strip())
                    for part in clean_reference_suggested_bbox.split(",")
                    if part.strip()
                ]
            except ValueError:
                clean_reference_suggested_bbox = None
            if len(clean_reference_suggested_bbox or []) != 4:
                clean_reference_suggested_bbox = None
        clean_reference_vlm = CleanReferenceVLMSignal(
            reference_available=bool(detection.get("clean_reference_available")),
            reference_source=detection.get("clean_reference_source"),
            reference_path=detection.get("clean_reference_path"),
            reference_url=detection.get("clean_reference_url"),
            reference_id=detection.get("clean_reference_id"),
            view_side=detection.get("clean_reference_view_side"),
            gcd_issue_id=detection.get("clean_reference_gcd_issue_id"),
            gcd_series_id=detection.get("clean_reference_gcd_series_id"),
            match_quality=detection.get("clean_reference_match_quality"),
            decision=detection.get("clean_reference_decision"),
            confidence=detection.get("clean_reference_confidence"),
            suggested_bbox=clean_reference_suggested_bbox,
            reason=detection.get("clean_reference_reason"),
            alignment_status=detection.get("clean_reference_alignment_status")
            or detection.get("alignment_status"),
            alignment_quality=detection.get("clean_reference_alignment_quality")
            or detection.get("alignment_quality"),
            homography_clean_to_scan=detection.get("homography_clean_to_scan"),
            bbox_space=detection.get("bbox_space"),
            provenance=detection.get("clean_reference_provenance")
            or detection.get("provenance"),
        )

    dino_tile_indices = detection.get("dino_tile_indices")
    if dino_tile_indices is not None:
        try:
            dino_tile_indices = [int(value) for value in dino_tile_indices]
        except (TypeError, ValueError):
            dino_tile_indices = None

    severity_evidence_sources = ["geometry"]
    if color_break:
        severity_evidence_sources.append("color_break")
    if (
        vlm_severity
        or vlm_severity_label
        or vlm_severity_score is not None
        or vlm_severity_rationale
        or detection.get("vlm_severity_confidence") is not None
        or detection.get("severity_confidence") is not None
    ):
        severity_evidence_sources.append("vlm")
    if (
        detection.get("clean_diff_evidence")
        or detection.get("matched_diff_iou") is not None
    ):
        severity_evidence_sources.append("clean_diff")
    if (
        detection.get("dino_reference_evidence")
        or detection.get("dino_anomaly_score") is not None
    ):
        severity_evidence_sources.append("dino_reference")
    geometry_snap_source = str(detection.get("geometry_snap_source") or "")
    if geometry_snap_source:
        if "sam" in geometry_snap_source.lower():
            severity_evidence_sources.append("sam3_geometry")
        else:
            severity_evidence_sources.append("geometry_snap")
    severity_evidence_sources = list(dict.fromkeys(severity_evidence_sources))
    severity_has_vlm = "vlm" in severity_evidence_sources
    severity_has_cv = bool(
        {"clean_diff", "dino_reference", "sam3_geometry", "geometry_snap"}
        & set(severity_evidence_sources)
    )
    severity_source = (
        "vlm" if severity_has_vlm else ("hybrid_cv" if severity_has_cv else "heuristic")
    )
    severity_method = (
        "visual_judge"
        if severity_has_vlm
        else (
            "cv_geometry_heuristic"
            if severity_has_cv
            else "geometry_heuristic"
        )
    )
    severity_confidence = optional_float(
        first_present(
            "vlm_severity_confidence",
            "severity_confidence",
            "vlm_adjusted_confidence",
            "confidence",
        )
    )
    if severity_confidence is not None:
        severity_confidence = max(0.0, min(1.0, severity_confidence))
    severity_model = first_present(
        "vlm_model_used",
        "vlm_judge_model",
        "judge_model",
        "model_used",
        "vlm_qwen_codex_cloud_critic_model",
        "vlm_qwen_codex_second_pass_model",
        "qwen_codex_second_pass_model",
    )
    severity_assessment = DefectSeverityAssessment(
        level=severity,
        score_1_to_10=vlm_severity_score
        if vlm_severity_score is not None
        else severity_score_for(severity),
        source=severity_source,
        method=severity_method,
        confidence=severity_confidence,
        model=str(severity_model) if severity_model else None,
        rationale=str(vlm_severity_rationale)[:600] if vlm_severity_rationale else None,
        evidence_sources=severity_evidence_sources,
        color_break=bool(color_break),
        deduction_points_suggested=vlm_deduction_points_suggested,
    )

    human_review_reason_codes = string_list(
        first_present("human_review_reason_codes", "review_reason_codes")
    )
    for flag_name, reason_code in (
        ("vlm_required_missing", "vlm_required_missing"),
        ("vlm_box_edit_recommended", "vlm_box_edit_recommended"),
        (
            "vlm_color_fading_human_audit_required",
            "color_fading_unconditional_human_review",
        ),
        ("human_qa_required", "human_qa_required"),
        ("zero_confirm_review_required", "zero_confirm_review_required"),
    ):
        if detection.get(flag_name) and reason_code not in human_review_reason_codes:
            human_review_reason_codes.append(reason_code)
    needs_human_review = bool(
        first_present("needs_human_review", "human_review_required")
        or human_review_reason_codes
    )
    gemini_review_recommended = bool(
        first_present(
            "gemini_review_recommended",
            "vlm_gemini_review_recommended",
            "zero_confirm_gemini_review_recommended",
        )
    )

    return DefectEvidence(
        id=_stable_defect_id_from_detection(detection),
        defect_type=defect_type,
        class_id=class_id,
        view=view,
        bbox=bbox,
        confidence=confidence,
        origin_detection_id=(
            str(detection.get("detection_id"))
            if detection.get("detection_id") is not None
            else None
        ),
        origin_candidate_id=(
            str(detection.get("candidate_id"))
            if detection.get("candidate_id") is not None
            else None
        ),
        family_packet_id=detection.get("family_packet_id"),
        family_packet_schema_version=detection.get("family_packet_schema_version"),
        family_packet_member_ids=string_list(
            detection.get("family_packet_member_ids")
        ),
        family_packet_relationship=detection.get("family_packet_relationship"),
        family_packet_canonical_candidate_id=detection.get(
            "family_packet_canonical_candidate_id"
        ),
        family_packet_continuous_group_id=detection.get(
            "family_packet_continuous_group_id"
        ),
        family_packet_consolidation_eligible=detection.get(
            "family_packet_consolidation_eligible"
        ),
        final_continuous_defect_id=detection.get("final_continuous_defect_id"),
        final_continuous_defect_member_ids=string_list(
            detection.get("final_continuous_defect_member_ids")
        ),
        mask_rle=mask_rle,
        mask_quality_score=mask_quality_score,
        severity=severity,
        severity_assessment=severity_assessment,
        color_break=color_break,
        geometry=geometry,
        proximity_zones=zones,
        normalized_center=[round(cx, 4), round(cy, 4)],
        evidence_images=evidence_images,
        detection_source=detection.get("source"),
        detector_confidence=first_present("detector_confidence", "yolo_confidence"),
        pre_fusion_confidence=first_present("pre_fusion_confidence"),
        post_fusion_confidence=first_present(
            "post_fusion_confidence",
            "fused_confidence",
        ),
        consensus_group_id=detection.get("consensus_group_id"),
        proposal_sources=list(detection.get("proposal_sources") or []),
        proposal_source_count=int(detection.get("proposal_source_count") or 0),
        fused_group_size=int(detection.get("fused_group_size") or 1),
        fused_member_sources=list(detection.get("fused_member_sources") or []),
        fused_member_confidences=list(
            detection.get("fused_member_confidences") or []
        ),
        fused_member_classes=list(detection.get("fused_member_classes") or []),
        fused_member_detection_ids=list(
            detection.get("fused_member_detection_ids") or []
        ),
        independent_corroboration=(
            detection.get("independent_corroboration") is True
        ),
        geometry_snap_attempted=bool(detection.get("geometry_snap_attempted")),
        geometry_snap_applied=bool(detection.get("geometry_snap_applied")),
        geometry_snap_source=detection.get("geometry_snap_source"),
        geometry_snap_original_bbox=detection.get("geometry_snap_original_bbox"),
        geometry_snap_reason=detection.get("geometry_snap_reason"),
        geometry_snap_reject_reason=detection.get("geometry_snap_reject_reason"),
        geometry_snap_iou=detection.get("geometry_snap_iou"),
        geometry_snap_area_ratio=detection.get("geometry_snap_area_ratio"),
        cover_footprint_relation=detection.get("cover_footprint_relation"),
        cover_footprint_source=detection.get("cover_footprint_source"),
        cover_footprint_gate_bypassed=bool(
            detection.get("cover_footprint_gate_bypassed")
        ),
        audit_auto_accept=bool(detection.get("audit_auto_accept")),
        auto_accept_policy_version=detection.get("auto_accept_policy_version"),
        auto_accept_reason=detection.get("auto_accept_reason"),
        auto_accept_accept_rate=detection.get("auto_accept_accept_rate"),
        auto_accept_labeled_samples=detection.get("auto_accept_labeled_samples"),
        auto_accept_min_confidence=detection.get("auto_accept_min_confidence"),
        auto_accept_training_export_eligible=bool(
            detection.get("auto_accept_training_export_eligible")
        ),
        auto_accept_training_min_confidence=detection.get(
            "auto_accept_training_min_confidence"
        ),
        auto_accept_severity_gate_passed=detection.get(
            "auto_accept_severity_gate_passed"
        ),
        vlm_severity=vlm_severity,
        vlm_description=vlm_description,
        vlm_confidence_adjustment=vlm_conf_adj,
        vlm_adjusted_confidence=(
            first_present("vlm_adjusted_confidence")
            if first_present("vlm_adjusted_confidence") is not None
            else (confidence if vlm_conf_adj is not None else None)
        ),
        vlm_judge_attempted=bool(detection.get("vlm_judge_attempted")),
        vlm_verdict=detection.get("vlm_verdict"),
        vlm_judge_call_count=int(detection.get("vlm_judge_call_count") or 0),
        vlm_judge_visual_pass=detection.get("vlm_judge_visual_pass"),
        vlm_qwen_codex_flow=detection.get("vlm_qwen_codex_flow"),
        vlm_final_judge_source=detection.get("vlm_final_judge_source"),
        vlm_arbitration_reason=detection.get("vlm_arbitration_reason"),
        vlm_edge_consensus_required=bool(detection.get("vlm_edge_consensus_required")),
        vlm_edge_consensus_met=bool(detection.get("vlm_edge_consensus_met")),
        vlm_context_verdict=detection.get("vlm_context_verdict"),
        vlm_context_visual_evidence=detection.get("vlm_context_visual_evidence"),
        vlm_context_reason=detection.get("vlm_context_reason"),
        vlm_zoom_verdict=detection.get("vlm_zoom_verdict"),
        vlm_zoom_visual_evidence=detection.get("vlm_zoom_visual_evidence"),
        vlm_zoom_reason=detection.get("vlm_zoom_reason"),
        vlm_critic_verdict=detection.get("vlm_critic_verdict"),
        vlm_critic_visual_evidence=detection.get("vlm_critic_visual_evidence"),
        vlm_critic_reason=detection.get("vlm_critic_reason"),
        vlm_visual_packet_ids=(
            {str(key): str(value) for key, value in detection.get("vlm_visual_packet_ids", {}).items()}
            if isinstance(detection.get("vlm_visual_packet_ids"), dict)
            else None
        ),
        vlm_visual_evidence=detection.get("vlm_visual_evidence"),
        vlm_review_reasons=string_list(detection.get("vlm_review_reasons")),
        vlm_color_fading_human_audit_required=bool(
            detection.get("vlm_color_fading_human_audit_required")
        ),
        vlm_color_fading_review_policy_version=detection.get(
            "vlm_color_fading_review_policy_version"
        ),
        vlm_color_fading_judge_verdict_audit_only=detection.get(
            "vlm_color_fading_judge_verdict_audit_only"
        ),
        vlm_color_fading_automated_grade_excluded=bool(
            detection.get("vlm_color_fading_automated_grade_excluded")
        ),
        vlm_corrected_from=vlm_corrected_from,
        vlm_corrected_class=vlm_corrected_class,
        vlm_class_correction_reason=vlm_class_correction_reason,
        vlm_class_correction_ignored=vlm_class_correction_ignored,
        vlm_ignored_corrected_from=vlm_ignored_corrected_from,
        vlm_ignored_corrected_class=vlm_ignored_corrected_class,
        vlm_ignored_class_correction_reason=vlm_ignored_class_correction_reason,
        vlm_rejected_model_claim=vlm_rejected_model_claim,
        vlm_reclass_protection_reason=vlm_reclass_protection_reason,
        vlm_alternative_classification=vlm_alternative_classification,
        vlm_box_fit=vlm_box_fit,
        vlm_box_edit_hint=vlm_box_edit_hint,
        vlm_box_edit_recommended=vlm_box_edit_recommended,
        vlm_box_edit_reason=vlm_box_edit_reason,
        vlm_corrected_bbox_xywh=vlm_corrected_bbox_xywh,
        vlm_original_bbox=vlm_original_bbox,
        vlm_corrected_bbox=vlm_corrected_bbox,
        vlm_bbox_edit_applied=bool(detection.get("vlm_bbox_edit_applied")),
        vlm_bbox_edit_source=detection.get("vlm_bbox_edit_source"),
        vlm_bbox_edit_verified=bool(detection.get("vlm_bbox_edit_verified")),
        vlm_bbox_edit_verification_required=bool(
            detection.get("vlm_bbox_edit_verification_required")
        ),
        vlm_bbox_edit_iou=detection.get("vlm_bbox_edit_iou"),
        vlm_bbox_edit_area_ratio=detection.get("vlm_bbox_edit_area_ratio"),
        vlm_bbox_edit_center_shift_px=detection.get("vlm_bbox_edit_center_shift_px"),
        vlm_bbox_edit_ignored_reason=detection.get("vlm_bbox_edit_ignored_reason"),
        vlm_bbox_edit_verification_reason=detection.get(
            "vlm_bbox_edit_verification_reason"
        ),
        vlm_required_missing=bool(detection.get("vlm_required_missing")),
        vlm_required_missing_overridden=bool(
            detection.get("vlm_required_missing_overridden")
        ),
        vlm_rejected=bool(detection.get("vlm_rejected")),
        heuristic_rejected=bool(detection.get("heuristic_rejected")),
        heuristic_active_rejected=bool(detection.get("heuristic_active_rejected")),
        gemma_description=gemma_description,
        gemma_suggested_class=gemma_suggested_class,
        gemma_severity=gemma_severity,
        gemma_likely_defect=gemma_likely_defect,
        gemma_location=gemma_location,
        depth_assessment=detection.get("depth_assessment"),
        pressing_difficulty=detection.get("pressing_difficulty"),
        depth_confidence=detection.get("depth_confidence"),
        diff_stats=detection.get("diff_stats"),
        clean_diff_evidence=bool(detection.get("clean_diff_evidence")),
        dino_reference_evidence=bool(detection.get("dino_reference_evidence")),
        matched_diff_iou=first_present("matched_diff_iou"),
        matched_dino_iou=first_present("matched_dino_iou"),
        matched_dino_overlap_min=first_present("matched_dino_overlap_min"),
        dino_anomaly_rank=first_present("dino_anomaly_rank", "dino_rank"),
        dino_anomaly_score=first_present("dino_anomaly_score", "dino_score"),
        dino_anomaly_percentile=first_present(
            "dino_anomaly_percentile",
            "dino_percentile",
        ),
        dino_component_pad=(
            first_present("dino_component_pad", "componentPad", "component_pad")
        ),
        dino_model_id=detection.get("dino_model_id"),
        dino_proposal_mode=first_present("dino_proposal_mode", "proposal_mode"),
        dino_tile_count=detection.get("dino_tile_count"),
        dino_tile_indices=dino_tile_indices,
        dino_heat_score=first_present("dino_heat_score"),
        dino_heat_percentile=first_present("dino_heat_percentile"),
        dino_heat_tile_index=detection.get("dino_heat_tile_index"),
        dino_heat_overlap_min=first_present("dino_heat_overlap_min"),
        dino_heat_iou=first_present("dino_heat_iou"),
        clean_reference_vlm=clean_reference_vlm,
        grade_eligible=detection.get("grade_eligible"),
        needs_human_review=needs_human_review,
        human_review_reason_codes=human_review_reason_codes,
        gemini_review_recommended=gemini_review_recommended,
    )


# ---------------------------------------------------------------------------
# Cross-View Deduplication
# ---------------------------------------------------------------------------

def iou(box1: List[float], box2: List[float]) -> float:
    """Compute IoU between two [x, y, w, h] bboxes."""
    x1, y1, w1, h1 = box1
    x2, y2, w2, h2 = box2

    xa = max(x1, x2)
    ya = max(y1, y2)
    xb = min(x1 + w1, x2 + w2)
    yb = min(y1 + h1, y2 + h2)

    inter = max(0, xb - xa) * max(0, yb - ya)
    union = w1 * h1 + w2 * h2 - inter
    return inter / max(union, 1e-6)


def _reference_side_for_slot(view_slot: ViewSlot | str) -> str:
    value = view_slot.value if isinstance(view_slot, ViewSlot) else str(view_slot)
    return "back" if value in {"back", "back_flat", "back_cover", "back_angled"} else "front"


_SEVERITY_RANK = {
    SeverityLevel.NEGLIGIBLE: 0,
    SeverityLevel.MINOR: 1,
    SeverityLevel.MODERATE: 2,
    SeverityLevel.MAJOR: 3,
    SeverityLevel.SEVERE: 4,
}


def _view_value(view: ViewSlot | str) -> str:
    return view.value if isinstance(view, ViewSlot) else str(view)


def _cross_view_family(defect_type: str) -> str:
    return family_key_for_class(defect_type)


def _cross_view_group(view: ViewSlot | str) -> Optional[str]:
    value = _view_value(view)
    if value in {"front_flat", "front_angled"}:
        return "front"
    if value in {"back_flat", "back_angled"}:
        return "back"
    if value == "centerfold":
        return "centerfold"
    return None


def _cross_view_groups(view: ViewSlot | str) -> set[str]:
    value = _view_value(view)
    if value in {"front_flat", "front_angled"}:
        return {"front"}
    if value in {"back_flat", "back_angled"}:
        return {"back"}
    if value == "centerfold":
        return {"front", "back"}
    return set()


_CENTERFOLD_DEDUP_CLASSES = {
    "spine_stress",
    "spine_issue",
    "staple_issue",
    "staple_detached",
    "detached_cover",
}


def _centerfold_cross_view_allowed(d1: DefectEvidence, d2: DefectEvidence) -> bool:
    views = {_view_value(d1.view), _view_value(d2.view)}
    if "centerfold" not in views:
        return True
    return (
        normalize_class_name(d1.defect_type) in _CENTERFOLD_DEDUP_CLASSES
        and normalize_class_name(d2.defect_type) in _CENTERFOLD_DEDUP_CLASSES
    )


def _is_flat_angled_pair(view1: ViewSlot | str, view2: ViewSlot | str) -> bool:
    values = {_view_value(view1), _view_value(view2)}
    return values in ({"front_flat", "front_angled"}, {"back_flat", "back_angled"})


def _relative_defect_area(defect: DefectEvidence) -> float:
    area_pct = float(getattr(defect.geometry, "area_pct", 0.0) or 0.0)
    if area_pct > 0:
        return area_pct
    if len(defect.bbox) >= 4:
        return max(0.0, float(defect.bbox[2]) * float(defect.bbox[3]))
    return 0.0


def _area_compatible(d1: DefectEvidence, d2: DefectEvidence) -> bool:
    a1 = _relative_defect_area(d1)
    a2 = _relative_defect_area(d2)
    if a1 <= 0 or a2 <= 0:
        return True
    return min(a1, a2) / max(a1, a2) >= (1.0 / 3.0)


def _normalized_xywh(defect: DefectEvidence) -> Optional[List[float]]:
    if len(defect.bbox) < 4 or len(defect.normalized_center) < 2:
        return None
    x, y, w, h = [float(value) for value in defect.bbox[:4]]
    cx_norm, cy_norm = [float(value) for value in defect.normalized_center[:2]]
    center_x = x + w / 2.0
    center_y = y + h / 2.0
    img_w = center_x / cx_norm if cx_norm > 0 else 0.0
    img_h = center_y / cy_norm if cy_norm > 0 else 0.0
    if img_w <= 0 or img_h <= 0:
        return None
    return [x / img_w, y / img_h, w / img_w, h / img_h]


def _worst_severity(*defects: DefectEvidence) -> SeverityLevel:
    return max(
        (defect.severity for defect in defects),
        key=lambda severity: _SEVERITY_RANK.get(severity, 0),
    )


def _cross_view_match(
    d1: DefectEvidence,
    d2: DefectEvidence,
    *,
    iou_threshold: float,
    position_threshold: float,
) -> bool:
    if _cross_view_family(d1.defect_type) != _cross_view_family(d2.defect_type):
        return False
    if d1.view == d2.view:
        return False
    groups1 = _cross_view_groups(d1.view)
    groups2 = _cross_view_groups(d2.view)
    if not groups1 or not groups2 or not (groups1 & groups2):
        return False
    if not _centerfold_cross_view_allowed(d1, d2):
        return False
    if not _area_compatible(d1, d2):
        return False

    norm1 = _normalized_xywh(d1)
    norm2 = _normalized_xywh(d2)
    if norm1 is not None and norm2 is not None and iou(norm1, norm2) >= iou_threshold:
        return True

    dx = abs(float(d1.normalized_center[0]) - float(d2.normalized_center[0]))
    dy = abs(float(d1.normalized_center[1]) - float(d2.normalized_center[1]))
    axis_threshold = position_threshold
    if _is_flat_angled_pair(d1.view, d2.view):
        axis_threshold = max(axis_threshold, 0.12)
    return dx <= axis_threshold and dy <= axis_threshold


def _dedupe_keep_score(defect: DefectEvidence) -> tuple[int, int, float]:
    consensus_count = int(getattr(defect, "consensus_count", 0) or 0)
    grade_eligible = 1 if consensus_count >= 2 else 0
    return grade_eligible, consensus_count, float(defect.confidence)


def _is_grade_eligible_defect(defect: DefectEvidence) -> bool:
    return int(getattr(defect, "consensus_count", 0) or 0) >= 2


def _cross_view_primary_severity(
    primary: DefectEvidence,
    duplicate: DefectEvidence,
) -> SeverityLevel:
    grade_eligible = [
        defect for defect in (primary, duplicate) if _is_grade_eligible_defect(defect)
    ]
    if not grade_eligible:
        return primary.severity
    return _worst_severity(*grade_eligible)


def _append_unique_note(existing: Optional[str], addition: Optional[str]) -> Optional[str]:
    addition_text = str(addition or "").strip()
    if not addition_text:
        return existing
    existing_text = str(existing or "").strip()
    if not existing_text:
        return addition_text
    if addition_text.lower() in existing_text.lower():
        return existing_text
    return f"{existing_text} {addition_text}"


def _merge_duplicate_metadata(primary: DefectEvidence, duplicate: DefectEvidence) -> None:
    sources = {
        str(source)
        for source in [
            *(primary.consensus_sources or []),
            *(duplicate.consensus_sources or []),
        ]
        if str(source or "").strip()
    }
    if sources:
        primary.consensus_sources = sorted(sources)
        primary.consensus_count = min(3, len(primary.consensus_sources))

    proposal_sources = {
        str(source)
        for source in [
            *(primary.proposal_sources or []),
            *(duplicate.proposal_sources or []),
        ]
        if str(source or "").strip()
    }
    if proposal_sources:
        primary.proposal_sources = sorted(proposal_sources)
        primary.proposal_source_count = len(primary.proposal_sources)
    primary.fused_group_size = max(
        int(primary.fused_group_size or 1),
        int(duplicate.fused_group_size or 1),
    )
    primary.confidence = max(float(primary.confidence or 0.0), float(duplicate.confidence or 0.0))

    primary.vlm_description = _append_unique_note(
        primary.vlm_description,
        duplicate.vlm_description,
    )
    primary.gemma_description = _append_unique_note(
        primary.gemma_description,
        duplicate.gemma_description,
    )
    primary.vlm_visual_evidence = _append_unique_note(
        primary.vlm_visual_evidence,
        duplicate.vlm_visual_evidence,
    )
    primary.vlm_review_reasons = sorted(
        {
            str(reason)
            for reason in [
                *(primary.vlm_review_reasons or []),
                *(duplicate.vlm_review_reasons or []),
            ]
            if str(reason or "").strip()
        }
    )

    for field_name in (
        "vlm_verdict",
        "vlm_severity",
        "vlm_adjusted_confidence",
        "vlm_box_fit",
        "vlm_box_edit_hint",
        "vlm_box_edit_recommended",
        "vlm_box_edit_reason",
        "vlm_corrected_bbox_xywh",
        "vlm_corrected_bbox",
        "vlm_bbox_edit_ignored_reason",
        "vlm_bbox_edit_verification_reason",
    ):
        if (
            getattr(primary, field_name, None) is None
            and getattr(duplicate, field_name, None) is not None
        ):
            setattr(primary, field_name, getattr(duplicate, field_name))
    primary.vlm_judge_attempted = bool(
        primary.vlm_judge_attempted or duplicate.vlm_judge_attempted
    )
    primary.vlm_rejected = bool(primary.vlm_rejected and duplicate.vlm_rejected)


def _mark_cross_view_duplicate(primary: DefectEvidence, duplicate: DefectEvidence) -> None:
    primary.severity = _cross_view_primary_severity(primary, duplicate)
    _merge_duplicate_metadata(primary, duplicate)
    duplicate.is_duplicate = True
    duplicate.primary_view = primary.view


_SAME_VIEW_DEDUPE_FAMILIES = {
    "spine_defects",
    "corner_edge_wear",
    "tear_chip_loss",
}


def _bbox_overlap_min_xywh(box1: List[float], box2: List[float]) -> float:
    x1, y1, w1, h1 = box1
    x2, y2, w2, h2 = box2
    xa = max(x1, x2)
    ya = max(y1, y2)
    xb = min(x1 + w1, x2 + w2)
    yb = min(y1 + h1, y2 + h2)
    inter = max(0.0, xb - xa) * max(0.0, yb - ya)
    if inter <= 0:
        return 0.0
    area1 = max(0.0, w1) * max(0.0, h1)
    area2 = max(0.0, w2) * max(0.0, h2)
    return inter / max(min(area1, area2), 1e-6)


def _bbox_center_distance_xywh(box1: List[float], box2: List[float]) -> float:
    x1, y1, w1, h1 = box1
    x2, y2, w2, h2 = box2
    dx = x1 + w1 / 2.0 - x2 - w2 / 2.0
    dy = y1 + h1 / 2.0 - y2 - h2 / 2.0
    return (dx**2 + dy**2) ** 0.5


def _same_view_duplicate_match(
    d1: DefectEvidence,
    d2: DefectEvidence,
    *,
    iou_threshold: float,
    overlap_min_threshold: float,
) -> bool:
    if d1.view != d2.view:
        return False
    family = _cross_view_family(d1.defect_type)
    if family != _cross_view_family(d2.defect_type):
        return False
    if family not in _SAME_VIEW_DEDUPE_FAMILIES:
        return False
    if not _area_compatible(d1, d2):
        return False
    if len(d1.bbox) < 4 or len(d2.bbox) < 4:
        return False

    bbox1 = [float(value) for value in d1.bbox[:4]]
    bbox2 = [float(value) for value in d2.bbox[:4]]
    if iou(bbox1, bbox2) >= iou_threshold:
        return True
    overlap_min = _bbox_overlap_min_xywh(bbox1, bbox2)
    if overlap_min < overlap_min_threshold:
        return False
    min_area = min(
        max(0.0, bbox1[2]) * max(0.0, bbox1[3]),
        max(0.0, bbox2[2]) * max(0.0, bbox2[3]),
    )
    if min_area <= 0:
        return False
    center_distance = _bbox_center_distance_xywh(bbox1, bbox2)
    return center_distance <= (min_area ** 0.5) * 0.45


def _mark_same_view_duplicate(primary: DefectEvidence, duplicate: DefectEvidence) -> None:
    primary.severity = _cross_view_primary_severity(primary, duplicate)
    _merge_duplicate_metadata(primary, duplicate)
    duplicate.is_duplicate = True
    duplicate.primary_view = primary.view


def deduplicate_same_view(
    all_defects: List[DefectEvidence],
    iou_threshold: float = 0.45,
    overlap_min_threshold: float = 0.70,
) -> List[DefectEvidence]:
    """Flag duplicate defects detected within the same image view."""
    for i, d1 in enumerate(all_defects):
        if d1.is_duplicate:
            continue
        for j, d2 in enumerate(all_defects):
            if j <= i or d2.is_duplicate:
                continue
            if not _same_view_duplicate_match(
                d1,
                d2,
                iou_threshold=iou_threshold,
                overlap_min_threshold=overlap_min_threshold,
            ):
                continue

            if _dedupe_keep_score(d1) >= _dedupe_keep_score(d2):
                _mark_same_view_duplicate(d1, d2)
            else:
                _mark_same_view_duplicate(d2, d1)
                break

    return all_defects


_LOCKED_MERGE_FAMILY_FOLD = {
    "spine_stress": "spine_issue",
    "spine_split": "spine_issue",
    "staple_detached": "staple_issue",
}

# v2 (Robert 2026-10-19): a member past the growth cap is released as its own box instead
# of folding into the combined one. v3 (issue #156, 2026-10-22): a released member that the
# final grown box covers wholly folds in after all, held back like a capped member, so it is
# not priced twice. v4 (Robert 2026-10-22): same boxes and prices; such a member is listed in
# merge_refolded_member_ids instead of merge_capped_member_ids. Earlier tags stay valid on
# stored results (LOCKED_COMBINE_POLICIES); a v3 record lists refolded members as capped.
LOCKED_COMBINE_POLICY = "locked_same_family_combine.v4"
LOCKED_COMBINE_POLICIES = (
    "locked_same_family_combine.v2",
    "locked_same_family_combine.v3",
    LOCKED_COMBINE_POLICY,
)
# A released member counts as inside the grown box within this float tolerance.
LOCKED_COMBINE_CONTAIN_TOLERANCE_PX = 1e-6
# A spine box is a "run" when it is at least this many times taller than wide ...
SPINE_RUN_MIN_ASPECT = 3.0
# ... and at least this fraction of the image height (a quarter of the spine).
SPINE_RUN_MIN_HEIGHT_FRACTION = 0.25
# Same-shape spine boxes that do not overlap still combine when they touch end to end
# along the spine (owner rule 2026-10-11: touch or overlap only), within this rounding ...
SPINE_TOUCH_TOLERANCE_PX = 1.0
# ... and share at least this fraction of the narrower box across the spine.
SPINE_ACROSS_OVERLAP_MIN = 0.5
# Most boxes one combined defect may hold, per family (owner rule 2026-10-11): diffuse
# surface_wear otherwise grows into cover-sized boxes. Other families are not limited.
LOCKED_COMBINE_MAX_MEMBERS = {"surface_wear": 2}
# A combined box may not grow past this many times its biggest covered member (owner rule
# 2026-10-11, after a crease_bend box grew 7x on job 01493ec6). Members beyond it are
# released as their own boxes (owner rule 2026-10-19, "own box").
LOCKED_COMBINE_MAX_GROWTH = 3.0
# A member covering more than this share of the view never widens a combined box (owner rule
# 2026-10-11): on 01493ec6 judged boxes covering 83-100% of a cover passed the growth cap,
# which is relative to the biggest member, and priced small defects as cover-sized.
LOCKED_COMBINE_MAX_MEMBER_VIEW_SHARE = 0.25


def _image_size_from_center(defect: DefectEvidence) -> Optional[Tuple[float, float]]:
    """Image (width, height) implied by the box and its normalized centre, when consistent."""
    if len(defect.bbox) < 4 or len(defect.normalized_center) < 2:
        return None
    x, y, w, h = [float(value) for value in defect.bbox[:4]]
    cx_norm, cy_norm = [float(value) for value in defect.normalized_center[:2]]
    if cx_norm <= 0 or cy_norm <= 0:
        return None
    img_w = (x + w / 2.0) / cx_norm
    img_h = (y + h / 2.0) / cy_norm
    if img_w < max(w, 1.0) or img_h < max(h, 1.0):
        return None
    return img_w, img_h


def _spine_shape(
    defect: DefectEvidence,
    size: Optional[Tuple[float, float]] = None,
) -> str:
    """``run`` for a box along the spine: vertical, at least 3x taller than wide and at
    least a quarter of the image height. ``tick`` for everything else, including short
    vertical slivers and stress lines across the spine. ``size`` is the view's
    (width, height); without it the size implied by the normalized centre is used."""
    if len(defect.bbox) < 4:
        return "tick"
    w = max(0.0, float(defect.bbox[2]))
    h = max(0.0, float(defect.bbox[3]))
    if w <= 0 or h < SPINE_RUN_MIN_ASPECT * w:
        return "tick"
    if size is None:
        size = _image_size_from_center(defect)
    if size is not None and h < SPINE_RUN_MIN_HEIGHT_FRACTION * size[1]:
        return "tick"
    return "run"


def _spine_pair_combines(
    primary_box: List[float],
    candidate_box: List[float],
    overlap_min_threshold: float,
) -> bool:
    """Same-shape spine boxes combine when they overlap like any family, or when they
    touch end to end along the spine, sharing at least half of the narrower box
    across it."""
    if _bbox_overlap_min_xywh(primary_box, candidate_box) >= overlap_min_threshold:
        return True
    ax, ay, aw, ah = primary_box
    bx, by, bw, bh = candidate_box
    narrower = min(aw, bw)
    if narrower <= 0:
        return False
    across = min(ax + aw, bx + bw) - max(ax, bx)
    if across < SPINE_ACROSS_OVERLAP_MIN * narrower:
        return False
    gap_along = max(ay, by) - min(ay + ah, by + bh)
    return gap_along <= SPINE_TOUCH_TOLERANCE_PX


def _plan_union(
    primary: DefectEvidence,
    members: List[DefectEvidence],
    size: Optional[Tuple[float, float]] = None,
) -> Tuple[List[List[float]], List[str], List[str], List[DefectEvidence]]:
    """Which members widen the primary's box. Members join smallest first. One that is not
    judge-confirmed while the kept box is, or that alone covers more than
    LOCKED_COMBINE_MAX_MEMBER_VIEW_SHARE of the view, stays absorbed without widening it
    (``capped``). One that would grow the box past LOCKED_COMBINE_MAX_GROWTH times its
    biggest covered box is ``released`` to stand as its own box. A later, bigger member can
    still widen the box over a member released earlier, so once the union is final a released
    member that lies wholly inside it folds in after all without widening the box
    (``refolded``, issue #156; v3 listed it as capped, v4 apart); a released member only partly
    inside stays released. Returns the covered boxes (the primary's own first), the capped ids,
    the refolded ids and the released members."""
    boxes = [[float(value) for value in defect.bbox[:4]] for defect in (primary, *members)]
    if size is None:
        size = _image_size_from_center(primary)
    max_member_area = LOCKED_COMBINE_MAX_MEMBER_VIEW_SHARE * size[0] * size[1] if size else None
    primary_confirmed = _is_grade_eligible_defect(primary)
    covered, capped, refolded, released = [boxes[0]], [], [], []
    for member, box in sorted(zip(members, boxes[1:]), key=lambda pair: pair[1][2] * pair[1][3]):
        if primary_confirmed and not _is_grade_eligible_defect(member):
            # A judge-confirmed box never grows over a member the judge rejected or sent
            # back (owner rule 2026-10-11, Spider-Man #144).
            capped.append(member.id)
            continue
        if max_member_area is not None and box[2] * box[3] > max_member_area:
            capped.append(member.id)
            continue
        left, top, right, bottom = _box_bounds([*covered, box])
        biggest = max(b[2] * b[3] for b in (*covered, box))
        if biggest > 0 and (right - left) * (bottom - top) > LOCKED_COMBINE_MAX_GROWTH * biggest:
            released.append(member)
            continue
        covered.append(box)
    if released:
        grown = _clamped_bounds(covered, size)
        refolded = [member.id for member in released if _bounds_contain(grown, member.bbox)]
        released = [member for member in released if member.id not in refolded]
    return covered, capped, refolded, released


def _clamped_bounds(
    covered: List[List[float]],
    size: Optional[Tuple[float, float]] = None,
) -> Tuple[float, float, float, float]:
    """The union of ``covered`` as (x1, y1, x2, y2), clamped to the view when its size is
    known: the box ``_grow_to_union`` gives the primary."""
    x1, y1, x2, y2 = _box_bounds(covered)
    if size is not None:
        x1, y1 = max(0.0, x1), max(0.0, y1)
        x2, y2 = min(size[0], x2), min(size[1], y2)
    return x1, y1, x2, y2


def _bounds_contain(bounds: Tuple[float, float, float, float], box: List[float]) -> bool:
    """Whether the [x, y, w, h] ``box`` lies wholly inside ``bounds`` (x1, y1, x2, y2)."""
    x, y, w, h = [float(value) for value in box[:4]]
    eps = LOCKED_COMBINE_CONTAIN_TOLERANCE_PX
    return (
        bounds[0] <= x + eps and bounds[1] <= y + eps
        and x + w <= bounds[2] + eps and y + h <= bounds[3] + eps
    )


def _box_bounds(covered: List[List[float]]) -> Tuple[float, float, float, float]:
    return (
        min(box[0] for box in covered), min(box[1] for box in covered),
        max(box[0] + box[2] for box in covered), max(box[1] + box[3] for box in covered),
    )


def _grow_to_union(
    primary: DefectEvidence,
    members: List[DefectEvidence],
    covered: List[List[float]],
    capped: List[str],
    refolded: List[str],
    size: Optional[Tuple[float, float]] = None,
) -> None:
    """Grow the primary's box over the ``covered`` boxes and record what it absorbed. With
    the view's (width, height) the geometry, zones and centre are recomputed for the new box."""
    boxes = [[float(value) for value in defect.bbox[:4]] for defect in (primary, *members)]
    if size is None:
        size = _image_size_from_center(primary)
    x1, y1, x2, y2 = _clamped_bounds(covered, size)
    union = [x1, y1, x2 - x1, y2 - y1]
    primary.merged_member_boxes = boxes
    primary.merged_member_ids = [defect.id for defect in members]
    primary.merge_capped_member_ids = capped
    primary.merge_refolded_member_ids = refolded
    primary.merge_policy = LOCKED_COMBINE_POLICY
    primary.bbox = union
    if size is not None:
        primary.normalized_center = [
            (x1 + union[2] / 2.0) / size[0],
            (y1 + union[3] / 2.0) / size[1],
        ]
        img_w, img_h = int(round(size[0])), int(round(size[1]))
        # Member masks no longer describe the widened box: geometry is bbox-based.
        primary.geometry = compute_geometry(union, img_w, img_h)
        primary.proximity_zones = classify_proximity_zones(union, img_w, img_h, primary.view)
        return
    old_area = boxes[0][2] * boxes[0][3]
    geometry = compute_geometry(union, 1, 1)
    geometry.area_pct = (
        float(primary.geometry.area_pct) * geometry.area_px / old_area if old_area > 0 else 0.0
    )
    primary.geometry = geometry


def merge_locked_same_view(
    all_defects: List[DefectEvidence],
    overlap_min_threshold: float = 0.3,
    combine: bool = False,
    view_sizes: Optional[Dict[ViewSlot, Tuple[int, int]]] = None,
) -> List[DefectEvidence]:
    """One defect per (view, family, place), locked on owner labels 2026-09-24.

    Same-family defects on one view whose boxes overlap (intersection at least 30%
    of the smaller box) are one physical defect. The primary is a grade-eligible
    defect when there is one, then the tightest box; the rest are marked
    duplicates of it. Families never merge.

    ``combine`` (``locked_same_family_combine.v1``, Robert 2026-10-11) keeps that
    membership, decided against the primary's original box so unions never chain,
    and then grows the primary's box to the union of its members. Severity stays
    the worst of the grade-eligible members and is not re-derived from the larger
    box. spine_issue follows a shape rule instead of the plain overlap: ticks
    combine with ticks and runs with runs, when they overlap or touch end to end,
    and a tick never joins a run, so tick detail inside a long spine box survives.
    A combined surface_wear box holds at most two members. A member that would grow the
    box past the growth cap is released before anything is merged: it keeps its own box,
    severity and metadata, records ``merge_released_from``, and the released members of a
    view are grouped again among themselves. A released member the final grown box covers
    wholly folds in instead, listed in ``merge_refolded_member_ids`` (issue #156; v4).
    ``view_sizes`` gives each view's (width, height) so the grown box's geometry, zones and
    centre are recomputed; without it the size implied by the normalized centre is used.
    """
    def family(defect: DefectEvidence) -> str:
        name = str(getattr(defect.defect_type, "value", defect.defect_type) or "")
        return _LOCKED_MERGE_FAMILY_FOLD.get(name, name)

    def area(defect: DefectEvidence) -> float:
        return max(0.0, float(defect.bbox[2])) * max(0.0, float(defect.bbox[3]))

    def size_of(defect: DefectEvidence) -> Optional[Tuple[float, float]]:
        size = (view_sizes or {}).get(defect.view)
        if size and size[0] > 0 and size[1] > 0:
            return float(size[0]), float(size[1])
        return None

    active = [d for d in all_defects if not d.is_duplicate and len(d.bbox) >= 4]
    primaries: List[Dict[str, Any]] = []
    for defect in sorted(active, key=lambda d: (-_dedupe_keep_score(d)[0], area(d))):
        box = [float(value) for value in defect.bbox[:4]]
        defect_family = family(defect)
        shape = (
            _spine_shape(defect, size_of(defect))
            if combine and defect_family == "spine_issue" else None
        )
        for entry in primaries:
            primary = entry["primary"]
            if primary.view != defect.view or family(primary) != defect_family:
                continue
            limit = LOCKED_COMBINE_MAX_MEMBERS.get(defect_family) if combine else None
            if limit is not None and 1 + len(entry["members"]) >= limit:
                continue
            if shape is not None:
                if entry["shape"] != shape or not _spine_pair_combines(
                    entry["box"], box, overlap_min_threshold
                ):
                    continue
            elif _bbox_overlap_min_xywh(entry["box"], box) < overlap_min_threshold:
                continue
            if not combine:
                _mark_same_view_duplicate(primary, defect)
            entry["members"].append(defect)
            break
        else:
            primaries.append({"primary": defect, "box": box, "shape": shape, "members": []})
    if not combine:
        return all_defects
    released_pool: List[DefectEvidence] = []
    for entry in primaries:
        primary, members = entry["primary"], entry["members"]
        if not members:
            continue
        size = size_of(primary)
        # Plan against the primary as it would be with every member merged in, so the
        # judge-confirmed check sees the same consensus it did before the release rule.
        probe = primary.model_copy(deep=True)
        for member in members:
            _merge_duplicate_metadata(probe, member)
        covered, capped, refolded, released = _plan_union(probe, members, size)
        released_ids = {member.id for member in released}
        folded = [member for member in members if member.id not in released_ids]
        for member in folded:
            _mark_same_view_duplicate(primary, member)
        if folded:
            _grow_to_union(primary, folded, covered, capped, refolded, size)
        primary.merge_released_member_ids = [member.id for member in released]
        for member in released:
            if member.merge_released_from is None:
                member.merge_released_from = primary.id
        released_pool.extend(released)
    if released_pool:
        # Every round releases only members, never a primary, so the pool shrinks.
        merge_locked_same_view(
            released_pool, overlap_min_threshold, combine=True, view_sizes=view_sizes,
        )
    return all_defects


def deduplicate_grading_views(
    all_defects: List[DefectEvidence],
    mode: str,
    view_sizes: Dict[ViewSlot, Tuple[int, int]],
) -> List[DefectEvidence]:
    """Match views using the detected geometry, then grade each surviving primary at its merged extent."""
    all_defects = deduplicate_same_view(all_defects)
    # Union growth replaces bbox, geometry and normalized_center. A shallow copy keeps
    # the original values, including mask-derived area, for the cross-view comparison.
    match_inputs = (
        {d.id: d.model_copy() for d in all_defects if not d.is_duplicate}
        if mode == "combine" else {}
    )
    if mode != "off":
        all_defects = merge_locked_same_view(all_defects, combine=mode == "combine", view_sizes=view_sizes)
    return deduplicate_cross_view(all_defects, match_inputs=match_inputs)


def deduplicate_cross_view(
    all_defects: List[DefectEvidence],
    iou_threshold: float = 0.3,
    position_threshold: float = 0.08,
    *,
    match_inputs: Optional[Dict[str, DefectEvidence]] = None,
) -> List[DefectEvidence]:
    """Flag duplicate defects detected across different views.

    A non-grade-eligible review candidate can never suppress a grade-eligible
    twin or raise its severity. If multiple grade-eligible twins match, the
    kept item carries the worse confirmed severity so the defect is not
    double-counted.
    """
    match_inputs = match_inputs or {}
    for i, d1 in enumerate(all_defects):
        if d1.is_duplicate:
            continue
        for j, d2 in enumerate(all_defects):
            if j <= i or d2.is_duplicate:
                continue
            if not _cross_view_match(
                match_inputs.get(d1.id, d1),
                match_inputs.get(d2.id, d2),
                iou_threshold=iou_threshold,
                position_threshold=position_threshold,
            ):
                continue

            if _dedupe_keep_score(d1) >= _dedupe_keep_score(d2):
                _mark_cross_view_duplicate(d1, d2)
            else:
                _mark_cross_view_duplicate(d2, d1)
                break

    return all_defects


# ---------------------------------------------------------------------------
# Pressing Likelihood Scoring
# ---------------------------------------------------------------------------

def score_pressing_likelihood(
    defects: List[DefectEvidence],
) -> PressingAnalysis:
    """Heuristic v1 pressing feasibility scoring.

    Pressable defects: spine_stress, crease_bend, corner_wear (without color break)
    Non-pressable:     tear_chip, stain, foxing, writing_marking, surface_wear
    """
    pressable_ids: List[str] = []
    non_pressable_ids: List[str] = []
    notes: List[str] = []

    # Only consider non-duplicate defects
    active_defects = [d for d in defects if not d.is_duplicate]

    for d in active_defects:
        # Use depth-based pressing difficulty when available from VLM
        pressing_diff = getattr(d, "pressing_difficulty", None)
        if pressing_diff == "impossible":
            non_pressable_ids.append(d.id)
            notes.append(f"{d.defect_type}: depth assessment indicates structural damage (not pressable)")
        elif pressing_diff == "difficult":
            non_pressable_ids.append(d.id)
            notes.append(f"{d.defect_type}: deep deformation — minimal pressing improvement expected")
        elif pressing_diff in ("easy", "moderate"):
            pressable_ids.append(d.id)
        elif (
            merged_family_grading_type(d.defect_type, d.severity)
            in PRESSABLE_DEFECT_TYPES
            and not d.color_break
        ):
            pressable_ids.append(d.id)
        elif (
            merged_family_grading_type(d.defect_type, d.severity)
            in NON_PRESSABLE_DEFECT_TYPES
            or d.color_break
        ):
            non_pressable_ids.append(d.id)
        else:
            # surface_wear: depends on severity
            if d.severity in (SeverityLevel.NEGLIGIBLE, SeverityLevel.MINOR):
                pressable_ids.append(d.id)
            else:
                non_pressable_ids.append(d.id)

    total = len(pressable_ids) + len(non_pressable_ids)
    if total == 0:
        return PressingAnalysis(
            recommendation=PressingRecommendation.NOT_RECOMMENDED,
            overall_score=0.0,
            notes=["No defects detected — pressing not needed."],
        )

    pressable_ratio = len(pressable_ids) / total

    # Check for deal-breakers
    severe_non_pressable = [
        d for d in active_defects
        if d.id in non_pressable_ids
        and d.severity in (SeverityLevel.MAJOR, SeverityLevel.SEVERE)
    ]
    if severe_non_pressable:
        notes.append(
            f"{len(severe_non_pressable)} severe non-pressable defect(s) "
            "will limit grade improvement."
        )

    # Check for color breaks on pressable defects
    color_break_pressable = [
        d for d in active_defects
        if merged_family_grading_type(d.defect_type, d.severity)
        in PRESSABLE_DEFECT_TYPES
        and d.color_break
    ]
    if color_break_pressable:
        notes.append(
            f"{len(color_break_pressable)} pressable defect(s) have color breaks — "
            "pressing may improve appearance but grade impact is limited."
        )

    # Score
    score = pressable_ratio
    if severe_non_pressable:
        score *= 0.5  # Penalty for deal-breakers

    # Estimate grade improvement (rough heuristic)
    est_improvement = 0.0
    for d in active_defects:
        if d.id in pressable_ids:
            if d.severity == SeverityLevel.MAJOR:
                est_improvement += 0.5
            elif d.severity == SeverityLevel.MODERATE:
                est_improvement += 0.3
            elif d.severity == SeverityLevel.MINOR:
                est_improvement += 0.1

    est_improvement = min(est_improvement, 2.0)  # Cap at 2 grade points

    # Recommendation
    if score >= 0.6 and est_improvement >= 0.5:
        rec = PressingRecommendation.RECOMMENDED
    elif score >= 0.3 or est_improvement >= 0.3:
        rec = PressingRecommendation.POSSIBLE
    else:
        rec = PressingRecommendation.NOT_RECOMMENDED

    return PressingAnalysis(
        recommendation=rec,
        overall_score=round(score, 3),
        pressable_defects=pressable_ids,
        non_pressable_defects=non_pressable_ids,
        notes=notes,
        estimated_grade_improvement=round(est_improvement, 1),
    )


# ---------------------------------------------------------------------------
# DefectEvidence -> Defect adapter for grading_logic.py
# ---------------------------------------------------------------------------

# Severity mapping: DefectEvidence.SeverityLevel -> Defect.severity string
# grading_logic.py uses: "minor"|"light"|"moderate"|"major"|"severe"|"critical"
# SeverityLevel enum uses: "negligible"|"minor"|"moderate"|"major"|"severe"
_SEVERITY_ENUM_TO_STR: Dict[SeverityLevel, str] = {
    SeverityLevel.NEGLIGIBLE: "minor",
    SeverityLevel.MINOR: "minor",
    SeverityLevel.MODERATE: "moderate",
    SeverityLevel.MAJOR: "major",
    SeverityLevel.SEVERE: "severe",
}


def _defect_evidence_to_sahi(ev: DefectEvidence) -> "SAHIDetection":
    """Convert premium DefectEvidence to SAHIDetection for CIL pipeline."""
    from app.core.defect_mapper import SAHIDetection

    severity_float = {
        SeverityLevel.NEGLIGIBLE: 2.0,
        SeverityLevel.MINOR: 3.0,
        SeverityLevel.MODERATE: 5.0,
        SeverityLevel.MAJOR: 8.0,
        SeverityLevel.SEVERE: 10.0,
    }.get(ev.severity, 5.0)

    return SAHIDetection(
        id=ev.id,
        defect_type=merged_family_grading_type(ev.defect_type, ev.severity),
        bbox=ev.bbox,
        severity=severity_float,
        confidence=ev.confidence,
        description=ev.vlm_description if hasattr(ev, "vlm_description") else None,
    )


def _defect_evidence_to_defect(ev: DefectEvidence) -> Defect:
    """DEPRECATED: Use _defect_evidence_to_sahi() + CIL pipeline instead.

    Kept temporarily for backward compatibility.
    """
    import warnings
    warnings.warn(
        "_defect_evidence_to_defect() is deprecated. "
        "Use _defect_evidence_to_sahi() + CIL pipeline instead.",
        DeprecationWarning,
        stacklevel=2,
    )
    grading_type = merged_family_grading_type(ev.defect_type, ev.severity)
    if (
        grading_type in PRESSABLE_DEFECT_TYPES
        and not ev.color_break
    ):
        pressability = "high"
        fix_method = "standard_dry_press"
    else:
        pressability = "none"
        fix_method = "none"

    return Defect(
        id=ev.id,
        type=grading_type,
        bbox=ev.bbox,
        confidence=ev.confidence,
        severity=_SEVERITY_ENUM_TO_STR.get(ev.severity, "moderate"),
        color_break=ev.color_break,
        pressability=pressability,
        fix_method_category=fix_method,
    )


# ---------------------------------------------------------------------------
# Page Quality Heuristic (centerfold fallback)
# ---------------------------------------------------------------------------

def heuristic_page_quality(image: Image.Image) -> str:
    """Heuristic page quality classification from centerfold image.

    Uses median color analysis of the central region (avoiding
    staples/edges) to classify paper whiteness on the CGC scale.

    Approach:
      1. Crop central 60% of image (skip edges where staples/binding live)
      2. Compute median RGB values
      3. Derive luminance and yellowing index
      4. Classify against CGC thresholds

    Returns one of: white, off-white, cream, tan, brown.
    """
    import numpy as np

    # Sample center region (avoid staples at edges, binding at spine)
    w, h = image.size
    margin_x = int(w * 0.20)
    margin_y = int(h * 0.15)
    center = image.crop((margin_x, margin_y, w - margin_x, h - margin_y))

    arr = np.array(center.convert("RGB"), dtype=np.float32)
    med_r = float(np.median(arr[:, :, 0]))
    med_g = float(np.median(arr[:, :, 1]))
    med_b = float(np.median(arr[:, :, 2]))

    # Perceived luminance (ITU-R BT.601)
    luminance = 0.299 * med_r + 0.587 * med_g + 0.114 * med_b

    # Yellowing index: how much warmer (R+G) vs blue channel
    yellowing = ((med_r + med_g) / 2.0) - med_b

    if luminance > 220 and yellowing < 12:
        return "white"
    elif luminance > 200 and yellowing < 25:
        return "off-white"
    elif luminance > 170 and yellowing < 45:
        return "cream"
    elif luminance > 130:
        return "tan"
    else:
        return "brown"


# ---------------------------------------------------------------------------
# Session Management
# ---------------------------------------------------------------------------

class PremiumPipelineService:
    """Manages premium grading sessions and orchestrates the pipeline."""

    def __init__(
        self,
        artifact_store: Optional[ArtifactStore] = None,
        *,
        reference_catalog: Optional[Any] = None,
    ):
        self.photo_validator = PhotoValidator()
        self.roi_extractor = ROIExtractor()
        self.slab_intake = SlabIntakeService()
        self.intake_vision = IntakeVisionService()
        # Optional artifact store — when set, every stage output is persisted
        # immediately so the run is fully replayable from stored records.
        # Leave None to disable persistence (default for lightweight deploys).
        self._artifact_store = artifact_store
        # Optional GCD reference catalog for cover-OCR identity confirmation
        # (WO-2026-07-09-D2). Injected in tests as a mock; lazily constructed
        # from app.services.reference_catalog.ReferenceCatalogService at
        # runtime, which guards cleanly when the GCD DB is not configured.
        self.reference_catalog = reference_catalog

    # ------------------------------------------------------------------
    # Persistence helpers
    # ------------------------------------------------------------------

    def _persist(self, record: StageRecord) -> None:
        """Persist a stage record if an artifact store is configured."""
        if self._artifact_store is None:
            return
        try:
            self._artifact_store.put_record(record)
        except Exception as exc:
            logger.warning(
                "Failed to persist %s record %s: %s",
                record.record_type, record.id, exc,
            )

    def _persist_scout(
        self,
        job_id: str,
        view: str,
        proposals: "List[Dict[str, Any]]",
        img_w: int,
        img_h: int,
        inference_ms: float = 0.0,
    ) -> str:
        """Persist a ScoutRecord and return its ID."""
        record = ScoutRecord(
            job_id=job_id,
            view=view,
            proposals=proposals,
            proposal_count=len(proposals),
            img_width=img_w,
            img_height=img_h,
            inference_ms=round(inference_ms, 1),
        )
        self._persist(record)
        return record.id

    def _persist_detector(
        self,
        job_id: str,
        scout_record_id: str,
        proposal_index: int,
        detection: "Dict[str, Any]",
        crop_artifact_id: str = "",
        inference_ms: float = 0.0,
    ) -> str:
        """Persist a DetectorRecord for one M2F-processed proposal.

        Reads bouncer metadata from the detection dict's fields.
        """
        # Determine if this detection was M2F-processed or passthrough
        quality_score = detection.get("mask_quality_score", 0.0) or 0.0
        passed_gate = bool(detection.get("_m2f_passed_gate", quality_score >= M2F_QUALITY_THRESHOLD))
        priority = detection.get("priority", "low")
        # Lane = defect class (determines VLM prompt + challenger routing)
        lane = detection.get("class_name", "default")

        record = DetectorRecord(
            job_id=job_id,
            scout_record_id=scout_record_id,
            proposal_index=proposal_index,
            crop_artifact_id=crop_artifact_id,
            detected=True,
            refined_bbox=detection.get("bbox"),
            defect_class=detection.get("class_name", ""),
            confidence=detection.get("confidence", 0.0),
            mask_rle=detection.get("mask_rle"),
            quality_score=quality_score,
            passed_gate=passed_gate,
            priority=priority,
            lane=lane,
            inference_ms=round(inference_ms, 1),
        )
        self._persist(record)
        # Stash the record ID in the detection dict so challenger/family can ref it
        detection["_detector_record_id"] = record.id
        return record.id

    def _persist_challenger_from_detection(
        self,
        job_id: str,
        detection: "Dict[str, Any]",
        challenger_type: str,
    ) -> str:
        """Persist a ChallengerRecord synthesised from a VLM-enriched detection."""
        detector_record_id = detection.get("_detector_record_id", "")

        # Synthesise verdict from vlm fields
        vlm_conf_adj = detection.get("vlm_confidence_adjustment", 0.0) or 0.0
        vlm_severity = detection.get("vlm_severity") or detection.get("gemma_severity_str")
        vlm_desc = detection.get("vlm_description") or detection.get("gemma_description")

        # Determine verdict: if VLM rejected (large negative adj) → reject
        if vlm_conf_adj <= -0.15:
            verdict = "reject"
        elif vlm_conf_adj >= 0.10:
            verdict = "confirm"
        else:
            verdict = "uncertain"

        likely = None
        if challenger_type == "gemma_describe":
            likely = detection.get("gemma_likely_defect")

        record = ChallengerRecord(
            job_id=job_id,
            detector_record_id=detector_record_id,
            challenger_type=challenger_type,
            verdict=verdict,
            confidence_delta=vlm_conf_adj,
            severity_vote=str(vlm_severity) if vlm_severity else None,
            description=vlm_desc,
            likely_defect=likely,
        )
        self._persist(record)
        # Accumulate challenger IDs on the detection dict
        ids = detection.setdefault("_challenger_record_ids", [])
        ids.append(record.id)
        return record.id

    def _persist_family_result(
        self,
        job_id: str,
        detection: "Dict[str, Any]",
        evidence: "DefectEvidence",
    ) -> str:
        """Persist a FamilyResult linking all stage records for one defect."""
        # Determine severity method
        vlm_severity = detection.get("vlm_severity")
        method = "combined" if vlm_severity else "heuristic"

        # Persist the SeverityRecord first
        sev_record = SeverityRecord(
            job_id=job_id,
            detector_record_id=detection.get("_detector_record_id", ""),
            severity=evidence.severity.value,
            method=method,
            area_pct=evidence.geometry.area_pct,
            color_break=evidence.color_break,
            proximity_zones=[z.value for z in evidence.proximity_zones],
            vlm_severity_input=vlm_severity,
        )
        self._persist(sev_record)

        record = FamilyResult(
            job_id=job_id,
            scout_record_id=detection.get("_scout_record_id", ""),
            proposal_index=detection.get("_proposal_index", 0),
            detector_record_id=detection.get("_detector_record_id", ""),
            challenger_record_ids=detection.get("_challenger_record_ids", []),
            severity_record_id=sev_record.id,
            crop_artifact_id=detection.get("_crop_artifact_id", ""),
            defect_id=evidence.id,
            defect_type=evidence.defect_type,
            view=evidence.view.value,
            final_severity=evidence.severity.value,
            final_confidence=evidence.confidence,
            consensus_count=evidence.consensus_count,
            consensus_sources=list(evidence.consensus_sources),
            consensus_group_id=evidence.consensus_group_id,
            proposal_sources=list(evidence.proposal_sources),
            proposal_source_count=evidence.proposal_source_count,
            fused_group_size=evidence.fused_group_size,
            # NOTE: `accepted` here records whether this detection survived
            # cross-view deduplication — NOT the trust-tier acceptance decision.
            # Trust-tier acceptance (HIGH/CONFIRMED/MARGINAL) is assigned by
            # TrustEngine and projected by WorkspaceReadModel from consensus_count.
            accepted=not evidence.is_duplicate,
            bbox=list(evidence.bbox),
            mask_rle=evidence.mask_rle,
            proximity_zones=[z.value for z in evidence.proximity_zones],
            is_duplicate=evidence.is_duplicate,
            primary_family_id=None,  # filled in during dedup pass if needed
        )
        self._persist(record)
        detection["_family_result_id"] = record.id
        return record.id

    def _persist_decision(
        self,
        job_id: str,
        family_result_ids: "List[str]",
        result: "PremiumGradeResult",
    ) -> str:
        """Persist the final DecisionRecord for a job."""
        pressing_rec = "uncertain"
        est_improvement = None
        if result.pressing:
            pressing_rec = result.pressing.recommendation.value
            est_improvement = result.pressing.estimated_grade_improvement

        record = DecisionRecord(
            job_id=job_id,
            family_result_ids=family_result_ids,
            current_grade=result.current_grade,
            potential_grade=result.potential_grade,
            grade_confidence=result.grade_confidence,
            pressing_recommendation=pressing_rec,
            estimated_grade_improvement=est_improvement,
            policy_version=result.policy_version or CURRENT_POLICY_VERSION,
            model_versions=dict(result.model_versions or {}),
            pipeline_ms=result.pipeline_ms,
            views_processed=result.views_processed,
        )
        self._persist(record)
        return record.id
    # -- Session management --

    def get_or_create_session(
        self, comic_id: str, user_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Get or create a premium grading session.

        user_id records ownership for plan-switch authorization
        (wo20260822A external-audit fix). First creator wins; later callers
        with a different id get the existing session back but the switch-plan
        route will reject their mutations.
        """
        if comic_id not in _sessions:
            _sessions[comic_id] = {
                "comic_id": comic_id,
                "views": {},
                "created_at": time.time(),
                # wo20260822A: named slot plan declared by the client. None =
                # legacy behavior (no plan validation) until first declaration.
                "slot_plan": None,
                "user_id": user_id,
            }
        return _sessions[comic_id]

    def get_session_if_exists(self, comic_id: str) -> Optional[Dict[str, Any]]:
        """Return an existing session, or None — never creates one.

        Lookup-only counterpart to get_or_create_session for routes that
        must operate on existing sessions only (e.g. switch-plan): no side
        effects, so probing unknown comic_ids cannot squat empty ownerless
        sessions into the store.
        """
        return _sessions.get(comic_id)

    def clone_existing_session_for_evaluation(
        self,
        source_comic_id: str,
        *,
        target_comic_id: str,
        allowed_views: Tuple[str, ...],
        owner_token: str,
    ) -> Dict[str, Any]:
        """Create an owned, in-memory view subset for an opt-in evaluation.

        The clone references the source session's already-stored view files;
        it never calls ``upload_view``, intake vision, cleanup, or filesystem
        mutation.  The strict target prefix lets the paired-run coordinator
        later remove only its own clone in a ``finally`` block.
        """

        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", owner_token):
            raise ValueError("evaluation owner_token must be a safe non-empty id")
        target_prefix = f"paired_eval_{owner_token}_"
        if not target_comic_id.startswith(target_prefix):
            raise ValueError("evaluation target_comic_id is outside its owned prefix")
        if target_comic_id in _sessions:
            raise ValueError("evaluation target_comic_id already exists")
        if not allowed_views or len(allowed_views) != len(set(allowed_views)):
            raise ValueError("evaluation allowed_views must be non-empty and unique")

        source = self.get_session_if_exists(source_comic_id)
        if source is None:
            raise ValueError("source session does not exist")
        source_views = source.get("views")
        if not isinstance(source_views, Mapping):
            raise ValueError("source session has invalid views")
        selected_views: Dict[str, Any] = {}
        for view_name in allowed_views:
            try:
                ViewSlot(view_name)
            except ValueError as exc:
                raise ValueError(f"evaluation view is not a legal slot: {view_name}") from exc
            source_view = source_views.get(view_name)
            if not isinstance(source_view, Mapping) or not source_view.get("uploaded"):
                raise ValueError(f"source session has no uploaded {view_name} view")
            selected_views[view_name] = copy.deepcopy(dict(source_view))

        clone = copy.deepcopy(source)
        clone["comic_id"] = target_comic_id
        clone["views"] = selected_views
        clone["created_at"] = time.time()
        clone["paired_evaluation_owner_token"] = owner_token
        clone["paired_evaluation_source_session"] = source_comic_id
        _sessions[target_comic_id] = clone
        return clone

    def cleanup_evaluation_session(
        self,
        target_comic_id: str,
        *,
        owner_token: str,
    ) -> bool:
        """Remove only a clone created by ``clone_existing_session_for_evaluation``.

        No file paths are inspected or deleted: the clone intentionally shares
        read-only input references with its source session.
        """

        session = _sessions.get(target_comic_id)
        if session is None:
            return False
        if session.get("paired_evaluation_owner_token") != owner_token:
            raise ValueError("refusing to remove a session not owned by this evaluation")
        _sessions.pop(target_comic_id)
        return True

    def declare_slot_plan(
        self, session: Dict[str, Any], plan_name: str
    ) -> Dict[str, Any]:
        """Declare (or confirm) the session's slot plan.

        Plan-locking rules (wo20260822A):
        - unset session: declaration sets it
        - same plan re-declared: idempotent success
        - different plan: SlotPlanConflict (409 at the route layer)
        """
        from app.core.slot_plans import get_slot_plan

        current = session.get("slot_plan")
        get_slot_plan(plan_name)  # raises SlotPlanNotFound for unknown names
        if current is not None and current != plan_name:
            raise SlotPlanConflict(
                f"Session already declared slot plan '{current}'; "
                f"cannot re-declare as '{plan_name}'",
                declared=plan_name,
                session=current,
            )
        session["slot_plan"] = plan_name
        return {"slot_plan": plan_name, "changed": current != plan_name}

    def validate_upload_against_plan(
        self, session: Dict[str, Any], view_value: str
    ) -> Optional[Dict[str, Any]]:
        """Validate an upload's view against the session's declared plan.

        Returns an error payload dict when the upload violates the plan,
        None when allowed (including when no plan is declared).
        """
        plan_name = session.get("slot_plan")
        if not plan_name:
            return None
        from app.core.slot_plans import get_slot_plan

        plan = get_slot_plan(plan_name)
        allowed = {s["id"] for s in plan["slots"]}
        if view_value not in allowed:
            return {
                "code": "view_not_in_slot_plan",
                "message": (
                    f"View '{view_value}' is not part of slot plan "
                    f"'{plan_name}'."
                ),
                "slot_plan": plan_name,
                "allowed_slots": sorted(allowed),
            }
        return None

    def switch_session_plan(
        self, session: Dict[str, Any], to_plan: str
    ) -> Dict[str, Any]:
        """Controlled slab-plan switch: raw -> its slab_switches_to only."""
        from app.core.slot_plans import get_slot_plan

        current = session.get("slot_plan")
        if not current:
            raise SlotPlanConflict(
                "Session has no declared plan; switch-plan requires one.",
                declared=to_plan,
                session=current,
            )
        target = get_slot_plan(to_plan)  # raises SlotPlanNotFound
        current_plan = get_slot_plan(current)
        if current_plan.get("slab_switches_to") != to_plan:
            raise SlotPlanConflict(
                f"Plan '{current}' does not switch to '{to_plan}'",
                declared=to_plan,
                session=current,
            )
        session["slot_plan"] = to_plan
        return {"slot_plan": to_plan, "switched_from": current}

    def _maybe_auto_switch_plan_for_slab(
        self, session: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """wo20260822H: server-side slab auto plan-switch.

        Fires when slab detection CONFIRMS a slab for a session declared on a
        plan whose ``slab_switches_to`` is set — either because slab intake
        recorded non-null ``slab_metadata`` with ``is_slabbed=True`` or the
        unified VLM intake route classified ``book_format=slab``. Internally
        invokes the SAME one-way ``switch_session_plan`` validation as the
        HTTP endpoint; never a different mechanism.

        - Idempotent: an already-switched session (plan_switch_reason sentinel,
          or a current plan with no remaining slab target) skips silently.
        - Null target: log and leave the plan unchanged (web_import_v1 and
          slab_v1 have no slab target by design).
        - Mutates ONLY the passed session dict — never get_or_create_session
          here (wo20260822F ownership contract).
        - Audit stamps: session["plan_switched_at"] (ISO-8601 UTC) and
          session["plan_switch_reason"]="slab_detected".
        """

        from app.core.slot_plans import SlotPlanNotFound, get_slot_plan

        if not slab_auto_switch_enabled():
            return None
        if session.get("plan_switch_reason") == "slab_detected":
            # Already re-planned by detection: idempotent no-op.
            return None

        unified_slab_route = (
            session.get("intake_route_source") == "unified_vlm"
            and session.get("intake_book_format") == IntakeBookFormat.SLAB.value
        )
        if not (_session_is_slab_detected(session) or unified_slab_route):
            return None

        current = session.get("slot_plan")
        if not current:
            return None  # undeclared/legacy session: nothing to re-plan
        try:
            target = get_slot_plan(current).get("slab_switches_to")
        except SlotPlanNotFound:
            logger.warning(
                "Slab auto-switch skipped: session plan '%s' is unknown", current
            )
            return None
        if not target:
            logger.info(
                "wo20260822H: slab detected under plan '%s' which has no "
                "slab_switches_to; plan left unchanged",
                current,
            )
            return None

        try:
            result = self.switch_session_plan(session, str(target))
        except SlotPlanConflict as exc:
            logger.warning(
                "Slab auto-switch rejected by one-way plan validation: %s", exc
            )
            return None
        except SlotPlanNotFound:
            logger.warning(
                "Slab auto-switch target '%s' missing from slot plans", target
            )
            return None

        session["plan_switched_at"] = datetime.now(timezone.utc).isoformat()
        session["plan_switch_reason"] = "slab_detected"
        logger.info(
            "wo20260822H: slab detected; auto-switched session %s plan "
            "'%s' -> '%s'",
            session.get("comic_id"),
            result.get("switched_from"),
            result.get("slot_plan"),
        )
        return result


    def record_metadata_edit(
        self,
        session: Dict[str, Any],
        field: str,
        new_value: Optional[str],
        *,
        edited_by: str = "user",
    ) -> Optional[MetadataFieldEdit]:
        """Track a user edit to a session identity/slab_metadata field.

        Reads the field's current value and source out of session state,
        appends a MetadataFieldEdit to session["metadata_edits"] preserving
        the pre-edit value when the edit actually changes it, then applies
        `new_value` in place. No-op (returns None) when the value is
        unchanged. The ledger is append-only: editing an already-edited field
        keeps prior entries rather than overwriting them.
        """
        top, _, sub = field.partition(".")
        if top not in ("identity", "slab_metadata") or not sub:
            raise ValueError(f"Unsupported metadata_edits field: {field!r}")

        container = dict(session.get(top) or {})
        original_value = container.get(sub)
        if new_value == original_value:
            return None

        original_source = (
            container.get("source") if top == "identity" else container.get("metadata_source")
        )
        edit = MetadataFieldEdit(
            field=field,
            original_value=_plain_str(original_value),
            original_source=_plain_str(original_source),
            new_value=_plain_str(new_value),
            edited_by=edited_by,
            edited_at=datetime.now(timezone.utc),
        )
        session.setdefault("metadata_edits", []).append(edit.model_dump(mode="json"))

        container[sub] = new_value
        session[top] = container
        return edit

    def _session_metadata_edits(self, session: Dict[str, Any]) -> List[MetadataFieldEdit]:
        edits = session.get("metadata_edits") or []
        result: List[MetadataFieldEdit] = []
        for entry in edits:
            try:
                result.append(MetadataFieldEdit(**entry))
            except Exception:
                logger.warning("Invalid metadata edit entry in session", exc_info=True)
        return result

    def set_submission_identity(
        self,
        comic_id: str,
        *,
        series_name: Optional[str] = None,
        issue_number: Optional[str] = None,
        publisher: Optional[str] = None,
        year: Optional[int] = None,
        source: str = "user_submitted",
        notes: Optional[str] = None,
        edited_by: str = "user",
    ) -> ComicIssueIdentity:
        """Persist issue identity for all views in a grading session.

        Filenames may carry metadata in dev/test fixtures, but production
        intake treats explicit submission metadata as the identity source of
        truth. GCD and visual checks confirm or challenge that identity without
        rewriting it silently.

        Every field the caller supplies goes through record_metadata_edit
        first, so an OCR/lookup-sourced value already in the session is
        preserved in the metadata_edits ledger before it is overwritten.

        wo20260822F: this helper is mutate-only. It looks up an EXISTING
        session; it no longer materializes one. Write-path callers must
        create the session first (upload route creates it owner-aware
        before calling here). A caller on a missing session gets a clear
        error instead of silently squatting an ownerless record.
        """
        session = self.get_session_if_exists(comic_id)
        if session is None:
            raise ValueError(
                "set_submission_identity requires an existing session for "
                f"comic_id={comic_id!r}; create it first (upload path) before "
                "writing identity metadata."
            )
        for field_name, value in (
            ("series_name", series_name),
            ("issue_number", issue_number),
            ("publisher", publisher),
            ("year", year),
            ("notes", notes),
        ):
            if value is None:
                continue
            self.record_metadata_edit(
                session, f"identity.{field_name}", value, edited_by=edited_by,
            )

        existing = session.get("identity") or {}
        identity = ComicIssueIdentity(
            series_name=series_name or existing.get("series_name"),
            issue_number=issue_number or existing.get("issue_number"),
            publisher=publisher or existing.get("publisher"),
            year=year or existing.get("year"),
            source=source or existing.get("source", "user_submitted"),
            verification_state=existing.get("verification_state", "unverified"),
            gcd_issue_id=existing.get("gcd_issue_id"),
            gcd_series_id=existing.get("gcd_series_id"),
            notes=notes or existing.get("notes"),
        )
        session["identity"] = identity.model_dump()
        # Legacy flat keys are retained until all pipeline consumers read
        # session["identity"] directly.
        if identity.series_name:
            session["series_name"] = identity.series_name
        if identity.issue_number:
            session["issue_number"] = identity.issue_number
        if identity.publisher:
            session["publisher"] = identity.publisher
        if identity.year:
            session["year"] = identity.year
        return identity

    def _session_slab_metadata(self, session: Dict[str, Any]) -> Optional[SlabMetadata]:
        metadata = session.get("slab_metadata")
        if not metadata:
            return None
        try:
            return SlabMetadata(**metadata)
        except Exception:
            logger.warning("Invalid slab metadata in session", exc_info=True)
            return None

    @staticmethod
    def _session_intake_evidence_by_view(
        session: Mapping[str, Any],
    ) -> Dict[str, IntakeVisionEvidence]:
        evidence_by_view: Dict[str, IntakeVisionEvidence] = {}
        for view_name, value in dict(session.get("intake_evidence_by_view") or {}).items():
            try:
                evidence_by_view[str(view_name)] = IntakeVisionEvidence(**dict(value))
            except Exception:
                logger.warning("Invalid intake evidence for %s", view_name, exc_info=True)
        return evidence_by_view

    @staticmethod
    def _view_slab_book_window(
        view_data: Mapping[str, Any],
    ) -> Optional[SlabBookWindowEvidence]:
        value = view_data.get("slab_book_window")
        if not value:
            return None
        try:
            return SlabBookWindowEvidence(**value)
        except Exception:
            logger.warning("Invalid slab book-window evidence in session", exc_info=True)
            return None

    def _session_cover_identity_evidence(
        self, session: Dict[str, Any]
    ) -> Optional[CoverIdentityEvidence]:
        evidence = session.get("cover_identity_evidence")
        if not evidence:
            return None
        try:
            return CoverIdentityEvidence(**evidence)
        except Exception:
            logger.warning("Invalid cover identity evidence in session", exc_info=True)
            return None

    def _session_identity_match_verdict(
        self, session: Dict[str, Any]
    ) -> Optional[IdentityMatchVerdict]:
        verdict = session.get("identity_match_verdict")
        if not verdict:
            return None
        try:
            return IdentityMatchVerdict(**verdict)
        except Exception:
            logger.warning("Invalid identity match verdict in session", exc_info=True)
            return None

    @staticmethod
    def _view_upload_quality(
        view_data: Mapping[str, Any],
    ) -> Optional["UploadQualityGateEvidence"]:
        from app.models.upload_quality import UploadQualityGateEvidence

        evidence = view_data.get("quality_gate")
        if not evidence:
            return None
        if isinstance(evidence, UploadQualityGateEvidence):
            return evidence
        try:
            return UploadQualityGateEvidence.model_validate(evidence)
        except Exception:
            logger.warning("Invalid upload quality evidence in session", exc_info=True)
            return None

    def get_session_status(self, comic_id: str) -> PremiumSessionStatus:
        """Get the status of all view uploads for a comic.

        wo20260822F: lookup-only. Uses get_session_if_exists so a status
        probe on an unseen comic returns the default empty status WITHOUT
        materializing an ownerless session into the store (session-squatting
        fix). Session creation happens only on the upload write path.
        """
        session = self.get_session_if_exists(comic_id)
        if session is None:
            # Default-empty session dict: no views, undeclared plan. The
            # declared-plan requiredness logic below then falls back to the
            # legacy default (front_flat + back_flat required) and
            # ready_to_grade computes False, exactly as before — we simply
            # never store it.
            session = {"comic_id": comic_id, "views": {}, "slot_plan": None}
        view_statuses = []
        slab_metadata = self._session_slab_metadata(session)
        intake_evidence_by_view = self._session_intake_evidence_by_view(session)

        for slot in ViewSlot:
            if slot.value in session["views"]:
                vdata = session["views"][slot.value]
                quality_gate = self._view_upload_quality(vdata)
                quality_rejected = bool(
                    quality_gate is not None and not quality_gate.allowed
                )
                uploaded = not quality_rejected
                view_statuses.append(ViewUploadStatus(
                    view=slot,
                    uploaded=uploaded,
                    filename=vdata.get("filename"),
                    width=vdata.get("width"),
                    height=vdata.get("height"),
                    native_width=vdata.get("native_width"),
                    native_height=vdata.get("native_height"),
                    resized_from_native=bool(vdata.get("resized_from_native", False)),
                    validation_errors=vdata.get("errors", []),
                    original_filename=vdata.get("original_filename") or vdata.get("filename"),
                    canonical_filename=vdata.get("canonical_filename"),
                    intake_evidence=intake_evidence_by_view.get(slot.value),
                    slab_metadata=slab_metadata,
                    slab_book_window=self._view_slab_book_window(vdata),
                    quality_gate=quality_gate,
                    grading_ready=bool(vdata.get("grading_ready", True))
                    and uploaded
                    and not bool(vdata.get("book_window_grading_blocked"))
                    and not bool(vdata.get("intake_classification_blocked")),
                    effective_plan=session.get("slot_plan"),
                    intake_classification_blocked=bool(
                        vdata.get("intake_classification_blocked")
                    ),
                ))
            else:
                view_statuses.append(ViewUploadStatus(view=slot))

        plan_name = session.get("slot_plan")
        required_views: List[ViewSlot] = []
        optional_views: List[ViewSlot] = []
        if plan_name:
            # wo20260822A: declared session - requiredness from the plan.
            from app.core.slot_plans import get_slot_plan

            plan_slots = get_slot_plan(plan_name)["slots"]
            known = {v.value for v in ViewSlot}
            for slot in plan_slots:
                if slot["id"] not in known:
                    continue  # e.g. spine: not representable in ViewSlot yet
                if slot.get("required_for_finalization"):
                    required_views.append(ViewSlot(slot["id"]))
                else:
                    optional_views.append(ViewSlot(slot["id"]))
        else:
            # Undeclared session: legacy default (front/back required).
            required_views = [ViewSlot.FRONT_FLAT, ViewSlot.BACK_FLAT]
            optional_views = [
                ViewSlot.FRONT_ANGLED,
                ViewSlot.BACK_ANGLED,
                ViewSlot.CENTERFOLD,
            ]

        uploaded_values = {
            v.view.value for v in view_statuses if v.uploaded
        }
        ready_to_grade = all(
            rv.value in uploaded_values for rv in required_views
        )

        return PremiumSessionStatus(
            comic_id=comic_id,
            identity=ComicIssueIdentity(**session["identity"]) if session.get("identity") else None,
            slab_metadata=slab_metadata,
            slot_plan=session.get("slot_plan"),
            plan_switched_at=session.get("plan_switched_at"),
            plan_switch_reason=session.get("plan_switch_reason"),
            intake_evidence_by_view=intake_evidence_by_view,
            metadata_edits=self._session_metadata_edits(session),
            cover_identity_evidence=self._session_cover_identity_evidence(session),
            identity_match_verdict=self._session_identity_match_verdict(session),
            views=view_statuses,
            ready_to_grade=ready_to_grade,
            required_views=required_views,
            optional_views=optional_views,
        )

    async def _maybe_process_intake_vision(
        self,
        *,
        session: Dict[str, Any],
        view: ViewSlot,
        image_path: Path,
        filename: str | None = None,
    ) -> Optional[IntakeVisionEvidence]:
        """Run the format-neutral first VLM read and apply its front decision."""

        if not intake_vision_enabled():
            return None
        if view not in {ViewSlot.FRONT_FLAT, ViewSlot.BACK_FLAT}:
            return None

        try:
            evidence = await self.intake_vision.analyze(
                image_path=image_path,
                declared_view=view,
            )
        except Exception:
            logger.warning(
                "Unified intake vision failed for %s/%s",
                session.get("comic_id"),
                view.value,
                exc_info=True,
            )
            evidence = IntakeVisionEvidence(
                declared_view=view,
                error="intake_vision_unhandled_error",
            )

        dumped = evidence.model_dump()
        session.setdefault("intake_evidence_by_view", {})[view.value] = dumped
        view_data = session["views"][view.value]
        view_data["intake_evidence"] = dumped
        if evidence.view_mismatch:
            warnings = view_data.setdefault("intake_warnings", [])
            warning = (
                f"Declared {evidence.declared_side.value} view but intake VLM "
                f"reported {evidence.view_side.value}"
            )
            if warning not in warnings:
                warnings.append(warning)

        # The required front view owns the session-level route. Back evidence
        # is retained for audit and side validation, then inherits the front.
        if view != ViewSlot.FRONT_FLAT:
            self._refresh_canonical_filenames(session)
            return evidence

        session["intake_book_format"] = evidence.book_format.value
        session["intake_route_source"] = "unified_vlm"
        if evidence.book_format == IntakeBookFormat.UNCERTAIN:
            self._block_view_for_intake_classification(
                view_data,
                evidence.error or "slab_raw_classification_uncertain",
            )
            self._refresh_canonical_filenames(session)
            return evidence

        if evidence.book_format == IntakeBookFormat.RAW:
            self._clear_session_slab_state_for_raw(session)
            # The neutral router's raw-cover fields remain in intake evidence,
            # but are not promoted into canonical identity. A second,
            # raw-specific Qwen VLM call runs after routing and owns the
            # CoverIdentityEvidence projection.
        else:
            metadata = slab_metadata_from_intake(evidence, filename=filename)
            if metadata is not None:
                session["slab_metadata"] = metadata.model_dump()
                session["slab_metadata_authority_view"] = ViewSlot.FRONT_FLAT.value
            label_identity = cover_identity_from_intake(evidence)
            self._apply_cover_identity_evidence(
                session,
                label_identity,
                identity_source=IdentitySource.LABEL_OCR,
                edited_by="label_ocr",
            )
            await self._maybe_confirm_identity_with_gcd(session)

        self._refresh_canonical_filenames(session)
        return evidence

    @staticmethod
    def _block_view_for_intake_classification(
        view_data: Dict[str, Any],
        reason: str,
    ) -> None:
        view_data["intake_classification_blocked"] = True
        view_data["grading_ready"] = False
        message = f"Comic intake classification unresolved: {reason}"
        errors = view_data.setdefault("errors", [])
        if message not in errors:
            errors.append(message)

    def _clear_session_slab_state_for_raw(self, session: Dict[str, Any]) -> None:
        """Remove derived slab state when the authoritative front is raw."""

        for key in (
            "slab_metadata",
            "slab_metadata_authority_view",
            "slab_label_crop_paths",
            "slab_book_windows",
        ):
            session.pop(key, None)
        for slot in (ViewSlot.FRONT_FLAT, ViewSlot.BACK_FLAT):
            view_data = (session.get("views") or {}).get(slot.value)
            if not view_data:
                continue
            for key in (
                "slab_book_window",
                "book_window_grading_blocked",
                "book_window_path",
                "book_window_native_path",
                "cover_footprint_polygon",
                "cover_footprint_polygon_image_size",
            ):
                view_data.pop(key, None)
            view_data["errors"] = [
                error
                for error in list(view_data.get("errors") or [])
                if not str(error).startswith("Slab book-window crop unavailable:")
            ]
            self._restore_view_to_full_upload(view_data)

    @staticmethod
    def _restore_view_to_full_upload(view_data: Dict[str, Any]) -> None:
        for target, source in (
            ("path", "full_path"),
            ("native_path", "full_native_path"),
            ("detector_path", "full_detector_path"),
            ("width", "full_working_width"),
            ("height", "full_working_height"),
            ("working_width", "full_working_width"),
            ("working_height", "full_working_height"),
            ("native_width", "full_native_width"),
            ("native_height", "full_native_height"),
        ):
            if view_data.get(source) is not None:
                view_data[target] = view_data[source]
        for field in (
            "detector_width",
            "detector_height",
            "detector_source_width",
            "detector_source_height",
            "detector_scale",
            "detector_resolution_mode",
            "detector_target_long_side",
            "detector_max_pixels",
            "estimated_sahi_slices",
        ):
            full_field = f"full_{field}"
            if view_data.get(full_field) is not None:
                view_data[field] = view_data[full_field]
        if view_data.get("full_native_width") and view_data.get("full_native_height"):
            view_data["resized_from_native"] = (
                view_data.get("full_native_width"),
                view_data.get("full_native_height"),
            ) != (
                view_data.get("full_working_width"),
                view_data.get("full_working_height"),
            )
        view_data["grading_ready"] = True

    def _refresh_canonical_filenames(self, session: Dict[str, Any]) -> None:
        """Derive stable display/export names while preserving storage paths."""

        raw_format = session.get("intake_book_format")
        try:
            book_format = IntakeBookFormat(raw_format)
        except (TypeError, ValueError):
            book_format = (
                IntakeBookFormat.SLAB
                if _session_is_slab_detected(session)
                else IntakeBookFormat.UNCERTAIN
            )
        identity = dict(session.get("identity") or {})
        slab_metadata = self._session_slab_metadata(session)
        for view_name, view_data in (session.get("views") or {}).items():
            try:
                slot = ViewSlot(view_name)
            except ValueError:
                continue
            view_data["canonical_filename"] = build_canonical_filename(
                comic_id=str(session.get("comic_id") or "session"),
                view=slot,
                book_format=book_format,
                series_name=identity.get("series_name"),
                issue_number=identity.get("issue_number"),
                slab_service=slab_metadata.slab_service if slab_metadata else None,
                grade=slab_metadata.label_grade if slab_metadata else None,
            )

    async def upload_view(
        self,
        comic_id: str,
        view: ViewSlot,
        file_bytes: bytes,
        filename: str,
        *,
        allow_low_resolution: bool = False,
        quality_acknowledged: bool = False,
        quality_acknowledgment_source: Optional[str] = None,
    ) -> ViewUploadStatus:
        """Validate and store an uploaded view image."""
        session = self.get_or_create_session(comic_id)

        quality_gate = get_upload_quality_gate().evaluate_bytes(
            file_bytes,
            filename=filename,
            acknowledged=quality_acknowledged,
            acknowledgment_source=quality_acknowledgment_source,
            view=view.value,
        )
        if not quality_gate.allowed:
            errors = [
                (
                    "Photo quality blocked: retake this image."
                    if quality_gate.verdict == "block"
                    else "Photo quality warning must be acknowledged to continue."
                )
            ]
            status = ViewUploadStatus(
                view=view,
                uploaded=False,
                filename=filename,
                original_filename=filename,
                validation_errors=errors,
                quality_gate=quality_gate,
                grading_ready=False,
            )
            session["views"][view.value] = {
                "uploaded": False,
                "filename": filename,
                "original_filename": filename,
                "errors": errors,
                "quality_gate": quality_gate.model_dump(mode="json"),
                "grading_ready": False,
            }
            return status

        # Validate
        is_valid, errors, img = self.photo_validator.validate_image(
            file_bytes,
            filename,
            view,
            allow_low_resolution=allow_low_resolution,
        )

        if not is_valid or img is None:
            status = ViewUploadStatus(
                view=view,
                uploaded=False,
                filename=filename,
                original_filename=filename,
                validation_errors=errors,
            )
            session["views"][view.value] = {
                "filename": filename,
                "original_filename": filename,
                "errors": errors,
                "uploaded": False,
                "quality_gate": quality_gate.model_dump(mode="json"),
            }
            return status

        native_w, native_h = img.size

        # Resize
        resized = self.photo_validator.resize_to_target(img)
        w, h = resized.size

        # Save to disk
        save_dir = UPLOAD_DIR / comic_id
        save_dir.mkdir(parents=True, exist_ok=True)
        suffix = self.photo_validator.native_suffix(filename)
        native_path = save_dir / f"{view.value}_native{suffix}"
        save_path = save_dir / f"{view.value}.jpg"
        detector_path = save_dir / f"{view.value}_detector.jpg"
        book_window_native_path = save_dir / f"{view.value}_book_window_native.jpg"
        book_window_path = save_dir / f"{view.value}_book_window.jpg"
        self._cleanup_previous_view_upload(
            session,
            view,
            save_dir,
            keep_paths={
                native_path,
                save_path,
                detector_path,
                book_window_native_path,
                book_window_path,
            },
        )
        self.photo_validator.save_normalized_native(img, native_path)
        resized_rgb = resized.convert("RGB") if resized.mode != "RGB" else resized
        resized_rgb.save(str(save_path), "JPEG", quality=95)
        detector_image, detector_metadata = self.photo_validator.detector_working_copy(img)
        if detector_metadata["detector_resolution_mode"] == "native":
            detector_path_value = native_path
            if detector_path.exists():
                detector_path.unlink()
        else:
            detector_rgb = (
                detector_image.convert("RGB")
                if detector_image.mode != "RGB"
                else detector_image
            )
            detector_rgb.save(str(detector_path), "JPEG", quality=95)
            detector_path_value = detector_path

        # Update session
        session["views"][view.value] = {
            "filename": filename,
            "original_filename": filename,
            "path": str(save_path),
            "native_path": str(native_path),
            "original_path": str(native_path),
            "full_path": str(save_path),
            "full_native_path": str(native_path),
            "detector_path": str(detector_path_value),
            "full_detector_path": str(detector_path_value),
            "full_working_width": w,
            "full_working_height": h,
            "full_native_width": native_w,
            "full_native_height": native_h,
            "width": w,
            "height": h,
            "working_width": w,
            "working_height": h,
            "native_width": native_w,
            "native_height": native_h,
            "resized_from_native": (native_w, native_h) != (w, h),
            **detector_metadata,
            **{
                f"full_{key}": value
                for key, value in detector_metadata.items()
            },
            "grading_ready": True,
            "uploaded": True,
            "quality_gate": quality_gate.model_dump(mode="json"),
            "errors": [],
        }
        intake_evidence = await self._maybe_process_intake_vision(
            session=session,
            view=view,
            image_path=native_path,
            filename=filename,
        )
        slab_intake_result = await self._maybe_process_slab_intake(
            session=session,
            view=view,
            image_path=native_path,
            crop_root=save_dir / "slab_label_crops" / view.value,
            book_window_native_path=book_window_native_path,
            filename=filename,
            intake_evidence=intake_evidence,
        ) if not (
            slab_label_grade_bypass_enabled()
            and _session_is_slab_detected(session)
        ) else None
        slab_metadata = slab_intake_result.metadata if slab_intake_result else None
        if slab_intake_result and slab_intake_result.book_window:
            self._apply_slab_book_window_to_view(
                session=session,
                view=view,
                book_window=slab_intake_result.book_window,
                book_window_path=book_window_path,
            )
        if (
            view == ViewSlot.FRONT_FLAT
            and _session_is_slab_detected(session)
            and not slab_label_grade_bypass_enabled()
        ):
            await self._maybe_reprocess_inherited_back_slab(session)
        if slab_label_grade_bypass_enabled() and _session_is_slab_detected(session):
            self._prepare_views_for_slab_label_bypass(session)
        self._enforce_slab_book_window_requirement(session)

        # wo20260822H: a CONFIRMED slab detection re-plans the session toward
        # its plan's slab_switches_to via the same one-way switch path as the
        # HTTP endpoint. Mutates only this session; idempotent; no-op when
        # SLAB_AUTO_SWITCH is off (rollback) or detection is unresolved.
        self._maybe_auto_switch_plan_for_slab(session)

        view_data = session["views"][view.value]
        await self._maybe_populate_slab_label_identity(session=session)
        if not view_data.get("book_window_grading_blocked") and not view_data.get(
            "intake_classification_blocked"
        ):
            analysis_image_path = Path(str(view_data["native_path"]))
            await self._maybe_process_identity_ocr(
                session=session,
                view=view,
                image_path=analysis_image_path,
            )
            if not (
                slab_label_grade_bypass_enabled()
                and _session_is_slab_detected(session)
            ):
                await self._maybe_validate_clean_cover_identity(
                    session=session,
                    view=view,
                    image_path=analysis_image_path,
                )

        return ViewUploadStatus(
            view=view,
            uploaded=True,
            filename=filename,
            original_filename=view_data.get("original_filename") or filename,
            canonical_filename=view_data.get("canonical_filename"),
            width=view_data.get("width"),
            height=view_data.get("height"),
            native_width=view_data.get("native_width"),
            native_height=view_data.get("native_height"),
            resized_from_native=bool(view_data.get("resized_from_native")),
            slab_metadata=slab_metadata or self._session_slab_metadata(session),
            intake_evidence=intake_evidence,
            slab_book_window=self._view_slab_book_window(view_data),
            quality_gate=quality_gate,
            validation_errors=list(view_data.get("errors") or []),
            grading_ready=bool(view_data.get("grading_ready", True))
            and not bool(view_data.get("book_window_grading_blocked"))
            and not bool(view_data.get("intake_classification_blocked")),
            # wo20260822H: current plan after any slab auto-switch this upload
            # may have triggered; clients re-fetch the slot plan when this
            # differs from their declared plan.
            effective_plan=session.get("slot_plan"),
            intake_classification_blocked=bool(
                view_data.get("intake_classification_blocked")
            ),
        )

    async def _maybe_process_slab_intake(
        self,
        *,
        session: Dict[str, Any],
        view: ViewSlot,
        image_path: Path,
        crop_root: Path,
        book_window_native_path: Path,
        filename: str,
        intake_evidence: Optional[IntakeVisionEvidence] = None,
    ) -> Optional[SlabIntakeResult]:
        if not slab_intake_enabled():
            return None
        if view not in {ViewSlot.FRONT_FLAT, ViewSlot.BACK_FLAT}:
            return None

        unified_route = session.get("intake_route_source") == "unified_vlm"
        confirmed_slab = False
        run_ocr = True
        metadata_override: Mapping[str, Any] | SlabMetadata | None = None
        if unified_route:
            if session.get("intake_book_format") != IntakeBookFormat.SLAB.value:
                return None
            confirmed_slab = True
            run_ocr = False
            if view == ViewSlot.FRONT_FLAT:
                metadata_override = session.get("slab_metadata")
        elif intake_vision_enabled() and intake_evidence is not None:
            # A back uploaded before the authoritative front is retained but
            # not independently allowed to route the whole pair as a slab.
            return None

        try:
            result = await self.slab_intake.process_view_with_book_window(
                image_path=image_path,
                output_dir=crop_root,
                filename=filename,
                user_metadata=session.get("slab_user_metadata"),
                book_window_output_path=book_window_native_path,
                confirmed_slab=confirmed_slab,
                metadata_override=metadata_override,
                run_ocr=run_ocr,
            )
        except Exception:
            logger.warning("Slab intake failed for %s/%s", session.get("comic_id"), view.value, exc_info=True)
            return None
        if result.label_crop_paths is not None:
            session.setdefault("slab_label_crop_paths", {})[view.value] = dict(
                result.label_crop_paths
            )

        metadata = result.metadata
        if metadata is None:
            return result
        if unified_route:
            # The unified front read is authoritative. Back intake never
            # reaches this branch with metadata, and therefore cannot replace
            # a front grade/cert/service with a hallucinated back value.
            merged = metadata
        else:
            merged = merge_slab_metadata(session.get("slab_metadata"), metadata)
        if merged is None:
            return result
        session["slab_metadata"] = merged.model_dump()
        self._refresh_canonical_filenames(session)
        return SlabIntakeResult(
            metadata=merged,
            detections=result.detections,
            book_window=result.book_window,
            label_crop_paths=result.label_crop_paths,
        )

    async def _maybe_reprocess_inherited_back_slab(
        self,
        session: Dict[str, Any],
    ) -> None:
        """Apply a newly confirmed front slab route to an earlier back upload."""

        back_data = (session.get("views") or {}).get(ViewSlot.BACK_FLAT.value)
        if not back_data:
            return
        existing = self._view_slab_book_window(back_data)
        if existing and existing.state == "resolved":
            return
        native_value = back_data.get("full_native_path") or back_data.get("original_path")
        if not native_value:
            return
        native_path = Path(str(native_value))
        save_dir = native_path.parent
        result = await self._maybe_process_slab_intake(
            session=session,
            view=ViewSlot.BACK_FLAT,
            image_path=native_path,
            crop_root=save_dir / "slab_label_crops" / ViewSlot.BACK_FLAT.value,
            book_window_native_path=save_dir / "back_flat_book_window_native.jpg",
            filename=str(back_data.get("original_filename") or back_data.get("filename") or native_path.name),
            intake_evidence=self._session_intake_evidence_by_view(session).get(
                ViewSlot.BACK_FLAT.value
            ),
        )
        if result and result.book_window:
            self._apply_slab_book_window_to_view(
                session=session,
                view=ViewSlot.BACK_FLAT,
                book_window=result.book_window,
                book_window_path=save_dir / "back_flat_book_window.jpg",
            )

    def _apply_slab_book_window_to_view(
        self,
        *,
        session: Dict[str, Any],
        view: ViewSlot,
        book_window: Any,
        book_window_path: Path,
    ) -> None:
        """Switch only resolved slab views onto book-window detector paths."""
        view_data = session["views"][view.value]
        evidence = book_window.evidence
        session.setdefault("slab_book_windows", {})[view.value] = evidence.model_dump()
        view_data["slab_book_window"] = evidence.model_dump()
        if evidence.state != "resolved" or book_window.native_path is None:
            reason = evidence.reason or "slab_book_window_unavailable"
            self._block_view_for_slab_book_window(view_data, reason)
            return

        with Image.open(book_window.native_path) as source:
            native_crop = ImageOps.exif_transpose(source).convert("RGB")
        working_crop = self.photo_validator.resize_to_target(native_crop)
        working_crop.save(book_window_path, "JPEG", quality=95)
        detector_image, detector_metadata = self.photo_validator.detector_working_copy(
            native_crop
        )
        detector_path = book_window_path.parent / f"{view.value}_detector.jpg"
        if detector_metadata["detector_resolution_mode"] == "native":
            detector_path_value = Path(book_window.native_path)
            if detector_path.exists():
                detector_path.unlink()
        else:
            detector_rgb = (
                detector_image.convert("RGB")
                if detector_image.mode != "RGB"
                else detector_image
            )
            detector_rgb.save(detector_path, "JPEG", quality=95)
            detector_path_value = detector_path
        native_width, native_height = native_crop.size
        working_width, working_height = working_crop.size
        view_data.update(
            {
                "path": str(book_window_path),
                "native_path": str(book_window.native_path),
                "book_window_path": str(book_window_path),
                "book_window_native_path": str(book_window.native_path),
                "detector_path": str(detector_path_value),
                "width": working_width,
                "height": working_height,
                "working_width": working_width,
                "working_height": working_height,
                "native_width": native_width,
                "native_height": native_height,
                "resized_from_native": (native_width, native_height)
                != (working_width, working_height),
                **detector_metadata,
                "book_window_grading_blocked": False,
                "grading_ready": not bool(view_data.get("intake_classification_blocked")),
            }
        )
        view_data["errors"] = [
            error
            for error in list(view_data.get("errors") or [])
            if not str(error).startswith("Slab book-window crop unavailable:")
        ]
        if evidence.source == "dominant_cover_quadrilateral":
            view_data["cover_footprint_polygon"] = [
                [0.0, 0.0],
                [float(working_width), 0.0],
                [float(working_width), float(working_height)],
                [0.0, float(working_height)],
            ]
            # This polygon is authored in the working book-window crop. The
            # harness may select the native crop for audit runs, so retain the
            # source dimensions for a coordinate-preserving rescale at read time.
            view_data["cover_footprint_polygon_image_size"] = [
                working_width,
                working_height,
            ]
        else:
            # The body-frame fallback has no cover-tight perimeter; preserve
            # the gate's normal reference-or-fail-open behavior for it.
            view_data.pop("cover_footprint_polygon", None)
            view_data.pop("cover_footprint_polygon_image_size", None)

    def _enforce_slab_book_window_requirement(self, session: Dict[str, Any]) -> None:
        """A detected slab may never fall back to full-slab defect inference."""
        if not _session_is_slab_detected(session):
            return
        if slab_label_grade_bypass_enabled():
            return
        for slot in (ViewSlot.FRONT_FLAT, ViewSlot.BACK_FLAT):
            view_data = (session.get("views") or {}).get(slot.value)
            if not view_data:
                continue
            window = self._view_slab_book_window(view_data)
            if window and window.state == "resolved":
                continue
            reason = "slab_book_window_required_for_detected_slab"
            self._block_view_for_slab_book_window(view_data, reason)

    def _prepare_views_for_slab_label_bypass(self, session: Dict[str, Any]) -> None:
        """Keep slab uploads as provenance without creating detector inputs."""

        session["slab_label_grade_bypass"] = True
        for view_data in (session.get("views") or {}).values():
            self._restore_view_to_full_upload(view_data)
            for key in (
                "slab_book_window",
                "book_window_grading_blocked",
                "book_window_path",
                "book_window_native_path",
                "cover_footprint_polygon",
                "cover_footprint_polygon_image_size",
            ):
                view_data.pop(key, None)
            view_data["errors"] = [
                error
                for error in list(view_data.get("errors") or [])
                if not str(error).startswith("Slab book-window crop unavailable:")
            ]
            view_data["grading_ready"] = True

    @staticmethod
    def _block_view_for_slab_book_window(view_data: Dict[str, Any], reason: str) -> None:
        view_data["book_window_grading_blocked"] = True
        view_data["grading_ready"] = False
        message = f"Slab book-window crop unavailable: {reason}"
        errors = view_data.setdefault("errors", [])
        if message not in errors:
            errors.append(message)

    async def _maybe_populate_slab_label_identity(
        self,
        *,
        session: Dict[str, Any],
    ) -> None:
        """Populate session identity from slab label OCR and cert evidence.

        Slab label OCR produces title/publisher/date text (e.g. "Action
        Comics #168", "DC Comics, 5/52") but D2's raw-cover OCR identity
        stage (_maybe_process_identity_ocr) skips slab-detected sessions
        entirely, since slab label OCR is the authoritative identity path
        for slabbed books. Without this stage, session identity stayed
        null for slabs, so neither the GCD hook nor D3's clean-cover
        validation ever ran for them -- violating Robert's rule that the
        clean-cover check runs for ALL comics, slab or raw.

        Mirrors D2's _apply_cover_identity_evidence: every field parsed
        from the label fills an unset session field directly; a field
        that already holds a differing value goes through
        record_metadata_edit(edited_by="label_ocr") so the prior
        value+source is preserved in the ledger. Runs the same GCD
        confirmation hook D2 uses so D3 (_maybe_validate_clean_cover_identity)
        can run for slab sessions too -- called here rather than left to
        D3's own gcd_issue_id-is-None fallback so identity is confirmed as
        soon as it is populated, including for slab-only views (back_flat)
        that D3 itself never visits.

        Gated by INTAKE_IDENTITY_OCR_ENABLED, the same flag D2 uses --
        this is the slab counterpart to that stage, not a second one.
        Slab detection itself stays under SLAB_INTAKE_ENABLED as today.
        """
        if not intake_identity_ocr_enabled():
            return
        slab_metadata = session.get("slab_metadata") or {}
        if not slab_metadata.get("is_slabbed"):
            return

        applied_any = False
        parsed = parse_slab_label_identity(slab_metadata.get("label_raw_lines"))
        if parsed:
            applied_any = self._apply_slab_label_identity(session, parsed)

        cert_identity = self._cert_lookup_identity_from_metadata(slab_metadata)
        if cert_identity:
            applied_any = self._apply_cert_lookup_identity(
                session,
                cert_identity,
            ) or applied_any
        if applied_any or cert_identity:
            await self._maybe_confirm_identity_with_gcd(session)

    def _apply_slab_label_identity(
        self,
        session: Dict[str, Any],
        parsed: Dict[str, Any],
    ) -> bool:
        """Populate session identity fields from parsed slab label OCR text.

        Same fill/ledger rule as _apply_cover_identity_evidence: an unset
        field is filled directly; a field already holding a differing
        value goes through record_metadata_edit (edited_by="label_ocr") so
        the prior value+source is preserved. record_metadata_edit itself
        no-ops when the value is unchanged.
        """
        field_map = (
            ("series_name", parsed.get("series_name")),
            ("issue_number", parsed.get("issue_number")),
            ("publisher", parsed.get("publisher")),
            ("year", parsed.get("year")),
        )
        applied_any = False
        for field_name, value in field_map:
            if not value:
                continue
            identity_container = dict(session.get("identity") or {})
            if identity_container.get(field_name):
                self.record_metadata_edit(
                    session, f"identity.{field_name}", value, edited_by="label_ocr",
                )
            else:
                identity_container[field_name] = value
                session["identity"] = identity_container
            applied_any = True

        if applied_any:
            identity_container = dict(session.get("identity") or {})
            identity_container["source"] = IdentitySource.LABEL_OCR.value
            session["identity"] = identity_container
        return applied_any

    def _cert_lookup_identity_from_metadata(
        self,
        slab_metadata: Dict[str, Any],
    ) -> Dict[str, Any]:
        lookup = slab_metadata.get("cert_lookup") or {}
        if lookup.get("status") != "success":
            return {}
        parsed: Dict[str, Any] = {}
        if lookup.get("title"):
            parsed["series_name"] = lookup["title"]
        if lookup.get("issue_no"):
            parsed["issue_number"] = str(lookup["issue_no"])
        if lookup.get("publisher"):
            parsed["publisher"] = lookup["publisher"]
        year = _year_from_issue_date(lookup.get("issue_date"))
        if year is not None:
            parsed["year"] = year
        return parsed

    def _apply_cert_lookup_identity(
        self,
        session: Dict[str, Any],
        parsed: Dict[str, Any],
    ) -> bool:
        """Fill missing session identity from cert lookup.

        Conflicts with existing OCR/user identity are recorded on
        slab_metadata.cert_lookup_mismatches and do not replace the existing
        value. The clean-cover validator remains the final identity authority.
        """
        field_map = (
            ("series_name", parsed.get("series_name")),
            ("issue_number", parsed.get("issue_number")),
            ("publisher", parsed.get("publisher")),
            ("year", parsed.get("year")),
        )
        applied_any = False
        for field_name, value in field_map:
            if not value:
                continue
            identity_container = dict(session.get("identity") or {})
            existing = identity_container.get(field_name)
            if existing:
                if _identity_values_differ(existing, value):
                    self._append_cert_lookup_mismatch(
                        session,
                        f"identity.{field_name}: existing={existing!r} cert_lookup={value!r}",
                    )
                continue
            identity_container[field_name] = value
            session["identity"] = identity_container
            applied_any = True

        if applied_any:
            identity_container = dict(session.get("identity") or {})
            if identity_container.get("source") in (None, IdentitySource.USER_SUBMITTED.value):
                identity_container["source"] = IdentitySource.CERT_LOOKUP.value
            session["identity"] = identity_container
        return applied_any

    @staticmethod
    def _append_cert_lookup_mismatch(session: Dict[str, Any], mismatch: str) -> None:
        slab_metadata = dict(session.get("slab_metadata") or {})
        mismatches = list(slab_metadata.get("cert_lookup_mismatches") or [])
        if mismatch not in mismatches:
            mismatches.append(mismatch)
        slab_metadata["cert_lookup_mismatches"] = mismatches
        session["slab_metadata"] = slab_metadata

    async def _maybe_process_identity_ocr(
        self,
        *,
        session: Dict[str, Any],
        view: ViewSlot,
        image_path: Path,
    ) -> Optional[CoverIdentityEvidence]:
        """Run raw-cover identity OCR on the front view (WO-2026-07-09-D2).

        Feature-gated off (INTAKE_IDENTITY_OCR_ENABLED). Only runs on
        front_flat, and only when the session has not been slab-detected —
        slab label OCR is the authoritative identity path for slabbed books.
        OCR failure must never fail the upload: any exception here is caught,
        logged, and recorded on the evidence's `error` field.
        """
        if not intake_identity_ocr_enabled():
            return None
        if view != ViewSlot.FRONT_FLAT:
            return None
        if _session_is_slab_detected(session):
            return None
        try:
            evidence = await extract_cover_identity(image_path)
        except Exception:
            logger.warning(
                "Cover identity OCR failed for %s", session.get("comic_id"), exc_info=True,
            )
            evidence = CoverIdentityEvidence(error="cover_identity_ocr_unhandled_error")

        session["cover_identity_evidence"] = evidence.model_dump()
        self._apply_cover_identity_evidence(
            session,
            evidence,
            # Unified uploads may carry explicit job/user identity that must
            # remain authoritative. Preserve the legacy standalone OCR stage's
            # overwrite-and-ledger contract for callers outside that router.
            replace_existing=session.get("intake_route_source") != "unified_vlm",
        )
        await self._maybe_confirm_identity_with_gcd(session)
        self._refresh_canonical_filenames(session)
        return evidence

    def _apply_cover_identity_evidence(
        self,
        session: Dict[str, Any],
        evidence: CoverIdentityEvidence,
        *,
        identity_source: IdentitySource = IdentitySource.COVER_OCR,
        edited_by: str = "cover_ocr",
        replace_existing: bool = True,
    ) -> bool:
        """Populate session identity fields from cover OCR evidence.

        OCR fills all extracted fields first (Robert, 2026-07-09): every
        non-empty field the OCR extracted is written with
        IdentitySource.COVER_OCR. A field with no prior value is filled
        directly. A field that already holds a differing value goes through
        record_metadata_edit (edited_by="cover_ocr") so the prior
        value+source is preserved in the ledger; record_metadata_edit itself
        no-ops when the value is unchanged. Unified intake passes
        ``replace_existing=False`` for raw imports so explicit uploader/job
        identity remains authoritative while the OCR disagreement stays in the
        separate intake evidence. Filename-derived import identity is lower
        priority and may still be replaced by the visual cover read. Legacy
        callers retain the overwrite behavior.
        """
        field_map = (
            ("series_name", evidence.series_title),
            ("issue_number", evidence.issue_number),
            ("publisher", evidence.publisher),
        )
        applied_any = False
        for field_name, value in field_map:
            if not value:
                continue
            identity_container = dict(session.get("identity") or {})
            if identity_container.get(field_name):
                existing_source = identity_container.get("source")
                if (
                    not replace_existing
                    and existing_source != IdentitySource.FILENAME.value
                ):
                    continue
                self.record_metadata_edit(
                    session, f"identity.{field_name}", value, edited_by=edited_by,
                )
            else:
                identity_container[field_name] = value
                session["identity"] = identity_container
            applied_any = True

        if applied_any:
            identity_container = dict(session.get("identity") or {})
            identity_container["source"] = identity_source.value
            session["identity"] = identity_container
        return applied_any

    async def _maybe_confirm_identity_with_gcd(self, session: Dict[str, Any]) -> None:
        """Confirm cover-OCR identity against GCD when evidence has both fields.

        Guards cleanly when the GCD DB is not configured/reachable (skips
        silently at runtime). Fully mockable via the `reference_catalog`
        constructor arg for tests.
        """
        identity = session.get("identity") or {}
        series_name = identity.get("series_name")
        issue_number = identity.get("issue_number")
        if not series_name or not issue_number:
            return

        catalog = self.reference_catalog
        if catalog is None:
            try:
                from app.services.reference_catalog import ReferenceCatalogService
                catalog = ReferenceCatalogService()
            except Exception:
                logger.debug(
                    "Reference catalog unavailable for GCD identity confirmation",
                    exc_info=True,
                )
                return

        try:
            if not catalog.is_available():
                return
            match = catalog.confirm_identity(
                title=series_name,
                issue_number=issue_number,
                publisher=identity.get("publisher") or "",
                year=int(identity.get("year") or 0),
            )
        except Exception:
            logger.warning("GCD identity confirmation failed", exc_info=True)
            return

        identity_container = dict(session.get("identity") or {})
        identity_container["verification_state"] = match.verification_state
        if match.gcd_issue_id is not None:
            identity_container["gcd_issue_id"] = match.gcd_issue_id
        if match.gcd_series_id is not None:
            identity_container["gcd_series_id"] = match.gcd_series_id
        if match.verification_state == "gcd_confirmed":
            gcd_publisher = str(getattr(match, "gcd_publisher", "") or "").strip()
            if not identity_container.get("publisher") and gcd_publisher:
                identity_container["publisher"] = gcd_publisher
                session["publisher"] = gcd_publisher
            if not identity_container.get("year"):
                try:
                    gcd_year = int(getattr(match, "gcd_year", 0) or 0)
                except (TypeError, ValueError):
                    gcd_year = 0
                if gcd_year > 0:
                    identity_container["year"] = gcd_year
                    session["year"] = gcd_year
        session["identity"] = identity_container
        # Cached verbatim (not just verification_state/gcd_issue_id) so the
        # clean-cover identity validation stage (WO-2026-07-09-D3) can build
        # CoverBrowser reference candidates and apply canonical
        # title/issue/year values without re-querying GCD. `match` is a
        # real GCDIdentityMatch dataclass at runtime but tests commonly mock
        # it (e.g. MagicMock), which dataclasses.asdict() rejects — fall
        # back to a field-by-field read for anything asdict() can't handle.
        try:
            session["gcd_identity_match"] = dataclasses.asdict(match)
        except TypeError:
            session["gcd_identity_match"] = {
                "submitted_title": getattr(match, "submitted_title", ""),
                "submitted_issue": getattr(match, "submitted_issue", ""),
                "submitted_publisher": getattr(match, "submitted_publisher", ""),
                "submitted_year": getattr(match, "submitted_year", 0),
                "verification_state": getattr(match, "verification_state", "unavailable"),
                "reason": getattr(match, "reason", ""),
                "gcd_issue_id": getattr(match, "gcd_issue_id", None),
                "gcd_series_id": getattr(match, "gcd_series_id", None),
                "gcd_title": getattr(match, "gcd_title", ""),
                "gcd_issue_number": getattr(match, "gcd_issue_number", ""),
                "gcd_publisher": getattr(match, "gcd_publisher", ""),
                "gcd_year": getattr(match, "gcd_year", None),
                "name_similarity": getattr(match, "name_similarity", 0.0),
            }

    # ------------------------------------------------------------------
    # Clean-cover VLM identity validation (WO-2026-07-09-D3)
    # ------------------------------------------------------------------

    async def _maybe_validate_clean_cover_identity(
        self,
        *,
        session: Dict[str, Any],
        view: ViewSlot,
        image_path: Path,
    ) -> Optional[IdentityMatchVerdict]:
        """Confirm title/issue/date by matching the front photo against a clean reference.

        Gated by INTAKE_IDENTITY_OCR_ENABLED — the same flag as D2's
        raw-cover OCR stage, since this is a continuation of one intake
        stage rather than a second one. Unlike D2's raw-cover OCR (which
        only runs for non-slab sessions), this runs for ALL comics, slab and
        raw: identity may already be GCD-confirmed by D2's hook (raw covers)
        or may have been confirmed separately for a slab-detected session
        (e.g. cert lookup or explicit user confirmation via
        set_submission_identity), where D2's hook never runs. Either way the
        visual match always uses the detector-facing front_flat photo. For a
        detected slab that is the phase-2 perspective-corrected book window;
        the retained full slab remains metadata/audit evidence only.

        WO-2026-07-10-F: a stored/fetchable CoverBrowser reference can be a
        legitimate variant cover of the issue (different printing/promo)
        that happens to mismatch THIS submission's photo while being
        exactly right for a different copy — a different_issue verdict
        against one variant only rules that variant out for *this session*,
        never store-wide. Validation walks not-yet-tried variants (stored
        copies first, then a fresh CoverBrowser fetch) until one matches,
        all are exhausted (graceful no-op, same as "no reference
        available"), or a non-different_issue verdict (same_issue,
        uncertain) is reached. A same_issue match at/above the confidence
        floor is recorded on the session as session["matched_reference"] —
        the only reference WO-2026-07-09-E's defect-diff fast path may
        reuse (see _stored_reference_fast_path). "visual_conflict" is only
        applied when at least one variant was compared and none matched.

        Never raises and never blocks the upload: any failure (no GCD match,
        no reference image, transport error) leaves identity state as-is.
        """
        if not intake_identity_ocr_enabled():
            return None
        if view != ViewSlot.FRONT_FLAT:
            return None

        identity_container = dict(session.get("identity") or {})
        if identity_container.get("gcd_issue_id") is None:
            # Raw-cover sessions already ran this via _maybe_process_identity_ocr;
            # slab-detected sessions (D2 skips those) have not, so try here.
            await self._maybe_confirm_identity_with_gcd(session)
            identity_container = dict(session.get("identity") or {})

        gcd_issue_id = identity_container.get("gcd_issue_id")
        if gcd_issue_id is None or identity_container.get("verification_state") != "gcd_confirmed":
            return None

        catalog = self.reference_catalog
        if catalog is None:
            try:
                from app.services.reference_catalog import ReferenceCatalogService
                catalog = ReferenceCatalogService()
            except Exception:
                logger.debug(
                    "Reference catalog unavailable for reference image fetch",
                    exc_info=True,
                )
                return None

        match = None
        match_data = session.get("gcd_identity_match")
        if match_data:
            try:
                from app.services.reference_catalog import GCDIdentityMatch
                match = GCDIdentityMatch(**match_data)
            except Exception:
                logger.debug("Could not rebuild GCDIdentityMatch from session", exc_info=True)
                match = None

        side = "front"
        tried_variants: set = set(session.get("identity_validation_tried_variants") or [])
        last_verdict: Optional[IdentityMatchVerdict] = None

        while True:
            try:
                variant, reference_path = await self._next_reference_variant(
                    catalog, gcd_issue_id, side, match, tried_variants,
                )
            except Exception:
                logger.warning(
                    "Reference image lookup failed for %s", session.get("comic_id"), exc_info=True,
                )
                break
            if not reference_path:
                break
            tried_variants.add(variant)

            try:
                verdict = await validate_identity_against_reference(
                    front_path=image_path,
                    reference_path=reference_path,
                    identity=identity_container,
                )
            except Exception:
                logger.warning(
                    "Clean-cover identity validation failed for %s", session.get("comic_id"), exc_info=True,
                )
                break

            session["identity_match_verdict"] = verdict.model_dump()
            if verdict.error:
                session["identity_validation_tried_variants"] = sorted(tried_variants)
                return verdict

            last_verdict = verdict
            if verdict.verdict == "same_issue" and verdict.confidence >= identity_match_min_confidence():
                session["matched_reference"] = {
                    "gcd_issue_id": gcd_issue_id,
                    "side": side,
                    "variant": variant,
                    "path": reference_path,
                    "verdict": verdict.verdict,
                    "confidence": verdict.confidence,
                }
                self._apply_identity_match_verdict(session, verdict)
                session["identity_validation_tried_variants"] = sorted(tried_variants)
                return verdict

            if verdict.verdict == "different_issue":
                continue  # this variant is wrong for THIS session; try the next one

            break  # uncertain, or same_issue below floor: stop trying variants

        session["identity_validation_tried_variants"] = sorted(tried_variants)
        if last_verdict is not None:
            self._apply_identity_match_verdict(session, last_verdict)
        return last_verdict

    async def _next_reference_variant(
        self,
        catalog: Any,
        gcd_issue_id: int,
        side: str,
        match: Optional[Any],
        tried_variants: set,
    ) -> tuple[Optional[str], Optional[str]]:
        """Return the next (variant, local_path) not yet tried this session.

        Checks already-stored variants first (no network), then fetches one
        fresh CoverBrowser candidate when a confirmed GCD match is
        available. (None, None) when nothing untried remains — the caller
        treats that as "no reference available" (graceful no-op).

        Skips a stored variant whose source_url matches a variant already
        tried this session under a different position label (2026-07-10
        live-run follow-up: multiple slug variants x variant_index can
        build the same URL, and re-judging the same image wastes a VLM
        call). "" source_urls (rebuilt-from-scan entries) never match.
        """
        stored_entries = catalog.list_stored_variants(gcd_issue_id, side)
        tried_urls = {
            source_url
            for variant, _local_path, source_url in stored_entries
            if source_url and variant in tried_variants
        }
        for variant, local_path, source_url in stored_entries:
            if variant in tried_variants:
                continue
            if source_url and source_url in tried_urls:
                continue
            return variant, local_path
        if match is None:
            return None, None
        candidates = catalog.build_coverbrowser_candidates(match, side=side)
        if not candidates:
            return None, None
        fetched = await catalog.fetch_and_store_next_variant(candidates, tried_variants)
        if not fetched:
            return None, None
        return fetched

    def _apply_identity_match_verdict(
        self,
        session: Dict[str, Any],
        verdict: IdentityMatchVerdict,
    ) -> None:
        """Apply an IdentityMatchVerdict to session identity state.

        same_issue at/above the confidence floor: verification_state becomes
        visual_confirmed, and canonical GCD title/issue/year values are
        applied through the D1 tracked-edit ledger (originals preserved)
        wherever they differ from the current value. same_issue below the
        floor: no state change. different_issue: verification_state becomes
        visual_conflict — never silently resolved. uncertain: the
        needs_user_confirmation flag is set for a future audit UI to
        resolve; identity values are left untouched in all non-confirming
        cases.
        """
        identity_container = dict(session.get("identity") or {})

        if verdict.verdict == "same_issue":
            if verdict.confidence < identity_match_min_confidence():
                return
            identity_container["verification_state"] = "visual_confirmed"
            identity_container["needs_user_confirmation"] = False
            session["identity"] = identity_container
            self._apply_canonical_gcd_values(session)
        elif verdict.verdict == "different_issue":
            identity_container["verification_state"] = "visual_conflict"
            session["identity"] = identity_container
        elif verdict.verdict == "uncertain":
            identity_container["needs_user_confirmation"] = True
            session["identity"] = identity_container

    def _apply_canonical_gcd_values(self, session: Dict[str, Any]) -> None:
        """Apply canonical GCD series_name/issue_number/year via the D1 ledger.

        Only fields where the canonical GCD value differs from the current
        session value are edited; record_metadata_edit no-ops (and adds no
        ledger entry) for unchanged values on its own.
        """
        match_data = session.get("gcd_identity_match") or {}
        canonical = (
            ("series_name", match_data.get("gcd_title")),
            ("issue_number", match_data.get("gcd_issue_number")),
            ("year", match_data.get("gcd_year")),
        )
        for field_name, canonical_value in canonical:
            if not canonical_value:
                continue
            current_value = (session.get("identity") or {}).get(field_name)
            if _plain_str(canonical_value) == _plain_str(current_value):
                continue
            self.record_metadata_edit(
                session, f"identity.{field_name}", canonical_value,
                edited_by="clean_cover_validation",
            )

    def _cleanup_previous_view_upload(
        self,
        session: Dict[str, Any],
        view: ViewSlot,
        save_dir: Path,
        *,
        keep_paths: set[Path],
    ) -> None:
        previous = dict((session.get("views") or {}).get(view.value) or {})
        if not previous:
            return
        try:
            base_dir = save_dir.resolve(strict=False)
            keep_resolved = {path.resolve(strict=False) for path in keep_paths}
        except OSError:
            return

        seen: set[Path] = set()
        for key in (
            "path",
            "native_path",
            "original_path",
            "full_path",
            "full_native_path",
            "full_detector_path",
            "book_window_path",
            "book_window_native_path",
            "detector_path",
        ):
            raw_path = previous.get(key)
            if not raw_path:
                continue
            path = Path(str(raw_path))
            try:
                resolved = path.resolve(strict=False)
            except OSError:
                continue
            if resolved in seen or resolved in keep_resolved:
                continue
            seen.add(resolved)
            try:
                resolved.relative_to(base_dir)
            except ValueError:
                continue
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                logger.debug("Failed to remove old upload file %s", path, exc_info=True)

    # -- Pipeline execution --

    async def run_pipeline(self, comic_id: str) -> PremiumGradeResult:
        cost_db_ctx_holder: Dict[str, Any] = {"ctx": None}
        try:
            return await self._run_pipeline_inner(comic_id, cost_db_ctx_holder)
        finally:
            ctx = cost_db_ctx_holder.get("ctx")
            if ctx is not None:
                try:
                    ctx.__exit__(None, None, None)
                except Exception:
                    logger.debug("VLM cost DB session cleanup failed", exc_info=True)

    async def _run_pipeline_inner(
        self,
        comic_id: str,
        cost_db_ctx_holder: Optional[Dict[str, Any]] = None,
    ) -> PremiumGradeResult:
        """Run the full premium grading pipeline.

        Three-stage architecture:
          Stage 1: YOLO26s + SAHI on each view (proposal generation, high recall)
          Stage 2: VLM verification + discovery (context-aware severity & FP filter)
          Stage 3: Clean cover diff on front_flat (pixel-level ground truth)
          Fusion:  Three-way merge with consensus scoring

        Then:
          - Build DefectEvidence from fused results
          - Deduplicate across views
          - Score pressing likelihood
          - Compute aggregate grade

        When self._artifact_store is set, each stage output is persisted
        immediately so the run is fully replayable from stored records.
        """
        t0 = time.time()
        # Use comic_id as the job_id for persistence (1:1 in the current design).
        # A distinct job_id can be injected if the same comic is graded multiple times.
        _job_id = comic_id
        # wo20260822F hardening (audit residual): lookup-only. run_pipeline is
        # an internal grading entry; callers gate readiness first, so a missing
        # session here means the caller bypassed the gates - refuse without
        # creating anything.
        session = self.get_session_if_exists(comic_id)
        if session is None or not session["views"]:
            raise ValueError("No views uploaded for this comic")

        all_detections_raw: List[Dict[str, Any]] = []
        view_evidences: List[ViewEvidence] = []
        view_images: Dict[str, Image.Image] = {}
        front_flat_path: Optional[str] = None
        # Per-stage latency accumulators for telemetry
        _yolo_total_ms = 0.0
        _m2f_total_ms = 0.0
        _dino_total_ms = 0.0
        _dino_proposal_total = 0
        _dino_statuses: List[str] = []

        # ── Stage 1: YOLO proposals (per view) ──────────────────────
        for view_slot in ViewSlot:
            vdata = session["views"].get(view_slot.value)
            if not vdata or "path" not in vdata:
                continue
            if vdata.get("book_window_grading_blocked"):
                logger.warning(
                    "Skipping %s: full slab inference is disabled without a book window",
                    view_slot.value,
                )
                continue
            if vdata.get("intake_classification_blocked"):
                logger.warning(
                    "Skipping %s: comic intake classification is unresolved",
                    view_slot.value,
                )
                continue

            vt0 = time.time()
            img_path = vdata["path"]
            img = Image.open(img_path)
            img_w, img_h = img.size
            view_images[view_slot.value] = img

            # Centerfold: skip defect detection, used for page quality only
            if view_slot == ViewSlot.CENTERFOLD:
                continue

            # Track front_flat for Stage 3
            if view_slot == ViewSlot.FRONT_FLAT:
                front_flat_path = img_path

            # YOLO + SAHI proposals (timed for telemetry)
            _yolo_t0 = time.time()
            detections = await self._run_yolo_proposals(img_path)
            _yolo_inference_ms = (time.time() - _yolo_t0) * 1000
            _yolo_total_ms += _yolo_inference_ms

            if view_slot == ViewSlot.FRONT_FLAT:
                _dino_t0 = time.time()
                dino_detections = await self._run_dino_reference_proposals(
                    comic_id=comic_id,
                    session=session,
                    scan_path=img_path,
                    img_w=img_w,
                    img_h=img_h,
                    view_slot=view_slot,
                )
                _dino_ms = (time.time() - _dino_t0) * 1000
                _dino_total_ms += _dino_ms
                _dino_proposal_total += len(dino_detections)
                if dino_detections:
                    detections.extend(dino_detections)
                    _dino_statuses.append("ok")

            # ── Persist ScoutRecord immediately after YOLO runs ──────────
            _scout_id = self._persist_scout(
                job_id=_job_id,
                view=view_slot.value,
                proposals=detections,
                img_w=img_w,
                img_h=img_h,
                inference_ms=_yolo_inference_ms,
            )

            # Mask2Former refinement (timed for telemetry)
            _m2f_t0 = time.time()
            refined = await self._run_premium_refinement(
                img, detections, view_slot, img_w, img_h
            )
            _before_dino_filter = len(refined)
            refined = [
                d for d in refined
                if not (
                    d.get("proposal_only")
                    and not d.get("proposal_verified")
                )
            ]
            if len(refined) != _before_dino_filter:
                logger.info(
                    "DINO proposal-only filter [%s]: dropped %d unverified regions",
                    view_slot.value,
                    _before_dino_filter - len(refined),
                )
            _m2f_total_ms += (time.time() - _m2f_t0) * 1000

            # ── Persist DetectorRecord for each refined detection ────────
            for _pi, _rd in enumerate(refined):
                self._persist_detector(
                    job_id=_job_id,
                    scout_record_id=_scout_id,
                    proposal_index=_pi,
                    detection=_rd,
                )
                # Stash scout ref + proposal index for FamilyResult linkage
                _rd["_scout_record_id"] = _scout_id
                _rd["_proposal_index"] = _pi

            # Tag each detection with view and dimensions
            for d in refined:
                d["view"] = view_slot.value
                d["img_w"] = img_w
                d["img_h"] = img_h
                if "source" not in d:
                    d["source"] = "yolo"

            all_detections_raw.extend(refined)

            view_evidences.append(ViewEvidence(
                view=view_slot,
                original_filename=(
                    vdata.get("original_filename") or vdata.get("filename")
                ),
                canonical_filename=vdata.get("canonical_filename"),
                image_width=img_w,
                image_height=img_h,
                slab_book_window=self._view_slab_book_window(vdata),
                quality_gate=self._view_upload_quality(vdata),
                defects=[],  # populated after fusion
                inference_ms=round((time.time() - vt0) * 1000, 1),
            ))

        if not view_evidences:
            raise ValueError("No usable views were processed for this comic")

        # ── Stage 1b: Gemma describe (class-selective) ────────────
        # Runs AFTER all YOLO proposals are collected. Adds natural-language
        # descriptions and severity estimates for structural defect classes
        # where Gemma demonstrably improves downstream VLM judgment accuracy.
        _gemma_tel = None
        _gemma_total_ms = 0.0
        try:
            from app.services.gemma_describe_service import gemma_describe_service
            if gemma_describe_service.is_available:
                _gemma_t0 = time.time()
                # Group detections by view so we pass the correct image
                _dets_by_view: Dict[str, List[Dict[str, Any]]] = {}
                for d in all_detections_raw:
                    v = d.get("view", "front_flat")
                    _dets_by_view.setdefault(v, []).append(d)

                for view_name, view_dets in _dets_by_view.items():
                    view_img = view_images.get(view_name)
                    if view_img is None:
                        continue
                    vw, vh = view_img.size
                    _gemma_tel = await gemma_describe_service.describe_detections(
                        detections=view_dets,
                        image=view_img,
                        img_w=vw,
                        img_h=vh,
                        yolo_class_names=YOLO_CLASS_NAMES,
                    )

                _gemma_total_ms = (time.time() - _gemma_t0) * 1000
                if _gemma_tel:
                    logger.info(
                        "Gemma describe: %d/%d success, cost=$%.4f, "
                        "latency=%.1fs (mode=%s)",
                        _gemma_tel.successful_calls,
                        _gemma_tel.total_calls,
                        _gemma_tel.total_cost_usd,
                        _gemma_total_ms / 1000,
                        gemma_describe_service.mode,
                    )
        except ImportError:
            logger.debug("Gemma describe service not available")
        except Exception as e:
            logger.warning("Gemma describe stage failed: %s", e)

        # ── Create VLM service (shared: Stage 2 + page quality) ────
        vlm_service = None
        _vlm_tel = None
        _cost_db_ctx_mgr = None
        try:
            from app.services.premium_vlm import PremiumVLMService, VlmTelemetry
            vlm_service = PremiumVLMService()
            _vlm_tel = VlmTelemetry()
            vlm_service.set_telemetry(_vlm_tel)
            # Wire cost tracking so Anthropic token usage is persisted
            if vlm_service.is_available:
                try:
                    from app.core.database import get_db_session
                    _cost_db_ctx_mgr = get_db_session()
                    if cost_db_ctx_holder is not None:
                        cost_db_ctx_holder["ctx"] = _cost_db_ctx_mgr
                    _cost_db = _cost_db_ctx_mgr.__enter__()
                    vlm_service.set_cost_tracking(
                        db=_cost_db,
                        call_context="premium_defect",
                    )
                except Exception:
                    _cost_db_ctx_mgr = None
                    logger.debug("VLM cost tracking not available", exc_info=True)
        except ImportError:
            logger.debug("VLM service not available")

        # ── Pipeline warnings (initialized early so budget check can append) ──
        _warnings: List[str] = []

        # ── VLM budget check ──────────────────────────────────────
        _vlm_budget_ok = True
        try:
            from app.services.vlm_cost_tracker import vlm_cost_tracker
            from app.core.database import get_db_session
            with get_db_session() as _budget_db:
                _vlm_budget_ok, _spent, _limit = vlm_cost_tracker.check_budget(
                    _budget_db,
                )
            if not _vlm_budget_ok:
                _warnings.append(
                    f"VLM daily budget exhausted (${_spent:.2f}/${_limit:.2f}). "
                    "Grade computed without VLM verification."
                )
                logger.warning(
                    "VLM budget exceeded: $%.2f/$%.2f — skipping VLM stage",
                    _spent, _limit,
                )
        except Exception as e:
            logger.debug("VLM budget check skipped: %s", e)

        # ── Stage 2: VLM verification + discovery ──────────────────
        vlm_assessment = None
        if vlm_service is not None and vlm_service.is_available and _vlm_budget_ok:
            try:
                # VLM modifies detections in-place with vlm_* fields
                _, holistic = await vlm_service.run_stage3(
                    images=view_images,
                    all_detections=all_detections_raw,
                    views_analyzed=len(view_evidences),
                )
                if holistic is not None:
                    vlm_assessment = VLMAssessment(
                        overall_impression=holistic.overall_impression,
                        grade_modifier=holistic.grade_modifier,
                        missed_defects=holistic.missed_defects,
                        grade_confidence=holistic.grade_confidence,
                        advisory_provenance="holistic_vlm_advisory",
                        missed_defect_hints=holistic.missed_defects,
                    )
            except Exception as e:
                logger.warning("Stage 2 VLM failed: %s", e)

        # ── Persist ChallengerRecords for VLM-enriched detections ───
        # Run after all VLM enrichment (stage 2 + Gemma) so a single
        # ChallengerRecord captures the combined verdict for each detection.
        for _d in all_detections_raw:
            if _d.get("vlm_severity") or _d.get("vlm_confidence_adjustment"):
                self._persist_challenger_from_detection(
                    _job_id, _d, "vlm_verify"
                )
            if _d.get("gemma_description") or _d.get("gemma_severity") is not None:
                self._persist_challenger_from_detection(
                    _job_id, _d, "gemma_describe"
                )

        # ── Page quality assessment (centerfold) ──────────────────
        page_quality = None
        centerfold_img = view_images.get(ViewSlot.CENTERFOLD.value)
        if centerfold_img is not None:
            # Primary: VLM assessment
            if vlm_service is not None and vlm_service.is_available:
                try:
                    page_quality = await vlm_service.assess_page_quality(
                        centerfold_img,
                    )
                except Exception as e:
                    logger.warning("VLM page quality failed: %s", e)
            # Fallback: color histogram heuristic
            if page_quality is None:
                page_quality = heuristic_page_quality(centerfold_img)
                logger.info("Heuristic page quality: %s", page_quality)

        # ── Stage 3: Clean cover diff (front_flat only) ────────────
        diff_detections: List[Dict[str, Any]] = []
        if front_flat_path:
            diff_detections = await self._run_clean_cover_diff(
                comic_id,
                session,
                front_flat_path,
                view_slot=ViewSlot.FRONT_FLAT,
            )
            front_flat_img = view_images.get(ViewSlot.FRONT_FLAT.value)
            if front_flat_img is not None:
                diff_detections = _prepare_clean_diff_detections_for_fusion(
                    diff_detections,
                    view_slot=ViewSlot.FRONT_FLAT,
                    img_w=front_flat_img.size[0],
                    img_h=front_flat_img.size[1],
                )

        # ── Three-way fusion ───────────────────────────────────────
        try:
            from app.services.detection_fusion import ThreeWayFusion
            fusion = ThreeWayFusion()
            fused_detections = fusion.fuse(
                yolo_vlm_detections=all_detections_raw,
                diff_detections=diff_detections,
                yolo_bbox_fmt="xywh",
                diff_bbox_fmt="xyxy",
            )
        except ImportError:
            logger.warning("detection_fusion not available, using raw detections")
            fused_detections = all_detections_raw
        except Exception as e:
            logger.warning("Fusion failed, using raw detections: %s", e)
            fused_detections = all_detections_raw

        # ── Stage 4: Depth-based severity from angled images ────────
        # For each defect on a flat view, compare with the corresponding
        # angled view to assess physical depth and assign calibrated severity.
        _angled_map = {
            "front_flat": ViewSlot.FRONT_ANGLED.value,
            "back_flat": ViewSlot.BACK_ANGLED.value,
        }
        if vlm_service is not None and vlm_service.is_available and _vlm_budget_ok:
            depth_tasks = []
            for d in fused_detections:
                flat_view = d.get("view", "front_flat")
                angled_key = _angled_map.get(flat_view)
                flat_img = view_images.get(flat_view)
                angled_img = view_images.get(angled_key) if angled_key else None
                if flat_img is not None and angled_img is not None:
                    depth_tasks.append((d, flat_img, angled_img))

            if depth_tasks:
                logger.info(
                    "Stage 4 depth severity: %d defects with angled views",
                    len(depth_tasks),
                )
                _depth_sem = asyncio.Semaphore(4)

                async def _depth_one(det, flat_img, angled_img):
                    async with _depth_sem:
                        img_w = det.get("img_w", flat_img.size[0])
                        img_h = det.get("img_h", flat_img.size[1])
                        return det, await vlm_service.assess_depth_severity(
                            flat_img, angled_img, det, img_w, img_h,
                        )

                depth_results = await asyncio.gather(
                    *[_depth_one(d, f, a) for d, f, a in depth_tasks],
                    return_exceptions=True,
                )
                for result in depth_results:
                    if isinstance(result, Exception):
                        logger.warning("Depth severity failed: %s", result)
                        continue
                    det, depth = result
                    if depth is not None:
                        depth_confidence = depth.get("confidence", 0.0)
                        if depth_confidence >= 0.35 and depth.get("severity"):
                            det["vlm_severity"] = depth["severity"]
                        det["depth_assessment"] = depth.get("depth_assessment")
                        det["pressing_difficulty"] = depth.get("pressing_difficulty")
                        if depth.get("color_break"):
                            det["color_break"] = True
                        if "pressable" in depth:
                            det["vlm_pressable"] = depth["pressable"]
                        det["depth_confidence"] = depth_confidence
                        det["vlm_description"] = depth.get("description", "")

        # ── Build DefectEvidence from fused results ────────────────
        all_defects: List[DefectEvidence] = []
        _family_result_ids: List[str] = []
        for d in fused_detections:
            view_name = d.get("view", "front_flat")
            try:
                view_slot = ViewSlot(view_name)
            except ValueError:
                view_slot = ViewSlot.FRONT_FLAT

            img_w = d.get("img_w", 1200)
            img_h = d.get("img_h", 1800)

            evidence = build_defect_evidence(d, view_slot, img_w, img_h)

            # Attach consensus metadata
            evidence.consensus_sources = d.get("consensus_sources", [])
            evidence.consensus_count = d.get("consensus_count", 0)
            evidence.diff_stats = d.get("diff_stats")

            # ── Persist FamilyResult immediately after evidence is built ──
            _frid = self._persist_family_result(
                job_id=_job_id,
                detection=d,
                evidence=evidence,
            )
            _family_result_ids.append(_frid)

            all_defects.append(evidence)

        # Populate per-view defect lists in view_evidences
        for ve in view_evidences:
            ve.defects = [
                d for d in all_defects if d.view == ve.view
            ]

        # ── Cross-view deduplication ───────────────────────────────
        all_defects = deduplicate_cross_view(all_defects)

        # Filter to non-duplicate defects for grading
        active_defects = [d for d in all_defects if not d.is_duplicate]

        # ── Pressing analysis ──────────────────────────────────────
        pressing = score_pressing_likelihood(active_defects)

        # ── Grade computation (CIL) ───────────────────────────────
        view_dims: Dict[str, Tuple[int, int]] = {}
        for ve in view_evidences:
            if ve.image_width and ve.image_height:
                view_key = str(getattr(ve.view, "value", ve.view))
                view_dims[view_key] = (ve.image_width, ve.image_height)
        grade_result = self._compute_grades(
            active_defects,
            page_quality=page_quality,
            view_dims=view_dims,
        )
        current_grade = grade_result.current_grade_str
        potential_grade = grade_result.potential_grade_str
        dimension_scores = grade_result.dimension_scores
        grade_confidence = grade_result.confidence_score

        # Holistic VLM is advisory by default; direct grade mutation must be
        # explicitly enabled for controlled experiments.
        if vlm_assessment is not None and ENABLE_HOLISTIC_GRADE_ADJUSTMENT:
            current_grade, potential_grade, grade_confidence = (
                _apply_holistic_grade_experiment(
                    current_grade=current_grade,
                    potential_grade=potential_grade,
                    grade_confidence=grade_confidence,
                    vlm_assessment=vlm_assessment,
                )
            )

        # ── ROI enrichment for pressing analysis ─────────────────
        await self._enrich_pressing_with_roi(
            pressing, current_grade, potential_grade, comic_id,
        )

        # ── Bouncer health metrics ────────────────────────────────
        bouncer_health = self._compute_bouncer_health(all_detections_raw)

        # Feed dashboard metrics accumulator (enhanced telemetry)
        _any_budget_expanded = False
        try:
            from app.core.telemetry import telemetry as _tel
            # Extract enhanced fields from bouncer counters
            _all_preds_per_crop: List[int] = []
            _budget_reason_str = "default"
            _seen_cids: set = set()
            for d in all_detections_raw:
                _bc = d.get("_bouncer_counters")
                if _bc is None:
                    continue
                _bcid = id(_bc)
                if _bcid in _seen_cids:
                    continue
                _seen_cids.add(_bcid)
                _all_preds_per_crop.extend(_bc.get("preds_per_crop", []))
                if _bc.get("budget_expanded", False):
                    _any_budget_expanded = True
                    _budget_reason_str = _bc.get("budget_reason", "expanded")

            # Read VLM telemetry (one source of truth)
            _vlm_calls = _vlm_tel.call_count if _vlm_tel else 0
            _vlm_escalated = _vlm_tel.escalated_count if _vlm_tel else 0
            _vlm_total_ms = _vlm_tel.total_ms if _vlm_tel else 0.0
            _total_output = (bouncer_health.m2f_kept
                             + bouncer_health.critical_overrides
                             + bouncer_health.passthrough_count)
            _vlm_pct = (_vlm_escalated / max(_total_output, 1)) * 100

            _tel.log_bouncer_stats(
                comic_id=comic_id,
                m2f_selected=bouncer_health.m2f_selected,
                m2f_kept=bouncer_health.m2f_kept,
                m2f_rejected=bouncer_health.m2f_rejected,
                m2f_no_detect=bouncer_health.m2f_no_detect,
                critical_overrides=bouncer_health.critical_overrides,
                passthrough_count=bouncer_health.passthrough_count,
                # Enhanced telemetry
                preds_per_crop=_all_preds_per_crop,
                budget_expanded=_any_budget_expanded,
                budget_reason=_budget_reason_str,
                vlm_escalated=_vlm_escalated,
                vlm_pct=_vlm_pct,
                yolo_ms=_yolo_total_ms,
                m2f_ms=_m2f_total_ms,
                vlm_ms=_vlm_total_ms,
                vlm_call_count=_vlm_calls,
            )
        except Exception:
            pass

        # ── MetricsCollector: per-job rich metrics ────────────────
        try:
            from app.core.telemetry import telemetry as _tel2
            # rois_by_view: YOLO proposal count per view
            _rois_by_view: dict = {}
            for _d in all_detections_raw:
                _v = _d.get("view", "front_flat")
                _rois_by_view[_v] = _rois_by_view.get(_v, 0) + 1

            # class_survival: {class_name: (kept_count, total_proposals)}
            # total_proposals = YOLO proposals for that class
            # kept_count = final DefectEvidence objects for that class
            _class_proposals: dict = {}
            for _d in all_detections_raw:
                _cls = _d.get("class_name") or f"class_{_d.get('class_id', 0)}"
                _class_proposals[_cls] = _class_proposals.get(_cls, 0) + 1
            _class_kept: dict = {}
            for _ev in all_defects:
                _cls = _ev.defect_type
                _class_kept[_cls] = _class_kept.get(_cls, 0) + 1
            _class_survival: dict = {
                _cls: (_class_kept.get(_cls, 0), _total)
                for _cls, _total in _class_proposals.items()
            }

            _tel2.log_job_metrics(
                job_id=_job_id,
                defects=all_defects,
                class_survival=_class_survival,
                rois_by_view=_rois_by_view,
                total_yolo_proposals=(
                    bouncer_health.m2f_selected + bouncer_health.passthrough_count
                ),
                m2f_kept=bouncer_health.m2f_kept,
                m2f_rejected=bouncer_health.m2f_rejected,
                critical_overrides=bouncer_health.critical_overrides,
                passthrough_count=bouncer_health.passthrough_count,
                yolo_ms=_yolo_total_ms,
                m2f_ms=_m2f_total_ms,
                vlm_ms=_vlm_tel.total_ms if _vlm_tel else 0.0,
                total_ms=round((time.time() - t0) * 1000, 1),
                vlm_cost_usd=0.0,
                vlm_call_count=_vlm_tel.call_count if _vlm_tel else 0,
            )
        except Exception:
            pass

        # ── Collect pipeline warnings (VLM circuit breaker) ────────
        if _vlm_tel and _vlm_tel.capped:
            if _vlm_tel.cap_reason == "call_count":
                _warnings.append(
                    "VLM analysis was limited due to high defect count. "
                    "Consider uploading additional photo angles for a more "
                    "complete assessment."
                )
            elif _vlm_tel.cap_reason == "latency_budget":
                _warnings.append(
                    "VLM analysis was limited due to processing time. "
                    "Some defects may not have received full AI verification."
                )
            logger.warning(
                "VLM circuit breaker tripped: reason=%s calls=%d ms=%.0f",
                _vlm_tel.cap_reason, _vlm_tel.call_count, _vlm_tel.total_ms,
            )

        _pipeline_ms = round((time.time() - t0) * 1000, 1)

        # ── Model versioning ─────────────────────────────────────
        try:
            from app.core.config import settings as _app_settings
            _yolo_path = _app_settings.YOLO_MODEL_PATH
            _m2f_dir = _app_settings.M2F_MODEL_DIR
            _role_policy = getattr(
                _app_settings,
                "PREMIUM_MODEL_ROLE_POLICY_VERSION",
                CURRENT_MODEL_ROLE_POLICY_VERSION,
            )
            _proposal_detectors = getattr(
                _app_settings,
                "PREMIUM_PROPOSAL_DETECTORS",
                DEFAULT_PROPOSAL_DETECTORS,
            )
            _enhancer_provider = getattr(
                _app_settings,
                "PREMIUM_PROPOSAL_ENHANCER_PROVIDER",
                DEFAULT_PROPOSAL_ENHANCER_PROVIDER,
            )
            _enhancer_model = getattr(
                _app_settings,
                "PREMIUM_PROPOSAL_ENHANCER_MODEL",
                DEFAULT_PROPOSAL_ENHANCER_MODEL,
            )
            _judge_provider = getattr(
                _app_settings,
                "PREMIUM_VLM_JUDGE_PROVIDER",
                DEFAULT_VLM_JUDGE_PROVIDER,
            )
            _judge_model = getattr(
                _app_settings,
                "PREMIUM_VLM_JUDGE_MODEL",
                DEFAULT_VLM_JUDGE_MODEL,
            )
            _dino_model = getattr(
                _app_settings,
                "DINO_REFERENCE_MODEL_ID",
                DEFAULT_DINO_REFERENCE_MODEL,
            )
            _dino_enabled = getattr(
                _app_settings,
                "DINO_REFERENCE_ANOMALY_ENABLED",
                False,
            )
        except Exception:
            _yolo_path = ""
            _m2f_dir = ""
            _role_policy = CURRENT_MODEL_ROLE_POLICY_VERSION
            _proposal_detectors = DEFAULT_PROPOSAL_DETECTORS
            _enhancer_provider = DEFAULT_PROPOSAL_ENHANCER_PROVIDER
            _enhancer_model = DEFAULT_PROPOSAL_ENHANCER_MODEL
            _judge_provider = DEFAULT_VLM_JUDGE_PROVIDER
            _judge_model = DEFAULT_VLM_JUDGE_MODEL
            _dino_model = DEFAULT_DINO_REFERENCE_MODEL
            _dino_enabled = False

        _model_versions = {
            "yolo_sha256": _file_sha256(_yolo_path) if _yolo_path else "UNAVAILABLE",
            "m2f_sha256": _file_sha256(
                str(Path(_m2f_dir) / "model.safetensors")
            ) if _m2f_dir else "UNAVAILABLE",
            "model_role_policy": _role_policy,
            "proposal_detectors": _proposal_detectors,
            "proposal_enhancer_provider": _enhancer_provider,
            "proposal_enhancer_model": _enhancer_model,
            "vlm_judge_provider": _judge_provider,
            "vlm_judge_model": _judge_model,
            "vlm_model": _judge_model,
            "acquisition_target_families": DEFAULT_ACQUISITION_TARGET_FAMILIES,
            "vlm_taxonomy_policy": DEFAULT_VLM_TAXONOMY_POLICY,
            "dino_reference_model": _dino_model,
            "dino_reference_enabled": str(bool(_dino_enabled)).lower(),
        }

        _telemetry_snapshot = {
            "vlm_calls": _vlm_tel.call_count if _vlm_tel else 0,
            "vlm_ms": round(_vlm_tel.total_ms, 1) if _vlm_tel else 0.0,
            "budget_expanded": _any_budget_expanded,
            "capped": _vlm_tel.capped if _vlm_tel else False,
            "cap_reason": _vlm_tel.cap_reason if _vlm_tel else None,
            "pipeline_ms": _pipeline_ms,
            "dino_reference_proposals": _dino_proposal_total,
            "dino_reference_ms": round(_dino_total_ms, 1),
            "dino_reference_statuses": _dino_statuses,
        }

        result = PremiumGradeResult(
            comic_id=comic_id,
            identity=ComicIssueIdentity(**session["identity"]) if session.get("identity") else None,
            slab_metadata=self._session_slab_metadata(session),
            intake_evidence_by_view=self._session_intake_evidence_by_view(session),
            metadata_edits=self._session_metadata_edits(session),
            cover_identity_evidence=self._session_cover_identity_evidence(session),
            identity_match_verdict=self._session_identity_match_verdict(session),
            current_grade=current_grade,
            potential_grade=potential_grade,
            grade_confidence=grade_confidence,
            page_quality=page_quality,
            dimension_scores=dimension_scores,
            views=view_evidences,
            defects=all_defects,
            pressing=pressing,
            vlm_assessment=vlm_assessment,
            bouncer_health=bouncer_health,
            warnings=_warnings,
            pipeline_ms=_pipeline_ms,
            views_processed=len(view_evidences),
            model_versions=_model_versions,
            policy_version=CURRENT_POLICY_VERSION,
            telemetry_snapshot=_telemetry_snapshot,
        )

        # ── Persist DecisionRecord (the canonical grade decision) ────
        self._persist_decision(
            job_id=_job_id,
            family_result_ids=_family_result_ids,
            result=result,
        )

        # ── Evidence bundle sampling ─────────────────────────────
        bundle_path = self._maybe_persist_evidence_bundle(
            comic_id, result, all_detections_raw, view_images,
        )
        if bundle_path:
            result.evidence_bundle_path = bundle_path

        # ── Clean up VLM cost-tracking DB session ──────────────────
        if _cost_db_ctx_mgr is not None:
            try:
                _cost_db_ctx_mgr.__exit__(None, None, None)
                if cost_db_ctx_holder is not None:
                    cost_db_ctx_holder["ctx"] = None
            except Exception:
                logger.debug("VLM cost DB session cleanup failed", exc_info=True)

        return result

    # ------------------------------------------------------------------
    # Health metrics + evidence sampling
    # ------------------------------------------------------------------

    def _compute_bouncer_health(
        self,
        all_detections: List[Dict[str, Any]],
    ) -> BouncerHealthMetrics:
        """Aggregate per-detection bouncer counters into job-level health metrics.

        The _bouncer_counters dict is attached to each detection by
        _run_premium_refinement(). We deduplicate by taking the union
        of counters from distinct view invocations.
        """
        # Collect unique counter sets (one per view invocation)
        seen_counter_ids: set = set()
        totals: Dict[str, int] = {
            "selected": 0,
            "m2f_kept": 0,
            "m2f_quality_reject": 0,
            "m2f_no_detect": 0,
            "critical_override": 0,
            "passthrough": 0,
        }

        for d in all_detections:
            counters = d.get("_bouncer_counters")
            if counters is None:
                continue
            cid = id(counters)
            if cid in seen_counter_ids:
                continue
            seen_counter_ids.add(cid)
            for key in totals:
                totals[key] += counters.get(key, 0)

        selected = totals["selected"]
        kept = totals["m2f_kept"]
        rejected = totals["m2f_quality_reject"] + totals["m2f_no_detect"]
        overrides = totals["critical_override"]

        kept_plus_overrides = kept + overrides
        rejection_rate = rejected / max(selected, 1)
        override_share = overrides / max(kept_plus_overrides, 1)
        alarm = override_share > OVERRIDE_SHARE_SLO_THRESHOLD

        if alarm:
            logger.warning(
                "BOUNCER HEALTH ALARM: override_share=%.1f%% > SLO %.0f%% "
                "(selected=%d kept=%d overrides=%d rejected=%d)",
                override_share * 100,
                OVERRIDE_SHARE_SLO_THRESHOLD * 100,
                selected, kept, overrides, rejected,
            )

        return BouncerHealthMetrics(
            m2f_selected=selected,
            m2f_kept=kept,
            m2f_rejected=rejected,
            m2f_no_detect=totals["m2f_no_detect"],
            critical_overrides=overrides,
            passthrough_count=totals["passthrough"],
            rejection_rate=round(rejection_rate, 3),
            override_share=round(override_share, 3),
            override_share_alarm=alarm,
        )

    def _maybe_persist_evidence_bundle(
        self,
        comic_id: str,
        result: PremiumGradeResult,
        all_detections: List[Dict[str, Any]],
        view_images: Dict[str, Any],
    ) -> Optional[str]:
        """Persist an evidence bundle for 1-out-of-N jobs.

        Saved bundle contains:
        - result.json: full PremiumGradeResult (minus base64 images)
        - detections.json: raw detection dicts with bouncer metadata
        - <view>_input.jpg: input images for each view

        Returns the bundle directory path, or None if not sampled.
        """
        if EVIDENCE_BUNDLE_SAMPLE_RATE <= 0:
            return None

        # Simple counter-based sampling (no global state needed —
        # hash comic_id to get deterministic sampling)
        sample_hash = int(hashlib.md5(comic_id.encode()).hexdigest(), 16)
        if sample_hash % EVIDENCE_BUNDLE_SAMPLE_RATE != 0:
            return None

        try:
            import json

            bundle_dir = Path(EVIDENCE_BUNDLE_DIR) / f"{comic_id}_{int(time.time())}"
            bundle_dir.mkdir(parents=True, exist_ok=True)

            # 1. Result JSON (strip evidence images to save space)
            result_dict = result.model_dump(mode="json")
            for defect in result_dict.get("defects", []):
                defect.pop("overlay_image_b64", None)
                defect.pop("masked_crop_b64", None)
            (bundle_dir / "result.json").write_text(
                json.dumps(result_dict, indent=2, default=str)
            )

            # 2. Raw detections with bouncer metadata
            safe_detections = []
            for d in all_detections:
                safe_d = {
                    k: v for k, v in d.items()
                    if k != "_evidence_packet" and not callable(v)
                }
                # Convert non-serializable values
                for k, v in safe_d.items():
                    if hasattr(v, "value"):  # enums
                        safe_d[k] = v.value
                safe_detections.append(safe_d)
            (bundle_dir / "detections.json").write_text(
                json.dumps(safe_detections, indent=2, default=str)
            )

            # 3. Input images
            for view_name, img in view_images.items():
                if isinstance(img, Image.Image):
                    img.save(
                        str(bundle_dir / f"{view_name}_input.jpg"),
                        quality=85,
                    )
                elif isinstance(img, (str, Path)):
                    import shutil
                    src = Path(img)
                    if src.exists():
                        shutil.copy2(src, bundle_dir / f"{view_name}_input.jpg")

            logger.info(
                "Evidence bundle saved: %s (%d detections, %d views)",
                bundle_dir, len(safe_detections), len(view_images),
            )
            return str(bundle_dir)

        except Exception as e:
            logger.warning("Failed to persist evidence bundle: %s", e)
            return None

    async def _run_clean_cover_diff(
        self,
        comic_id: str,
        session: Dict[str, Any],
        scan_path: str,
        view_slot: ViewSlot | str = ViewSlot.FRONT_FLAT,
    ) -> List[Dict[str, Any]]:
        """Stage 3: Run clean cover diff on a flat cover scan.

        Looks up a same-side clean reference cover, then computes pixel-level
        differences to find defects missed by YOLO and VLM.

        Returns list of diff detections in V3 format, or empty list
        if no clean cover is available.
        """
        try:
            clean_path = await self._find_clean_reference_cover(
                comic_id,
                session,
                view_slot=view_slot,
            )

            if not clean_path:
                logger.info("No clean cover found, skipping Stage 3")
                _record_clean_reference_diff_status("missing_reference")
                return []

            from app.services.clean_cover_diff_service import CleanCoverDiffService
            diff_service = CleanCoverDiffService(
                gcd_service=self._get_gcd_service(),
            )

            # Run diff
            result = await diff_service.run_diff(
                scan_path=scan_path,
                clean_path=clean_path,
            )

            diff_defects = result.get("defects_scan") or result.get("defects_v3", [])
            slot_key = view_slot.value if isinstance(view_slot, ViewSlot) else str(view_slot)
            if session.get("clean_reference_source_by_view", {}).get(slot_key) == "stored_local_copy":
                for defect in diff_defects:
                    defect.setdefault("clean_reference_source", "stored_local_copy")
            logger.info(
                "Stage 3 diff: %d defects found (mean DE=%.1f)",
                len(diff_defects),
                result.get("global_stats", {}).get(
                    "mean_delta_e_after_toning_norm", 0
                ),
            )
            _record_clean_reference_diff_status(
                "ok",
                proposal_count=len(diff_defects),
                clean_reference_path=str(clean_path),
                clean_reference_source=session.get(
                    "clean_reference_source_by_view", {}
                ).get(slot_key),
            )
            return diff_defects

        except ImportError as exc:
            _record_clean_reference_diff_status(
                "dependency_error",
                error_type=type(exc).__name__,
                message=str(exc),
            )
            logger.debug("clean_cover_diff_service not available, skipping Stage 3")
            return []
        except Exception as e:
            _record_clean_reference_diff_status(
                "stage_error",
                error_type=type(e).__name__,
                message=str(e),
            )
            logger.warning("Stage 3 clean diff failed: %s", e)
            return []

    async def _run_dino_reference_proposals(
        self,
        comic_id: str,
        session: Dict[str, Any],
        scan_path: str,
        img_w: int,
        img_h: int,
        view_slot: ViewSlot | str = ViewSlot.FRONT_FLAT,
    ) -> List[Dict[str, Any]]:
        """Run DINOv3 clean-reference anomaly proposals for a flat cover scan.

        Raw DINO regions are proposal-only. They enter the scout/proposal pool
        with provenance and must be verified downstream before they can become
        grade-impacting evidence.
        """
        try:
            from app.services.dino_reference_anomaly import get_dino_reference_anomaly_service

            dino_service = get_dino_reference_anomaly_service()
            if not dino_service.is_enabled:
                _record_dino_reference_status("disabled")
                return []

            clean_path = await self._find_clean_reference_cover(
                comic_id,
                session,
                view_slot=view_slot,
            )
            if not clean_path:
                logger.info("DINO reference proposals skipped: no validated clean reference")
                _record_dino_reference_status("missing_reference")
                return []

            result = await dino_service.propose(scan_path, clean_path)
            result_metadata = dict(result.metadata or {})
            tile_heat_map = result_metadata.pop("dino_tile_heat_map", [])
            if not isinstance(tile_heat_map, list):
                tile_heat_map = []
            if tile_heat_map:
                _record_dino_reference_tile_heat(view_slot, tile_heat_map)
            _record_dino_reference_status(
                result.status,
                proposal_count=result.proposal_count,
                message=result.message,
                metadata=result_metadata or None,
                dino_tile_heat_count=len(tile_heat_map) if tile_heat_map else None,
            )
            if result.status != "ok":
                logger.warning(
                    "DINO reference proposals skipped: status=%s message=%s",
                    result.status,
                    result.message,
                )
                return []

            detections = result.detections(img_w, img_h)
            logger.info(
                "DINO reference proposals: %d regions from %s",
                len(detections),
                result.model_id,
            )
            return detections
        except Exception as e:
            _record_dino_reference_status("model_error", message=str(e))
            logger.warning("DINO reference proposal stage failed: %s", e)
            return []

    def _stored_reference_fast_path(
        self,
        session: Dict[str, Any],
        side: str,
    ) -> Optional[str]:
        """Consult the D3 session-scoped matched reference, never raising.

        WO-2026-07-10-F: uses ONLY session["matched_reference"] — set by
        _maybe_validate_clean_cover_identity when a stored/fetched
        CoverBrowser variant is confirmed same_issue at/above the
        confidence floor for THIS session's photos. Never a store-wide
        lookup by gcd_issue_id alone: a reference file that mismatched a
        *different* session's photos may be a legitimate variant cover,
        correct for this one, so per-entry rejection isn't tracked in the
        store — only per-session matches are. Any failure (malformed
        session state, or a matched path that no longer exists on disk)
        degrades to None so the caller falls straight through to the
        existing resolution chain unchanged.
        """
        try:
            matched = session.get("matched_reference")
            if not isinstance(matched, dict) or matched.get("side") != side:
                return None
            stored = matched.get("path")
            if not stored:
                return None
            exists = Path(stored).exists()
        except Exception:
            logger.warning(
                "Matched reference lookup failed for side=%s; falling back to "
                "existing clean-reference resolution",
                side, exc_info=True,
            )
            return None
        if not exists:
            logger.warning(
                "Matched reference path missing on disk for side=%s (%s); "
                "falling back to existing clean-reference resolution",
                side, stored,
            )
            return None
        return stored

    async def _find_clean_reference_cover(
        self,
        comic_id: str,
        session: Dict[str, Any],
        view_slot: ViewSlot | str = ViewSlot.FRONT_FLAT,
    ) -> Optional[str]:
        """Find a validated same-side clean-reference cover for reference stages."""
        side = _reference_side_for_slot(view_slot)
        slot_key = view_slot.value if isinstance(view_slot, ViewSlot) else str(view_slot)

        # WO-2026-07-09-E / WO-2026-07-10-F: consult the D3 session-scoped
        # matched reference first. Read-only fast path — never fetches or
        # writes the store, only identity validation (D3) does that.
        stored_path = self._stored_reference_fast_path(session, side)
        if stored_path:
            session.setdefault("clean_reference_source_by_view", {})[slot_key] = (
                "stored_local_copy"
            )
            return stored_path

        explicit_path = None
        reference_paths = (
            session.get("clean_reference_paths")
            or session.get("clean_reference_image_uris")
            or session.get("cleanReferenceImageUris")
        )
        if isinstance(reference_paths, dict):
            explicit_path = (
                reference_paths.get(view_slot.value if isinstance(view_slot, ViewSlot) else str(view_slot))
                or reference_paths.get(f"{side}_flat")
                or reference_paths.get(f"{side}_cover")
                or reference_paths.get(side)
            )

        if not explicit_path:
            side_specific_key = f"{side}_clean_reference_path"
            explicit_path = session.get(side_specific_key)
            if side == "front":
                explicit_path = explicit_path or session.get("clean_reference_path")

        if explicit_path and Path(explicit_path).exists():
            return str(explicit_path)

        from app.services.clean_cover_diff_service import CleanCoverDiffService

        # Get user-submitted/session identity for cover lookup. Filenames
        # are a dev/test convenience only; production identity travels with
        # the submission and is confirmed separately by GCD/reference checks.
        identity = session.get("identity") or {}
        series_name = identity.get("series_name") or session.get("series_name", "")
        issue_number = identity.get("issue_number") or session.get("issue_number", "")

        if not series_name or not issue_number:
            logger.info(
                "No series/issue metadata for %s, skipping clean reference lookup",
                comic_id,
            )
            return None

        diff_service = CleanCoverDiffService(
            gcd_service=self._get_gcd_service(),
        )
        return await diff_service.find_clean_cover(
            series_name=series_name,
            issue_number=issue_number,
            publisher=identity.get("publisher") or session.get("publisher", ""),
            year=identity.get("year") or session.get("year", 0),
            side=side,
        )

    def _get_gcd_service(self):
        """Get GCD service instance (lazy, returns None if unavailable)."""
        try:
            from app.services.gcd_local import get_gcd_service
            return get_gcd_service()
        except Exception:
            return None

    async def _run_yolo_proposals(
        self, image_path: str
    ) -> List[Dict[str, Any]]:
        """Stage 1: Run YOLO26s + SAHI for proposal generation.

        This reuses the existing SAHIDetector but does NOT import
        or modify any training scripts.
        """
        detections = []

        try:
            from app.services.sahi_inference import SAHIDetector, SAHIConfig

            # Model path from centralized config (auto-discovers trained models)
            from app.core.config import settings
            model_path = Path(settings.YOLO_MODEL_PATH)
            if not model_path.exists():
                logger.warning(
                    "YOLO model not found at %s, returning empty", model_path
                )
                return []
            logger.info("Using YOLO model: %s", model_path)

            config = SAHIConfig(
                slice_height=512,
                slice_width=512,
                overlap_height_ratio=0.2,
                overlap_width_ratio=0.2,
                confidence_threshold=0.20,  # Low threshold for high recall
            )

            # Let model provide its own class names (8 trained classes);
            # YOLO_CLASS_NAMES (16) is the full taxonomy used elsewhere.
            detector = SAHIDetector(
                model_path=str(model_path),
                config=config,
            )

            result = await asyncio.to_thread(detector.predict, image_path)

            for det in result.detections:
                bbox_xyxy = [float(v) for v in det.bbox]
                detections.append({
                    "bbox": _sahi_xyxy_to_xywh(bbox_xyxy),
                    "bbox_source_format": "xyxy",
                    "bbox_original_xyxy": bbox_xyxy,
                    "confidence": det.confidence,
                    "class_id": det.class_id,
                    "class_name": det.class_name,
                })

        except ImportError:
            logger.warning("SAHI not available, skipping YOLO proposals")
        except Exception as e:
            logger.error("YOLO proposal stage failed: %s", e)

        # ── Specialist augmentation ──────────────────────────────────
        # Run per-class specialist YOLO models for classes where they exist.
        # Specialist proposals are appended to (not replacing) main YOLO proposals;
        # the downstream confidence-ranked top-K selection handles deduplication.
        # NOTE (2026-05-12): the inline mAP figures below are each
        # specialist's TRAINING-TIME score against its own internal val
        # split (context-region box convention). They are NOT comparable
        # to the locked eval_set_v2.json convention. See
        # evals/v4_baseline/corner_wear/README.md for the v2-eval
        # equivalent and dev/eval_framework.md for the convention
        # (e.g. corner_wear v4 on v2-eval = 0.0341, not 0.837).
        from app.core.config import settings as _s
        _specialists = [
            (_s.CORNER_WEAR_SPECIALIST_PATH,     1, "corner_wear"),     # specialist-internal val v4 mAP50=0.837
            (_s.CREASE_BEND_SPECIALIST_PATH,     2, "crease_bend"),     # specialist-internal val v3 mAP50=0.279
            (_s.TEAR_CHIP_SPECIALIST_PATH,       3, "tear_chip"),       # specialist-internal val v3 mAP50=0.263
            (_s.WRITING_MARKING_SPECIALIST_PATH, 7, "writing_marking"), # specialist-internal val v3 mAP50=0.575
            (_s.SPINE_TICK_SPECIALIST_PATH,      0, "spine_stress"),    # specialist-internal val v4 mAP50=0.360 (spine_tick→spine_stress)
            (_s.SPINE_STRESS_SPECIALIST_PATH,    0, "spine_stress"),    # specialist-internal val v1 mAP50=0.346
        ]
        for _sp_path, _cls_id, _cls_name in _specialists:
            if _sp_path:
                specialist_dets = await self._run_specialist_proposals(
                    image_path, _sp_path, _cls_id, _cls_name
                )
                detections.extend(specialist_dets)

        return detections

    async def _run_specialist_proposals(
        self,
        image_path: str,
        specialist_path: str,
        target_class_id: int,
        target_class_name: str,
    ) -> "List[Dict[str, Any]]":
        """Run a single-class specialist YOLO and remap output to the 16-class taxonomy.

        The specialist model is a YOLO checkpoint trained on one class only.
        Its output class_id (always 0) is remapped to target_class_id so the
        rest of the pipeline treats these proposals identically to main-YOLO proposals.
        """
        from pathlib import Path as _Path

        sp_path = _Path(specialist_path)
        if not sp_path.exists():
            logger.warning(
                "Specialist model for %s not found at %s, skipping",
                target_class_name,
                sp_path,
            )
            return []

        try:
            from app.services.sahi_inference import SAHIDetector, SAHIConfig

            config = SAHIConfig(
                slice_height=512,
                slice_width=512,
                overlap_height_ratio=0.2,
                overlap_width_ratio=0.2,
                confidence_threshold=0.20,
            )
            detector = SAHIDetector(model_path=str(sp_path), config=config)
            result = await asyncio.to_thread(detector.predict, image_path)

            dets = []
            for det in result.detections:
                bbox_xyxy = [float(v) for v in det.bbox]
                dets.append({
                    "bbox": _sahi_xyxy_to_xywh(bbox_xyxy),
                    "bbox_source_format": "xyxy",
                    "bbox_original_xyxy": bbox_xyxy,
                    "confidence": det.confidence,
                    "class_id": target_class_id,
                    "class_name": target_class_name,
                    "specialist_source": f"{target_class_name}_v3",
                })
            if dets:
                logger.info(
                    "Specialist %s: %d proposals from %s",
                    target_class_name,
                    len(dets),
                    sp_path.name,
                )
            return dets

        except Exception as e:
            logger.error(
                "Specialist proposal stage failed for %s: %s", target_class_name, e
            )
            return []

    def _get_refiner(self):
        """Lazy-load bouncer backend.

        Current status: ROI classifier and M2F both evaluated but don't improve
        on YOLO-only mAP. Defaulting to passthrough (YOLO proposals used as-is).
        The classifier is available as infrastructure for future improvements.
        """
        if not hasattr(self, "_refiner"):
            self._refiner = None
        if self._refiner is None:
            # NOTE: ROI classifier eval showed reclassification hurts mAP
            # (0.252 → 0.130). Gate-only mode gives +0.3% (negligible).
            # M2F v7 produces mAP=0 (broken mask head).
            # Defaulting to passthrough until a better Stage 2 is available.
            logger.info("Bouncer: passthrough mode (YOLO proposals used as-is)")
        return self._refiner

    async def _run_premium_refinement(
        self,
        img: Image.Image,
        detections: List[Dict[str, Any]],
        view: ViewSlot,
        img_w: int,
        img_h: int,
        session_meta: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Stage 2: Mask2Former bouncer — adaptive-K → crop → M2F → quality gate.

        For each YOLO proposal:
          1. Select adaptive-K by confidence (always include spine/corner zones)
          2. Extract ROI crop
          3. Run M2F on crop → get mask + refined bbox
          4. Score mask quality
          5. Reject if quality < threshold (bouncer)
          6. Build evidence packet for survivors

        Falls back to passthrough if M2F model not available.
        """
        # Ablation: legacy mode skips M2F entirely
        if PIPELINE_MODE == "legacy":
            logger.info(
                "Legacy mode: %d YOLO detections for %s (M2F skipped)",
                len(detections), view.value,
            )
            return detections

        refiner = self._get_refiner()

        if refiner is None:
            logger.info(
                "Bouncer passthrough: %d YOLO detections for %s (M2F not loaded)",
                len(detections), view.value,
            )
            return detections

        if not detections:
            return detections

        from app.services.mask_quality import compute_mask_quality
        from app.services.evidence_builder import build_evidence_packet

        # Heuristics engine (lazy import — only loaded when enabled)
        heur_engine = None
        if HEURISTICS_MODE in ("log", "active"):
            try:
                from app.services.heuristics_engine import heuristics_engine
                heur_engine = heuristics_engine
                heur_engine.reset_stats()
            except ImportError:
                logger.warning("Heuristics engine import failed — running without")
                heur_engine = None

        # -- Step 1: Budget-based zone-aware class-balanced selection --
        # Split detections into critical vs non-critical pools.
        # Within each pool: score = YOLO_conf + zone_priority_bonus,
        # then select at-least-1-per-class before filling by score.
        critical_pool = []
        noncritical_pool = []

        for d in detections:
            class_name = d.get("class_name") or (
                YOLO_CLASS_NAMES[d.get("class_id", 0)]
                if 0 <= d.get("class_id", 0) < len(YOLO_CLASS_NAMES)
                else "unknown"
            )
            d["_class_name_resolved"] = class_name

            # Compute zone-boosted score for ranking
            bbox = d["bbox"]
            zones = classify_proximity_zones(bbox, img_w, img_h, view)
            zone_bonus = max(
                (ZONE_PRIORITY_BONUS.get(z, 0.0) for z in zones),
                default=0.0,
            )
            d["_selection_score"] = d.get("confidence", 0) + zone_bonus
            d["_zones"] = zones

            if class_name in CRITICAL_CLASSES:
                critical_pool.append(d)
            else:
                noncritical_pool.append(d)

        def _budget_select(pool, budget):
            """Select up to `budget` detections: 1-per-class first, then by score."""
            by_score = sorted(
                pool, key=lambda d: d["_selection_score"], reverse=True,
            )
            chosen = []
            classes_seen = set()

            # Pass 1: at least 1 per class (highest-score representative)
            for d in by_score:
                if len(chosen) >= budget:
                    break
                cls = d["_class_name_resolved"]
                if cls not in classes_seen:
                    chosen.append(d)
                    classes_seen.add(cls)

            # Pass 2: fill remaining budget by score
            chosen_ids = {id(d) for d in chosen}
            for d in by_score:
                if len(chosen) >= budget:
                    break
                if id(d) not in chosen_ids:
                    chosen.append(d)
                    chosen_ids.add(id(d))

            return chosen

        # Adaptive budget: expand K when detections are uncertain or risky
        crit_budget, noncrit_budget, budget_reason = _compute_adaptive_budget(
            detections, img_w, img_h, session_meta, view,
        )
        logger.info(
            "Adaptive budget [%s]: %d critical + %d noncritical (%s)",
            view.value, crit_budget, noncrit_budget, budget_reason,
        )

        critical_selected = _budget_select(critical_pool, crit_budget)
        noncritical_selected = _budget_select(
            noncritical_pool, noncrit_budget,
        )
        selected = critical_selected + noncritical_selected
        to_refine_ids = {id(d) for d in selected}
        passthrough_ids = {id(d) for d in detections} - to_refine_ids

        # Clean up temporary selection keys (don't leak into downstream dicts)
        for d in detections:
            d.pop("_selection_score", None)
            d.pop("_class_name_resolved", None)
            d.pop("_zones", None)

        # -- Steps 2-6: Crop → M2F → quality → filter → evidence --
        refined_results = []

        # Structured counters for precise telemetry
        counters = {
            "selected": len(selected),
            "passthrough": len(passthrough_ids),
            "m2f_no_detect": 0,
            "m2f_quality_reject": 0,
            "m2f_kept": 0,
            "critical_override": 0,
            # Enhanced telemetry fields
            "budget_reason": budget_reason,
            "budget_expanded": budget_reason != "default",
            "preds_per_crop": [],  # M2F predictions per crop
            # Heuristics counters
            "heur_accept": 0,
            "heur_escalate": 0,
            "heur_reject": 0,
        }

        mode = PIPELINE_MODE
        no_gate = mode == "bouncer_no_gate"

        for det in selected:
            bbox = det["bbox"]
            class_id = det.get("class_id", 0)
            expected_class = det.get("class_name") or (
                YOLO_CLASS_NAMES[class_id]
                if 0 <= class_id < len(YOLO_CLASS_NAMES)
                else f"class_{class_id}"
            )
            yolo_conf = det.get("confidence", 0)
            is_critical = expected_class in CRITICAL_CLASSES

            # Extract ROI crop (foxing audit: wider context for speckle patterns)
            crop_context = M2F_CROP_CONTEXT_RATIO
            if FOXING_AUDIT_MODE and expected_class == "foxing":
                crop_context = FOXING_CONTEXT_RATIO
            crop, adj_bbox = self.roi_extractor.extract_roi_crop(
                img, bbox, context_ratio=crop_context,
            )

            # Run M2F on crop (per-class confidence threshold)
            class_threshold = M2F_CLASS_CONFIDENCE.get(
                expected_class, M2F_DEFAULT_CROP_CONFIDENCE,
            )
            m2f_results = await asyncio.get_event_loop().run_in_executor(
                None, refiner.refine_crop, crop, expected_class, class_threshold,
            )
            counters["preds_per_crop"].append(len(m2f_results) if m2f_results else 0)

            if not m2f_results:
                # Critical-class override: high-conf critical class bypasses gate
                if is_critical and yolo_conf >= CRITICAL_CLASS_CONF_OVERRIDE:
                    enriched_crit = dict(det)
                    enriched_crit["source"] = "critical_override"
                    enriched_crit["priority"] = "medium"
                    enriched_crit["mask_quality_score"] = None
                    refined_results.append(enriched_crit)
                    counters["critical_override"] += 1
                    logger.debug(
                        "Critical-class override (no M2F): %s conf=%.2f",
                        expected_class, yolo_conf,
                    )
                elif no_gate:
                    enriched_ng = dict(det)
                    enriched_ng["source"] = "bouncer_no_gate"
                    enriched_ng["priority"] = "high"
                    refined_results.append(enriched_ng)
                    counters["m2f_no_detect"] += 1
                else:
                    counters["m2f_no_detect"] += 1
                    logger.debug(
                        "Bouncer rejected (no M2F detection): %s conf=%.2f",
                        expected_class, yolo_conf,
                    )
                continue

            # Best result: prefer matching class, else highest confidence
            best = None
            for r in m2f_results:
                if r.class_name == expected_class:
                    if best is None or r.confidence > best.confidence:
                        best = r
            if best is None:
                best = max(m2f_results, key=lambda r: r.confidence)

            # Compute quality gate score
            crop_w, crop_h = crop.size

            if best.mask_rle is not None:
                # M2F path: use mask quality scoring
                quality = compute_mask_quality(
                    best.mask_rle, crop_h, crop_w,
                    threshold=M2F_QUALITY_THRESHOLD,
                )
                gate_score = quality.composite_score
                gate_passes = quality.passes_threshold
            else:
                # Classifier path: use confidence as quality gate
                quality = compute_mask_quality(None, crop_h, crop_w)
                gate_score = best.confidence
                gate_passes = best.confidence >= class_threshold

            if not gate_passes and not no_gate:
                # Critical-class override: let through with "low mask confidence" tag
                if is_critical and yolo_conf >= CRITICAL_CLASS_CONF_OVERRIDE:
                    # Falls through to evidence building below with low quality
                    counters["critical_override"] += 1
                    logger.debug(
                        "Critical-class override (quality=%.3f): %s conf=%.2f",
                        gate_score, expected_class, yolo_conf,
                    )
                else:
                    counters["m2f_quality_reject"] += 1
                    logger.debug(
                        "Bouncer rejected (quality=%.3f < %.3f): %s",
                        gate_score, M2F_QUALITY_THRESHOLD, expected_class,
                    )
                    continue

            # -- Heuristics engine (optional) --
            heur_result = None
            if heur_engine is not None:
                heur_result = heur_engine.analyze(
                    crop=crop,
                    defect_class=expected_class,
                    mask_rle=best.mask_rle,
                    yolo_confidence=yolo_conf,
                    bbox_normalized_xyxy=_xywh_to_normalized_xyxy(
                        bbox, img_w, img_h,
                    ),
                )
                counters[f"heur_{heur_result.decision.value}"] += 1
                logger.info(
                    "HEURISTIC %s cls=%s decision=%s match=%.3f sev=%.3f [%s]",
                    view.value, expected_class, heur_result.decision.value,
                    heur_result.class_match_score, heur_result.severity_signal,
                    heur_result.reason,
                )

                # In "active" mode, heuristic rejection drops detections
                if HEURISTICS_MODE == "active" and heur_result.should_reject:
                    # Critical classes still get override protection
                    if is_critical and yolo_conf >= CRITICAL_CLASS_CONF_OVERRIDE:
                        counters["critical_override"] += 1
                        logger.debug(
                            "Heuristic reject overridden (critical): %s conf=%.2f",
                            expected_class, yolo_conf,
                        )
                    else:
                        counters["m2f_quality_reject"] += 1
                        logger.debug(
                            "Heuristic rejected: %s match=%.3f",
                            expected_class, heur_result.class_match_score,
                        )
                        continue

            # Build evidence packet
            zones = classify_proximity_zones(bbox, img_w, img_h, view)
            zone_names = [z.value for z in zones]

            evidence = build_evidence_packet(
                crop=crop,
                mask_rle=best.mask_rle,
                bbox_in_crop=best.bbox_in_crop,
                defect_type=best.class_name,
                confidence=yolo_conf,
                mask_quality_score=gate_score,
                mask_quality_area_pct=quality.area_pct,
                mask_quality_fill_ratio=quality.fill_ratio,
                mask_quality_num_components=quality.num_components,
                proximity_zones=zone_names,
                bbox_in_original=bbox,
                img_w=img_w,
                img_h=img_h,
            )

            # Enrich detection dict
            enriched = dict(det)
            enriched["mask_rle"] = best.mask_rle
            enriched["mask_quality_score"] = gate_score
            enriched["m2f_confidence"] = best.confidence
            enriched["m2f_class_name"] = best.class_name
            enriched["source"] = "classifier" if best.mask_rle is None else "bouncer"
            enriched["_evidence_packet"] = evidence

            # Attach heuristic results for downstream consumers
            if heur_result is not None:
                enriched["heuristic_decision"] = heur_result.decision.value
                enriched["heuristic_class_match"] = heur_result.class_match_score
                enriched["heuristic_severity"] = heur_result.severity_signal
                enriched["heuristic_features"] = heur_result.features

            # Priority: heuristics can escalate to VLM
            if heur_result is not None and HEURISTICS_MODE == "active":
                if heur_result.should_accept and quality.passes_threshold:
                    enriched["priority"] = "high"
                elif heur_result.decision.value == "escalate":
                    enriched["priority"] = "medium"  # routes to VLM
                else:
                    enriched["priority"] = "high"  # default for accept
            elif not quality.passes_threshold:
                enriched["low_mask_confidence"] = True
                enriched["priority"] = "medium"  # critical override path
            else:
                enriched["priority"] = "high"

            # Base64-encode evidence images for API response
            if INCLUDE_EVIDENCE_IMAGES:
                import base64
                import io

                evidence_images = {}
                for key, pil_img in [
                    ("overlay", evidence.overlay_image),
                    ("masked_crop", evidence.masked_crop),
                ]:
                    buf = io.BytesIO()
                    pil_img.save(buf, format="JPEG", quality=80)
                    evidence_images[key] = base64.b64encode(
                        buf.getvalue()
                    ).decode()
                enriched["evidence_images"] = evidence_images

            refined_results.append(enriched)
            counters["m2f_kept"] += 1

        # Add passthrough detections (not selected for refinement)
        # Tagged as low-priority for VLM routing (Option A)
        for det in detections:
            if id(det) in passthrough_ids:
                pt = dict(det)
                pt["priority"] = "low"
                pt["source"] = "passthrough"
                refined_results.append(pt)

        logger.info(
            "Bouncer %s [%s]: %d YOLO → %d selected → %d kept "
            "(%d no-detect, %d quality-reject, %d critical-override, "
            "%d passthrough)",
            view.value, mode, len(detections), counters["selected"],
            counters["m2f_kept"], counters["m2f_no_detect"],
            counters["m2f_quality_reject"], counters["critical_override"],
            counters["passthrough"],
        )

        # Attach counters to each refined result for telemetry extraction
        for d in refined_results:
            d["_bouncer_counters"] = counters

        # Structured telemetry — preds/crop, VLM escalation rate
        total_preds = len(refined_results)
        preds_kept = counters["m2f_kept"] + counters["critical_override"]
        vlm_escalated = sum(
            1 for d in refined_results
            if d.get("priority") in ("high", "medium")
        )
        vlm_pct = (vlm_escalated / max(total_preds, 1)) * 100

        # Heuristics summary
        heur_summary = ""
        if heur_engine is not None:
            heur_summary = (
                f" heur_accept={counters['heur_accept']}"
                f" heur_escalate={counters['heur_escalate']}"
                f" heur_reject={counters['heur_reject']}"
                f" heur_mode={HEURISTICS_MODE}"
            )

        logger.info(
            "TELEMETRY bouncer_stats view=%s budget=%d+%d(%s) "
            "preds_total=%d selected=%d kept=%d passthrough=%d "
            "vlm_escalated=%d vlm_pct=%.1f%%%s",
            view.value, crit_budget, noncrit_budget, budget_reason,
            total_preds, counters["selected"], preds_kept,
            counters["passthrough"], vlm_escalated, vlm_pct,
            heur_summary,
        )

        return refined_results

    async def _enrich_pressing_with_roi(
        self,
        pressing: "PressingAnalysis",
        current_grade: str,
        potential_grade: str,
        comic_id: str,
    ) -> None:
        """Enrich pressing analysis with ROI valuation from live pricing.

        Fetches FMV for current and projected post-press grades, then
        computes ROI metrics.  Silently skips on any error (ROI is
        informational, not critical).
        """
        if pressing.recommendation == PressingRecommendation.NOT_RECOMMENDED:
            return

        try:
            from app.services.pricing_providers import get_composite_price

            # Attempt to build an issue string from comic_id
            # (premium pipeline uses comic_id which may be user-provided)
            issue_str = comic_id

            # Fetch FMV at current grade
            price_data = await get_composite_price(issue_str, current_grade)
            if not price_data or price_data.value_status != "ok" or price_data.current_price <= 0:
                return

            pressing.estimated_current_value = price_data.current_price
            pressing.pricing_source = price_data.source

            # Compute projected post-press grade
            improvement = pressing.estimated_grade_improvement or 0.5
            try:
                projected = min(10.0, float(current_grade) + improvement)
                projected_str = str(round(projected, 1))
            except (ValueError, TypeError):
                projected_str = potential_grade

            # Fetch FMV at projected grade
            price_pot = await get_composite_price(issue_str, projected_str)
            if price_pot and price_pot.value_status == "ok" and price_pot.current_price > 0:
                pressing.estimated_pressed_value = price_pot.current_price

                # Compute ROI
                total_cost = pressing.estimated_pressing_cost + pressing.estimated_grading_fee
                net_gain = pressing.estimated_pressed_value - pressing.estimated_current_value - total_cost
                if total_cost > 0:
                    pressing.roi_percentage = round((net_gain / total_cost) * 100, 1)
                else:
                    pressing.roi_percentage = 0.0

                # Recommendation
                if pressing.roi_percentage > 100:
                    pressing.roi_recommendation = "press_and_grade"
                elif pressing.roi_percentage > 25:
                    pressing.roi_recommendation = "press"
                elif pressing.estimated_current_value > 100:
                    pressing.roi_recommendation = "sell_raw"
                else:
                    pressing.roi_recommendation = "hold"

        except Exception as e:
            logger.debug(f"ROI enrichment skipped for {comic_id}: {e}")

    def _compute_grades(
        self,
        defects: List[DefectEvidence],
        *,
        page_quality: Optional[str],
        view_dims: Optional[Dict[str, Tuple[int, int]]],
    ):
        """Compute grades via CIL (Condition Intelligence Layer) pipeline.

        Converts DefectEvidence → SAHIDetection → ConditionProfile →
        GradeResult using the configurable condition_mapping.json rules.
        Returns a GradeResult with current/potential grades, dimension
        scores, confidence, and deduction breakdown.

        Applies the full wo20260821A contract on this path too: extent-based
        severity bands (from per-view image dims), per-view multipliers from
        rules roles, and page-quality score caps.

        page_quality and view_dims are REQUIRED keyword args (hardening note,
        gpt5.6 review): passing None explicitly is fine, but omitting them
        silently disables extent/page-quality behavior.
        """
        import math

        from app.core.condition_grading import (
            attach_merge_notes,
            compute_grade_from_profile,
            reload_rules,
            apply_score_cap,
        )
        from app.core.defect_mapper import SAHIDetection, get_defect_mapper
        from app.core.extent_severity import measure_extent
        from app.core.grading_rules_loader import load_grading_rules

        reload_rules()
        rules = load_grading_rules()

        role_map = {
            "front_flat": ("front_cover", 1.0),
            "back_flat": ("back_cover", float(rules["roles"]["back_cover"]["weight"])),
            "front_angled": ("front_cover", 1.0),
            "back_angled": ("back_cover", float(rules["roles"]["back_cover"]["weight"])),
            "centerfold": (
                "staples_centerfold",
                float(rules["roles"]["staples_centerfold"]["weight"]),
            ),
        }

        def _view_key(v):
            """Enum-safe view key: ViewSlot or string -> 'back_flat' form."""
            return str(getattr(v, "value", v) or "")

        mapper = get_defect_mapper()
        sahi_dets = [_defect_evidence_to_sahi(d) for d in defects]

        # Extent-based severity bands + view multipliers stamped onto details.
        band_by_id: Dict[str, str] = {}
        mult_by_id: Dict[str, float] = {}
        for det, ev in zip(sahi_dets, defects):
            dims = (view_dims or {}).get(_view_key(getattr(ev, "view", "")))
            if dims and dims[0] > 0 and dims[1] > 0:
                try:
                    m = measure_extent(det.defect_type, det.bbox, dims[0], dims[1])
                    if m.rules_band_id:
                        band_by_id[str(det.id)] = m.rules_band_id
                except Exception:
                    pass
            role_entry = role_map.get(_view_key(getattr(ev, "view", "")))
            if role_entry and role_entry[1] != 1.0:
                mult_by_id[str(det.id)] = role_entry[1]

        profile, _evidence = mapper.map_detections(sahi_dets)

        all_dims = [profile.surface_integrity, profile.edge_integrity,
                    profile.corner_integrity, profile.structural_integrity,
                    profile.surface_contamination,
                    profile.manufacturing_anomalies] + list(profile.derived.values())
        for dim in all_dims:
            for detail in dim.contribution_details:
                det_id = str(detail.get("detection_id", ""))
                if det_id in band_by_id:
                    detail["severity_band"] = band_by_id[det_id]
                if det_id in mult_by_id:
                    detail["view_multiplier"] = mult_by_id[det_id]

        attach_merge_notes(profile, defects)
        result = compute_grade_from_profile(profile)

        # Page-quality score cap (same semantics as the workspace path).
        pq_block = (rules.get("page_quality") or {}).get(page_quality or "")
        cap_score = float(pq_block.get("score_cap", 100.0)) if pq_block else 100.0
        apply_score_cap(result, cap_score, f"page_quality:{page_quality}", result.caps_applied)

        # Staple-rust score caps from evidence severity. Filter accepts both
        # the rules key and the taxonomy class (staple_issue).
        from app.core.condition_grading import (
            STAPLE_RUST_CLASSES,
            apply_staple_rust_cap,
            severity_to_rust_band,
        )

        rust_bands = [
            severity_to_rust_band(ev)
            for ev in defects
            if getattr(ev, "defect_type", "") in STAPLE_RUST_CLASSES
        ]
        apply_staple_rust_cap(result, rust_bands, rules, result.caps_applied)

        return result

    # -- Job management --

    def create_job(self, comic_id: str, user_id: Optional[str] = None) -> str:
        """Create an async job for premium grading."""
        job_id = f"pjob_{uuid.uuid4().hex[:12]}"
        _jobs[job_id] = {
            "job_id": job_id,
            "comic_id": comic_id,
            "user_id": user_id,
            "status": "pending",
            "progress": 0.0,
            "result": None,
        }
        return job_id

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        """Get job status."""
        return _jobs.get(job_id)

    async def run_job(self, job_id: str) -> None:
        """Execute a grading job (called in background).

        After pipeline completes, auto-persists the result as a draft
        PremiumGradeRecord if the database is available.
        """
        job = _jobs.get(job_id)
        if not job:
            return

        from app.harness.usage_context import (
            end_openrouter_usage,
            ensure_openrouter_usage,
        )

        usage_token, _usage_run = ensure_openrouter_usage(
            job_id,
            str(job.get("user_id") or "system"),
        )
        try:
            job["status"] = "processing"
            job["progress"] = 0.1
            result = await self.run_pipeline(job["comic_id"])
            job["result"] = result.model_dump()
            job["status"] = "complete"
            job["progress"] = 1.0

            # Auto-persist as draft grade record
            try:
                from app.core.database import get_db_session
                from app.models.db_models import PremiumGradeRecord
                from decimal import Decimal

                with get_db_session() as db:
                    # Parse grade string to numeric (e.g. "8.5" → 8.5)
                    _current = None
                    _potential = None
                    try:
                        _current = Decimal(result.current_grade)
                    except (ValueError, TypeError):
                        pass
                    try:
                        _potential = Decimal(result.potential_grade)
                    except (ValueError, TypeError):
                        pass

                    record = PremiumGradeRecord(
                        user_id=job.get("user_id") or "system",
                        comic_id=job["comic_id"],
                        status="draft",
                        grade_result=result.model_dump(),
                        current_grade=_current,
                        potential_grade=_potential,
                        grade_confidence=(
                            Decimal(str(result.grade_confidence))
                            if result.grade_confidence else None
                        ),
                        model_versions=result.model_versions or {},
                        policy_version=result.policy_version or CURRENT_POLICY_VERSION,
                        telemetry_snapshot=result.telemetry_snapshot,
                    )
                    db.add(record)
                    db.commit()
                    job["grade_record_id"] = record.id
                    logger.info(
                        "Draft grade record %s created for job %s",
                        record.id, job_id,
                    )
            except Exception as e:
                # Non-fatal: grade still returned, just not persisted
                logger.warning(
                    "Failed to persist draft grade record for job %s: %s",
                    job_id, e,
                )

        except Exception as e:
            job["status"] = "failed"
            job["message"] = str(e)
            logger.error("Premium job %s failed: %s", job_id, e)
        finally:
            if usage_token is not None:
                end_openrouter_usage(usage_token)


# Module-level singleton
premium_pipeline = PremiumPipelineService()
