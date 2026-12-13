from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import os
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

import cv2
import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from app.core.config import settings as app_settings
from app.harness.agents import (
    _DETECTION_HEALTH_CONTEXT,
    RFDETRDetectorAgent,
    YOLODetectorAgent,
    YOLO_CLASS_NAMES,
    canonical_yolo_class_name,
    detector_health,
    judge_wire_image,
)
from app.harness.crop_service import CropArtifact, CropService
from app.harness.family_pruning import COLOR_FADING_REVIEW_REASON
from app.harness.lanes import (
    CANDIDATE_PROGRESS_CALLBACK,
    CANDIDATE_PROGRESS_PATH,
    QWEN_CODEX_JUDGE_FLOW_ENV,
    FamilyLaneRuntime,
)
from app.models.premium import (
    CoverFootprintEvidence,
    DefectEvidence,
    PressingAnalysis,
    PremiumGradeResult,
    ViewEvidence,
    ViewSlot,
)
from app.services.cover_footprint import (
    CoverFootprintService,
    aggregate_cover_footprint_metrics,
    apply_cover_footprint_gate,
    merge_cover_footprint_stats,
    UNTRUSTED_OUTLINE,
)
from app.services.premium_pipeline import (
    CLEAN_REFERENCE_DIFF_STATUS_CONTEXT,
    CURRENT_POLICY_VERSION,
    DINO_REFERENCE_STATUS_CONTEXT,
    DINO_REFERENCE_TILE_HEAT_CONTEXT,
    PremiumPipelineService,
    _file_sha256,
    build_defect_evidence,
    deduplicate_grading_views,
    LOCKED_COMBINE_MAX_GROWTH,
    LOCKED_COMBINE_MAX_MEMBER_VIEW_SHARE,
    LOCKED_COMBINE_MAX_MEMBERS,
    LOCKED_COMBINE_POLICY,
    heuristic_page_quality,
    slab_label_grade_bypass_enabled,
    score_pressing_likelihood,
)
from app.services.defect_class_relationships import family_key_for_class
from app.services.proposal_geometry import (
    ProposalGeometryStats,
    apply_structural_proposal_snaps,
)
from app.services.proposal_fusion import fuse_same_view_proposals
from app.services.same_photo_merge_shadow import (
    SAME_PHOTO_MERGE_SHADOW_POLICY,
    same_photo_merge_shadow,
)
from app.services import spine_side_gate as _spine_side_gate
from app.services.locked_regions import (
    POLICY_VERSION as LOCKED_REGIONS_POLICY,
    apply_cover_stages,
    order_cover_quad,
    project_xywh,
    register_views,
)
from app.services.region_score_floors import (
    POLICY as REGION_FLOORS_POLICY, FloorSet, active_floor_set, floor_family, parse_score_floor,
)
from app.services.staged_visual_triage import (
    DEFERRAL_QA_SAMPLE_VERSION,
    deferred_qa_sample,
    route_geometry,
    source_image_sha256,
    write_receipt as write_staged_triage_receipt,
)
from app.services.visual_triage_head import (
    DINORegionEncoder,
    load_validated_head,
    triage_decision,
)
from app.services.proposal_sanity_filter import (
    aggregate_proposal_sanity_stats,
    apply_edge_border_sanity_filter,
    current_harness_sanity_filter_config,
)
from app.services.proposal_stage_ledger import (
    annotate_diagnostic_candidates,
    append_stage_ledger,
    bind_explicit_stage_ledger,
    build_candidate_selection_rows,
    build_detector_input_rows,
    build_grade_materialization_rows,
    build_rfdetr_raw_predict_rows,
    build_stage_ledger_rows,
    build_view_terminal_summary_rows,
    diagnostics_enabled,
    image_pixel_sha256,
    reset_explicit_stage_ledger,
)
from app.services.trust_engine import TrustAssigner

logger = logging.getLogger(__name__)


_APPEARANCE_LANE_TELEMETRY_SCHEMA = "appearance_lane_telemetry.v1"
_APPEARANCE_ERROR_STATUSES = {"dependency_error", "model_error", "stage_error"}
_APPEARANCE_SKIP_STATUSES = {
    "alignment_low_quality",
    "disabled",
    "missing_reference",
}


def _appearance_reference_resolution(
    session: Mapping[str, Any],
    *,
    view_name: str,
    reference_path: Optional[str],
) -> Dict[str, Any]:
    source_by_view = session.get("clean_reference_source_by_view", {})
    source_tier = (
        source_by_view.get(view_name)
        if isinstance(source_by_view, Mapping)
        else None
    )
    if not source_tier and reference_path:
        explicit_paths = session.get("clean_reference_paths", {})
        if isinstance(explicit_paths, Mapping) and explicit_paths.get(view_name) == reference_path:
            source_tier = "explicit_session_path"
        else:
            source_tier = "resolver"
    path_exists = False
    if reference_path:
        try:
            path_exists = Path(reference_path).is_file()
        except (OSError, TypeError, ValueError):
            path_exists = False
    return {
        "source_tier": str(source_tier) if source_tier else None,
        "path": str(reference_path) if reference_path else None,
        "validation_state": "validated_local" if path_exists else "missing",
    }


def _build_appearance_lane_telemetry_record(
    *,
    lane: str,
    view_name: str,
    status_record: Mapping[str, Any],
    reference_resolution: Mapping[str, Any],
    dino_enabled: bool,
    proposal_count: int,
    duration_ms: float,
) -> Dict[str, Any]:
    status = str(status_record.get("status") or "unknown")
    if status in _APPEARANCE_ERROR_STATUSES:
        outcome = "error"
    elif status in _APPEARANCE_SKIP_STATUSES:
        outcome = "skipped"
    else:
        outcome = "ran"
    message = status_record.get("message")
    return {
        "schema_version": _APPEARANCE_LANE_TELEMETRY_SCHEMA,
        "view": view_name,
        "lane": lane,
        "outcome": outcome,
        "status": status,
        "skip_reason": status if outcome == "skipped" else None,
        "error_type": (
            str(status_record.get("error_type") or status)
            if outcome == "error"
            else None
        ),
        "error_message": str(message) if outcome == "error" and message else None,
        "reference_resolution": dict(reference_resolution),
        "dino_enabled": bool(dino_enabled),
        "proposal_count": max(0, int(proposal_count)),
        "duration_ms": round(max(0.0, float(duration_ms)), 3),
    }


def _append_appearance_lane_telemetry(
    records: List[Dict[str, Any]],
    session: Dict[str, Any],
    record: Mapping[str, Any],
) -> None:
    """Persist telemetry best-effort; observability must not alter grading."""
    try:
        row = dict(record)
        records.append(row)
        session.setdefault("appearance_lane_telemetry_records", []).append(dict(row))
    except Exception:
        logger.warning("Unable to persist appearance-lane telemetry", exc_info=True)


def aggregate_auto_accept_summary(
    detections: Iterable[Mapping[str, Any]],
    *,
    policy_version: Optional[str],
) -> Dict[str, Any]:
    families: Dict[str, Dict[str, Any]] = {}
    total_evaluated = 0
    total_accepted = 0
    for detection in detections:
        if not detection.get("auto_accept_evaluated"):
            continue
        family = str(
            detection.get("auto_accept_evaluation_family")
            or detection.get("detector_class_name")
            or detection.get("class_name")
            or "unknown"
        )
        row = families.setdefault(
            family,
            {"evaluated": 0, "accepted": 0, "rejected_by_reason": {}},
        )
        row["evaluated"] += 1
        total_evaluated += 1
        if detection.get("audit_auto_accept") is True:
            row["accepted"] += 1
            total_accepted += 1
        else:
            reason = str(
                detection.get("auto_accept_evaluation_reason") or "unknown"
            )
            rejected = row["rejected_by_reason"]
            rejected[reason] = int(rejected.get(reason, 0)) + 1
    return {
        "policy_version": policy_version,
        "evaluated": total_evaluated,
        "accepted": total_accepted,
        "rejected": total_evaluated - total_accepted,
        "families": dict(sorted(families.items())),
    }

_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_RFDETR_DIRS = (
    _REPO_ROOT / "runs" / "specialists_v7_combined",
    Path("/runs/specialists_v7_combined"),
    _REPO_ROOT / "runs" / "unified_flat_v3_152",
    Path("/runs/unified_flat_v3_152"),
)
_DEFAULT_RFDETR_MIN_MAP50 = 0.20
_UNIFIED_RFDETR_CLASS_NAMES = (
    "color_fading",
    "corner_wear",
    "crease_bend",
    "detached_cover",
    "foxing",
    "missing_piece",
    "spine_issue",
    "stain",
    "staple_issue",
    "surface_wear",
    "tape",
    "tear_chip",
    "water_damage",
    "writing_marking",
)
_WBF_IOU_THRESHOLD = 0.55
_WBF_OVERLAP_MIN_THRESHOLD = 0.80
_CLEAN_DIFF_MATCH_IOU_THRESHOLD = 0.20
_CLEAN_DIFF_CROSS_FAMILY_IOU_THRESHOLD = 0.60
_CLEAN_DIFF_CROSS_FAMILY_OVERLAP_MIN_THRESHOLD = 0.85
_DINO_EVIDENCE_IOU_THRESHOLD = 0.20
_DINO_EVIDENCE_OVERLAP_MIN_THRESHOLD = 0.45
_AUDIT_SINGLE_MODE = "audit_single"
_AUDIT_NATIVE_IMAGES_ENV = "PREMIUM_AUDIT_USE_NATIVE_IMAGES"
_CLEAN_DIFF_MIN_ALIGNMENT_QUALITY_ENV = "PREMIUM_CLEAN_DIFF_MIN_ALIGNMENT_QUALITY"
_REQUIRE_VLM_CONFIRMATION_ENV = "PREMIUM_REQUIRE_VLM_CONFIRMATION"
_EVAL_DETECTOR_ONLY_GRADE_FALLBACK_ENV = "PREMIUM_EVAL_DETECTOR_ONLY_GRADE_FALLBACK"
_REFERENCE_STAGE_SLOTS = {ViewSlot.FRONT_FLAT, ViewSlot.BACK_FLAT}
_DETECTOR_FALLBACK_SOURCES = {"detector", "fused", "rfdetr", "yolo", "yolo_sahi"}
_REFERENCE_EVIDENCE_SOURCES = {"clean_diff", "dino_reference_delta"}
_GOLD_ROI_SOURCE = "gold_roi"
_HUMAN_REVIEW_BUDGET_ENV = "PREMIUM_HUMAN_REVIEW_BUDGET_PER_COVER"
_AUDIT_HUMAN_REVIEW_BUDGET_FLOOR_ENV = "PREMIUM_AUDIT_HUMAN_REVIEW_BUDGET_FLOOR"
_AUDIT_HUMAN_REVIEW_BUDGET_CAP_ENV = "PREMIUM_AUDIT_HUMAN_REVIEW_BUDGET_CAP"
_AUDIT_ADAPTIVE_BUDGET_ENV = "PREMIUM_AUDIT_ADAPTIVE_HUMAN_REVIEW_BUDGET"
_AUDIT_HUMAN_REVIEW_CANDIDATES_PER_SLOT_ENV = (
    "PREMIUM_AUDIT_HUMAN_REVIEW_CANDIDATES_PER_SLOT"
)
_AUDIT_HUMAN_REVIEW_DEFAULT_CAP = 15
_AUDIT_HUMAN_REVIEW_DEFAULT_CANDIDATES_PER_SLOT = 3.0
_ZERO_CONFIRM_REVIEW_TOP_K_ENV = "PREMIUM_ZERO_CONFIRM_REVIEW_TOP_K"
_ZERO_CONFIRM_DEFAULT_TOP_K = 5
_REJECTED_REGION_REVIEW_ENV = "PREMIUM_ENABLE_REJECTED_REGION_REVIEW"
_REJECTED_REGION_CLUSTER_OVERLAP_MIN_ENV = "PREMIUM_REJECTED_REGION_CLUSTER_OVERLAP_MIN"
_REJECTED_REGION_DEFAULT_CLUSTER_OVERLAP_MIN = 0.50
_REJECTED_REGION_REVIEW_REASON = "rejected_region_review_required"
_VLM_REJECT_AUTO_PRUNE_ENV = "PREMIUM_VLM_REJECT_AUTO_PRUNE_ENABLED"
_VLM_REJECT_AUTO_PRUNE_FAMILIES_ENV = "PREMIUM_VLM_REJECT_AUTO_PRUNE_FAMILIES"
_VLM_REJECT_REQUIRE_SINGLE_SOURCE_ENV = (
    "PREMIUM_VLM_REJECT_AUTO_PRUNE_REQUIRE_SINGLE_SOURCE"
)
_VLM_REJECT_AUTO_PRUNE_POLICY_VERSION = "vlm_reject_family_gate_v1"
_DEFAULT_VLM_REJECT_AUTO_PRUNE_FAMILIES = {
    "crease_bend",
    "detached_cover",
    "water_damage",
}
_VLM_REJECT_HUMAN_REVIEW_HOLDOUT_FAMILIES = {"foxing", "tear_chip"}
_REBOX_RECLASS_VERDICT = "review_rebox_reclass"
_REBOX_RECLASS_REVIEW_REASON = "review_rebox_reclass_required"
_ZERO_CONFIRM_PROTECTED_CLASSES = {
    "detached_cover",
    "missing_piece",
    "spine_issue",
    "staple_detached",
    "staple_issue",
    "tape",
    "water_damage",
}
_ZERO_CONFIRM_ZONE_PRIORS = {
    "corner_wear": {"corner_tl", "corner_tr", "corner_bl", "corner_br"},
    "detached_cover": {"spine", "staple_area", "left_edge", "right_edge"},
    "missing_piece": {
        "top_edge",
        "bottom_edge",
        "left_edge",
        "right_edge",
        "corner_tl",
        "corner_tr",
        "corner_bl",
        "corner_br",
    },
    "spine_issue": {"spine", "staple_area", "left_edge", "right_edge"},
    "spine_stress": {"spine", "staple_area", "left_edge", "right_edge"},
    "staple_detached": {"spine", "staple_area", "left_edge", "right_edge"},
    "staple_issue": {"spine", "staple_area", "left_edge", "right_edge"},
    "tape": {"spine", "staple_area", "top_edge", "bottom_edge", "left_edge", "right_edge"},
    "tear_chip": {
        "top_edge",
        "bottom_edge",
        "left_edge",
        "right_edge",
        "corner_tl",
        "corner_tr",
        "corner_bl",
        "corner_br",
    },
}
_REVIEW_ZONE_DIVERSITY_ORDER = (
    "corner_tl",
    "corner_tr",
    "corner_bl",
    "corner_br",
    "spine",
    "staple_area",
    "top_edge",
    "bottom_edge",
    "left_edge",
    "right_edge",
)
_DETECTOR_FALLBACK_MAX_PER_VIEW_ENV = "PREMIUM_DETECTOR_FALLBACK_MAX_PER_VIEW"
_EDGE_BORDER_SANITY_FILTER_ENV = "PREMIUM_ENABLE_EDGE_BORDER_SANITY_FILTER"
_COVER_FOOTPRINT_GATE_ENV = "PREMIUM_ENABLE_COVER_FOOTPRINT_GATE"
_CREASE_REVEAL_PANEL_ENV = "PREMIUM_QWEN_CODEX_CREASE_REVEAL_PANEL"
_QWEN_CODEX_COMPACT_PACKET_IMAGES_ENV = "PREMIUM_QWEN_CODEX_COMPACT_PACKET_IMAGES"
_GEOMETRY_SNAP_METRICS_CONTEXT: ContextVar[Optional[Dict[str, Dict[str, Any]]]] = ContextVar(
    "geometry_snap_metrics_by_view",
    default=None,
)
_PROPOSAL_SANITY_METRICS_CONTEXT: ContextVar[Optional[Dict[str, Dict[str, Any]]]] = ContextVar(
    "proposal_sanity_metrics_by_view",
    default=None,
)
_PROPOSAL_HEALTH_CONTEXT: ContextVar[
    Optional[Dict[str, Dict[str, Dict[str, Any]]]]
] = ContextVar(
    "proposal_health_by_view",
    default=None,
)
_COVER_FOOTPRINT_CONTEXT: ContextVar[Optional[CoverFootprintEvidence]] = ContextVar(
    "cover_footprint",
    default=None,
)
_COVER_FOOTPRINT_METRICS_CONTEXT: ContextVar[
    Optional[Dict[str, Dict[str, Any]]]
] = ContextVar(
    "cover_footprint_metrics_by_view",
    default=None,
)
_PROPOSAL_LEDGER_CONTEXT: ContextVar[Optional[Dict[str, Any]]] = ContextVar(
    "proposal_ledger_context",
    default=None,
)
_HARNESS_DIAGNOSTIC_RUN_CONTEXT: ContextVar[Optional["HarnessDiagnosticRun"]] = ContextVar(
    "harness_diagnostic_run",
    default=None,
)
# Cross-view anchoring state for one run: angled photos waiting for their flat view,
# angled views already judged through their flat view, and registration receipts.
_CROSS_VIEW_CONTEXT: ContextVar[Optional[Dict[str, Any]]] = ContextVar(
    "harness_cross_view",
    default=None,
)
_ANGLED_SIBLING = {"front_flat": "front_angled", "back_flat": "back_angled"}
_FLAT_SPINE_EDGE = {"front_flat": "left", "back_flat": "right"}
_VIEW_ORDER_FLAT_FIRST = {"front_flat": 0, "front_angled": 1, "back_flat": 2, "back_angled": 3}


def _flat_before_angled(items):
    """Stable view order with each flat view before its angled sibling."""
    return sorted(items, key=lambda item: _VIEW_ORDER_FLAT_FIRST.get(item[0], 9))
_QWEN_CODEX_FLOW_ON_VALUES = {"1", "true", "yes", "on", "active", "context_zoom", "qwen_codex"}
_QWEN_CODEX_SHEET_SIZE = (1800, 1200)
_QWEN_CODEX_COMPACT_CONTEXT_SHEET_SIZE = (1350, 900)
_QWEN_CODEX_COMPACT_ZOOM_SHEET_SIZE = (900, 520)


@dataclass(frozen=True)
class HarnessDiagnosticRun:
    """Bound an opt-in diagnostic receipt to one harness invocation.

    This never enables diagnostics by itself for legacy calls.  The paired
    evaluation coordinator constructs an exclusive sink and passes this
    object to ``run_pipeline``; the context is task-local and always reset by
    the public entrypoint's ``finally`` block.
    """

    run_id: str
    arm_id: str
    ledger_path: Path
    expected_detector_target_long_side: Optional[int] = None
    expected_detector_max_pixels: Optional[int] = None
    expected_detector_scale: Optional[float] = None
    capture_rfdetr_raw_predict: bool = False

    def __post_init__(self) -> None:
        contract = (
            self.expected_detector_target_long_side,
            self.expected_detector_max_pixels,
            self.expected_detector_scale,
        )
        if any(value is not None for value in contract) and not all(
            value is not None for value in contract
        ):
            raise ValueError("detector resolution replay contract must be complete")
        if self.capture_rfdetr_raw_predict and not all(
            value is not None for value in contract
        ):
            raise ValueError("RF-DETR raw predict capture requires a detector resolution contract")
        if all(value is not None for value in contract) and (
            int(self.expected_detector_target_long_side or 0) <= 0
            or int(self.expected_detector_max_pixels or 0) <= 0
            or not 0.0 < float(self.expected_detector_scale or 0.0) <= 1.0
        ):
            raise ValueError("detector resolution replay contract values are invalid")


def _validate_detector_resolution_replay_snapshot(
    diagnostic_run: HarnessDiagnosticRun,
    resolution_snapshot: Mapping[str, Any],
    *,
    view_name: str,
) -> None:
    """Fail before inference when a resolution arm did not realize its contract."""

    expected_target = int(diagnostic_run.expected_detector_target_long_side or 0)
    expected_max_pixels = int(diagnostic_run.expected_detector_max_pixels or 0)
    expected_scale = float(diagnostic_run.expected_detector_scale or 0.0)
    observed_target = int(resolution_snapshot.get("detector_target_long_side") or 0)
    observed_max_pixels = int(resolution_snapshot.get("detector_max_pixels") or 0)
    observed_scale = float(resolution_snapshot.get("detector_scale") or 0.0)
    source_width = int(resolution_snapshot.get("detector_source_width") or 0)
    source_height = int(resolution_snapshot.get("detector_source_height") or 0)
    detector_width = int(resolution_snapshot.get("detector_width") or 0)
    detector_height = int(resolution_snapshot.get("detector_height") or 0)
    expected_dimensions = (
        int(round(source_width * expected_scale)),
        int(round(source_height * expected_scale)),
    )
    observed_dimensions = (detector_width, detector_height)
    if (
        observed_target != expected_target
        or observed_max_pixels != expected_max_pixels
        or observed_scale != expected_scale
        or min(source_width, source_height, detector_width, detector_height) <= 0
        or observed_dimensions != expected_dimensions
    ):
        raise ValueError(
            "detector resolution replay contract mismatch for "
            f"{view_name}: expected target={expected_target}, "
            f"max_pixels={expected_max_pixels}, scale={expected_scale}; "
            f"observed target={observed_target}, "
            f"max_pixels={observed_max_pixels}, scale={observed_scale}, "
            f"source_dimensions={(source_width, source_height)}, "
            f"detector_dimensions={observed_dimensions}, "
            f"expected_detector_dimensions={expected_dimensions}"
        )


def _terminal_selected_hashes_if_explicit(
    diagnostic_run: Optional[HarnessDiagnosticRun], *, path: Path, image: Image.Image,
) -> Optional[Dict[str, str]]:
    """Avoid all terminal-only hashing unless an explicit paired sink exists."""

    if diagnostic_run is None:
        return None
    return {
        "selected_source_sha256": _file_sha256(path),
        "selected_pixel_sha256": image_pixel_sha256(image),
    }


def _terminal_rows_if_explicit(
    diagnostic_run: Optional[HarnessDiagnosticRun], *, view_inputs: Mapping[str, Mapping[str, Any]],
    deduped_defects: Sequence[Any], grade_input_defect_ids: Iterable[str],
) -> list[dict[str, Any]]:
    """Keep the new terminal builder out of default and legacy-env runs."""

    if diagnostic_run is None:
        return []
    return build_view_terminal_summary_rows(
        view_inputs=view_inputs,
        deduped_defects=deduped_defects,
        grade_input_defect_ids=grade_input_defect_ids,
        arm=diagnostic_run.arm_id,
        run_id=diagnostic_run.run_id,
    )


def _load_sheet_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ]
    for path in candidates:
        try:
            return ImageFont.truetype(path, size=size)
        except OSError:
            continue
    return ImageFont.load_default()


_SHEET_FONT_SM = _load_sheet_font(18)
_SHEET_FONT_MD = _load_sheet_font(24)
_SHEET_FONT_LG = _load_sheet_font(32)


def _qwen_codex_reviewer_sheets_enabled() -> bool:
    return os.getenv(QWEN_CODEX_JUDGE_FLOW_ENV, "").strip().lower() in _QWEN_CODEX_FLOW_ON_VALUES


def _crease_reveal_panel_enabled() -> bool:
    return os.getenv(_CREASE_REVEAL_PANEL_ENV, "").strip().lower() in _QWEN_CODEX_FLOW_ON_VALUES


def _compact_qwen_codex_packet_images_enabled() -> bool:
    return os.getenv(_QWEN_CODEX_COMPACT_PACKET_IMAGES_ENV, "").strip().lower() in _QWEN_CODEX_FLOW_ON_VALUES


def _compact_qwen_codex_packet_image(image: Image.Image, *, packet_kind: str) -> Image.Image:
    if not _compact_qwen_codex_packet_images_enabled():
        return image
    target_size = (
        _QWEN_CODEX_COMPACT_ZOOM_SHEET_SIZE
        if packet_kind == "zoom"
        else _QWEN_CODEX_COMPACT_CONTEXT_SHEET_SIZE
    )
    if image.width <= target_size[0] and image.height <= target_size[1]:
        return image
    return ImageOps.contain(image.convert("RGB"), target_size, method=Image.Resampling.LANCZOS)


def _contain_rgb(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    return ImageOps.contain(image.convert("RGB"), size, method=Image.Resampling.LANCZOS)


def _fit_panel(
    image: Image.Image,
    size: tuple[int, int],
    *,
    fill: tuple[int, int, int] = (248, 248, 246),
    bbox: Optional[List[float]] = None,
    allow_upscale: bool = False,
) -> Image.Image:
    out = Image.new("RGB", size, fill)
    source = image.convert("RGB")
    source_w, source_h = source.size
    if allow_upscale:
        thumb = ImageOps.contain(source, size, method=Image.Resampling.LANCZOS)
    else:
        thumb = source.copy()
        thumb.thumbnail(size, Image.Resampling.LANCZOS)
    x = (size[0] - thumb.width) // 2
    y = (size[1] - thumb.height) // 2
    out.paste(thumb, (x, y))
    if bbox is not None and source_w > 0 and source_h > 0:
        _draw_scaled_bbox(
            ImageDraw.Draw(out),
            bbox,
            scale_x=thumb.width / source_w,
            scale_y=thumb.height / source_h,
            offset_x=x,
            offset_y=y,
            width=max(2, min(thumb.width, thumb.height) // 120),
        )
    return out


def _draw_scaled_bbox(
    draw: ImageDraw.ImageDraw,
    bbox: List[float],
    *,
    scale_x: float,
    scale_y: float,
    offset_x: int = 0,
    offset_y: int = 0,
    color: tuple[int, int, int] = (230, 30, 30),
    width: int = 4,
) -> None:
    x, y, w, h = [float(value) for value in bbox[:4]]
    rect = [
        offset_x + x * scale_x,
        offset_y + y * scale_y,
        offset_x + (x + w) * scale_x,
        offset_y + (y + h) * scale_y,
    ]
    draw.rectangle(
        [rect[0] - width - 1, rect[1] - width - 1, rect[2] + width + 1, rect[3] + width + 1],
        outline=(255, 220, 0),
        width=width,
    )
    draw.rectangle(rect, outline=color, width=width)


def _bbox_relative_to_crop(crop: CropArtifact, bbox: List[float]) -> List[float]:
    crop_x1, crop_y1, _crop_x2, _crop_y2 = [float(value) for value in crop.crop_xyxy]
    x, y, w, h = [float(value) for value in bbox[:4]]
    return [x - crop_x1, y - crop_y1, w, h]


def _crop_bounds_for_sheet(
    image_size: tuple[int, int],
    bbox: List[float],
    *,
    context_ratio: float,
    min_px: int,
) -> tuple[int, int, int, int]:
    img_w, img_h = image_size
    x, y, w, h = [float(value) for value in bbox[:4]]
    pad = max(w, h) * context_ratio
    x1 = max(0, int(x - pad))
    y1 = max(0, int(y - pad))
    x2 = min(img_w, int(x + w + pad))
    y2 = min(img_h, int(y + h + pad))
    if x2 - x1 < min_px:
        cx = int(x + w / 2)
        x1 = max(0, cx - min_px // 2)
        x2 = min(img_w, x1 + min_px)
    if y2 - y1 < min_px:
        cy = int(y + h / 2)
        y1 = max(0, cy - min_px // 2)
        y2 = min(img_h, y1 + min_px)
    return x1, y1, max(x1 + 1, x2), max(y1 + 1, y2)


def _bbox_relative_to_bounds(bbox: List[float], bounds: tuple[int, int, int, int]) -> List[float]:
    x1, y1, _x2, _y2 = bounds
    x, y, w, h = [float(value) for value in bbox[:4]]
    return [x - x1, y - y1, w, h]


def _draw_box_on_image(image: Image.Image, bbox: List[float], *, width: int) -> Image.Image:
    out = image.convert("RGB").copy()
    _draw_scaled_bbox(
        ImageDraw.Draw(out),
        bbox,
        scale_x=1.0,
        scale_y=1.0,
        width=width,
    )
    return out


def _crease_reveal_image(image: Image.Image) -> Image.Image:
    source = image.convert("RGB")
    try:
        import cv2
        import numpy as np

        rgb = np.array(source)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8)).apply(gray)
        blur_small = cv2.GaussianBlur(clahe, (0, 0), 1.1)
        blur_large = cv2.GaussianBlur(clahe, (0, 0), 7.0)
        highpass = cv2.normalize(
            cv2.addWeighted(blur_small, 1.7, blur_large, -0.7, 0),
            None,
            0,
            255,
            cv2.NORM_MINMAX,
        ).astype("uint8")
        reveal = cv2.addWeighted(clahe, 0.55, highpass, 0.45, 0)
        return Image.fromarray(cv2.cvtColor(reveal, cv2.COLOR_GRAY2RGB))
    except Exception:  # noqa: BLE001 - optional image enhancement dependency
        gray = ImageOps.autocontrast(ImageOps.grayscale(source))
        blurred = gray.filter(ImageFilter.GaussianBlur(radius=4.0))
        highpass = ImageChops.subtract(gray, blurred, scale=2.0, offset=128)
        return ImageOps.autocontrast(highpass).convert("RGB")


def _wrapped_sheet_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    xy: tuple[int, int],
    *,
    max_width: int,
    fill: tuple[int, int, int],
    font: ImageFont.ImageFont,
    line_gap: int = 8,
) -> None:
    x, y = xy
    lines: list[str] = []
    current = ""
    for word in text.split():
        test = f"{current} {word}".strip()
        if draw.textbbox((0, 0), test, font=font)[2] <= max_width:
            current = test
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    line_height = draw.textbbox((0, 0), "Ag", font=font)[3] + line_gap
    for line in lines:
        draw.text((x, y), line, fill=fill, font=font)
        y += line_height


def _context_reviewer_sheet(
    image: Image.Image,
    bbox: List[float],
    class_name: str,
    view: ViewSlot,
) -> Image.Image:
    image = image.convert("RGB")
    sheet = Image.new("RGB", _QWEN_CODEX_SHEET_SIZE, (246, 246, 242))
    draw = ImageDraw.Draw(sheet)
    draw.rectangle((0, 0, _QWEN_CODEX_SHEET_SIZE[0], 76), fill=(28, 31, 35))
    title = f"candidate_class={class_name} | view={view.value} | packet=context"
    draw.text((28, 20), title, fill=(255, 255, 255), font=_SHEET_FONT_LG)
    meta = f"bbox_xywh_image={[round(value, 1) for value in bbox]}"
    draw.text((28, 84), meta, fill=(55, 59, 64), font=_SHEET_FONT_SM)

    full_panel = _fit_panel(
        _draw_box_on_image(image, bbox, width=max(5, image.width // 180)),
        (740, 1030),
        fill=(246, 246, 242),
    )
    sheet.paste(full_panel, (30, 140))
    draw.text((30, 112), "Full cover context with candidate box", fill=(28, 31, 35), font=_SHEET_FONT_MD)

    context_bounds = _crop_bounds_for_sheet(image.size, bbox, context_ratio=2.4, min_px=260)
    target_bounds = _crop_bounds_for_sheet(image.size, bbox, context_ratio=0.35, min_px=96)
    context = image.crop(context_bounds)
    target = image.crop(target_bounds)

    rel_context = _bbox_relative_to_bounds(bbox, context_bounds)
    rel_target = _bbox_relative_to_bounds(bbox, target_bounds)
    context = _draw_box_on_image(context, rel_context, width=max(4, context.width // 90))
    context_panel = _fit_panel(context, (460, 460), fill=(238, 238, 234))
    sheet.paste(context_panel, (825, 145))
    draw.text((825, 112), "Surrounding context crop", fill=(28, 31, 35), font=_SHEET_FONT_MD)

    target_panel = _fit_panel(
        target,
        (460, 360),
        fill=(238, 238, 234),
        bbox=rel_target,
        allow_upscale=True,
    )
    sheet.paste(target_panel, (825, 705))
    draw.text((825, 670), "Enlarged target crop", fill=(28, 31, 35), font=_SHEET_FONT_MD)

    enhanced = ImageOps.autocontrast(target)
    enhanced = ImageEnhance.Contrast(enhanced).enhance(1.35)
    enhanced = ImageEnhance.Sharpness(enhanced).enhance(1.6)
    enhanced_panel = _fit_panel(
        enhanced,
        (420, 360),
        fill=(238, 238, 234),
        bbox=rel_target,
        allow_upscale=True,
    )
    sheet.paste(enhanced_panel, (1335, 705))
    draw.text((1335, 670), "Enhanced target crop", fill=(28, 31, 35), font=_SHEET_FONT_MD)

    crop_note = (
        "Review task: decide whether the marked target is physical comic-cover damage. "
        "Use context to reject printed art, glare, page edge, or scan artifacts."
    )
    _wrapped_sheet_text(
        draw,
        crop_note,
        (1315, 145),
        max_width=430,
        fill=(55, 59, 64),
        font=_SHEET_FONT_MD,
    )
    return sheet


def _zoom_reviewer_sheet(
    crop: CropArtifact,
    bbox: List[float],
    class_name: str,
    view: ViewSlot,
) -> Image.Image:
    rel_bbox = _bbox_relative_to_crop(crop, bbox)
    original = _fit_panel(crop.image, (520, 520), bbox=rel_bbox, allow_upscale=True)
    enhanced = ImageOps.autocontrast(crop.image.convert("RGB"))
    enhanced = ImageEnhance.Contrast(enhanced).enhance(1.25)
    enhanced = ImageEnhance.Sharpness(enhanced).enhance(1.45)
    enhanced = _fit_panel(enhanced, (520, 520), bbox=rel_bbox, allow_upscale=True)
    reveal = None
    if class_name == "crease_bend" and _crease_reveal_panel_enabled():
        reveal = _fit_panel(
            _crease_reveal_image(crop.image),
            (520, 520),
            bbox=rel_bbox,
            allow_upscale=True,
        )
    pad = 28
    title_h = 34
    panels = [("ZOOM", original), ("ENHANCED", enhanced)]
    if reveal is not None:
        panels.append(("CREASE REVEAL", reveal))
    sheet_w = sum(panel.width for _label, panel in panels) + pad * (len(panels) + 1)
    sheet_h = max(panel.height for _label, panel in panels) + pad * 2 + title_h
    sheet = Image.new("RGB", (sheet_w, sheet_h), (248, 248, 246))
    draw = ImageDraw.Draw(sheet)
    x = pad
    for idx, (label, panel) in enumerate(panels):
        title = f"{label} {view.value} {class_name}" if idx == 0 else label
        draw.text((x, 8), title, fill=(20, 20, 20))
        sheet.paste(panel, (x, pad + title_h))
        x += panel.width + pad
    return sheet


def _map_bbox_to_reference(
    bbox: List[float],
    scan_size: tuple[int, int],
    reference_size: tuple[int, int],
) -> List[float]:
    scan_w, scan_h = scan_size
    ref_w, ref_h = reference_size
    if scan_w <= 0 or scan_h <= 0:
        return [0.0, 0.0, 1.0, 1.0]
    x, y, w, h = [float(value) for value in bbox[:4]]
    return [
        x / scan_w * ref_w,
        y / scan_h * ref_h,
        w / scan_w * ref_w,
        h / scan_h * ref_h,
    ]


def _bbox_near_image_frame_for_reference(
    bbox: List[float],
    image_size: tuple[int, int],
) -> bool:
    try:
        if len(bbox) != 4:
            return True
        x, y, w, h = [float(value) for value in bbox[:4]]
        img_w, img_h = [float(value) for value in image_size]
    except (TypeError, ValueError):
        return True
    if img_w <= 0 or img_h <= 0:
        return True
    margin = max(8.0, min(img_w, img_h) * 0.03)
    return x <= margin or y <= margin or x + w >= img_w - margin or y + h >= img_h - margin


def _reference_comparator_sheet(
    scan: Image.Image,
    reference: Image.Image,
    bbox: List[float],
    class_name: str,
    view: ViewSlot,
    *,
    reference_label: str = "clean reference",
) -> Image.Image:
    scan = scan.convert("RGB")
    reference = reference.convert("RGB")
    ref_bbox = _map_bbox_to_reference(bbox, scan.size, reference.size)

    sheet = Image.new("RGB", _QWEN_CODEX_SHEET_SIZE, (246, 246, 242))
    draw = ImageDraw.Draw(sheet)
    draw.rectangle((0, 0, _QWEN_CODEX_SHEET_SIZE[0], 76), fill=(28, 31, 35))
    title = f"candidate_class={class_name} | view={view.value} | packet=clean_reference_comparator"
    draw.text((28, 20), title, fill=(255, 255, 255), font=_SHEET_FONT_LG)
    draw.text(
        (28, 84),
        f"Reference source: {reference_label}",
        fill=(55, 59, 64),
        font=_SHEET_FONT_SM,
    )

    scan_full = _fit_panel(
        _draw_box_on_image(scan, bbox, width=max(5, scan.width // 180)),
        (520, 720),
        fill=(246, 246, 242),
    )
    ref_full = _fit_panel(
        _draw_box_on_image(reference, ref_bbox, width=max(5, reference.width // 180)),
        (520, 720),
        fill=(246, 246, 242),
    )
    sheet.paste(scan_full, (35, 135))
    sheet.paste(ref_full, (615, 135))
    draw.text((35, 105), "Submitted scan", fill=(28, 31, 35), font=_SHEET_FONT_MD)
    draw.text((615, 105), "Clean/reference cover", fill=(28, 31, 35), font=_SHEET_FONT_MD)

    scan_bounds = _crop_bounds_for_sheet(scan.size, bbox, context_ratio=0.75, min_px=150)
    ref_bounds = _crop_bounds_for_sheet(reference.size, ref_bbox, context_ratio=0.75, min_px=150)
    scan_target = scan.crop(scan_bounds)
    ref_target = reference.crop(ref_bounds)
    rel_scan = _bbox_relative_to_bounds(bbox, scan_bounds)
    rel_ref = _bbox_relative_to_bounds(ref_bbox, ref_bounds)

    scan_panel = _fit_panel(
        scan_target,
        (360, 300),
        fill=(238, 238, 234),
        bbox=rel_scan,
        allow_upscale=True,
    )
    ref_panel = _fit_panel(
        ref_target,
        (360, 300),
        fill=(238, 238, 234),
        bbox=rel_ref,
        allow_upscale=True,
    )
    diff_left = ImageOps.contain(scan_target.convert("RGB"), (360, 300), Image.Resampling.LANCZOS)
    diff_right = ImageOps.contain(ref_target.convert("RGB"), (360, 300), Image.Resampling.LANCZOS)
    diff_size = (
        min(diff_left.width, diff_right.width) or 1,
        min(diff_left.height, diff_right.height) or 1,
    )
    diff = ImageChops.difference(
        diff_left.resize(diff_size, Image.Resampling.LANCZOS),
        diff_right.resize(diff_size, Image.Resampling.LANCZOS),
    )
    diff = ImageOps.autocontrast(diff)
    diff = ImageEnhance.Contrast(diff).enhance(1.6)
    diff_panel = _fit_panel(diff, (360, 300), fill=(238, 238, 234), allow_upscale=True)

    x0 = 615
    y0 = 875
    sheet.paste(scan_panel, (x0, y0))
    sheet.paste(ref_panel, (x0 + 395, y0))
    sheet.paste(diff_panel, (x0 + 790, y0))
    draw.text((x0, y0 - 32), "Scan target", fill=(28, 31, 35), font=_SHEET_FONT_MD)
    draw.text((x0 + 395, y0 - 32), "Reference target", fill=(28, 31, 35), font=_SHEET_FONT_MD)
    draw.text((x0 + 790, y0 - 32), "Difference", fill=(28, 31, 35), font=_SHEET_FONT_MD)

    note = (
        "Use this only if the clean/reference cover appears to be the same issue "
        "and the target boxes compare the same physical region. Confirm physical "
        "damage when the submitted scan has material loss, fray, stain, or edge "
        "change absent from the reference. Reject when the mark or edge shape is "
        "also present in the reference art. Treat mismatched corners, scan borders, "
        "or frame-edge targets as unusable comparison evidence."
    )
    _wrapped_sheet_text(
        draw,
        note,
        (1185, 135),
        max_width=560,
        fill=(55, 59, 64),
        font=_SHEET_FONT_MD,
    )
    return sheet
_DEFAULT_CLASS_CONFIDENCE_THRESHOLDS: Dict[str, float] = {
    "corner_wear": 0.80,
    "spine_stress": 0.40,
    "crease_bend": 0.12,
    "tear_chip": 0.12,
    # These weak/high-impact families may still contribute useful proposals,
    # but only strong detector outputs should incur a VLM review.  This is an
    # operating threshold, not a claim that detector confidence is calibrated
    # as a probability.
    "stain": 0.60,
    "foxing": 0.12,
    "surface_wear": 0.12,
    "writing_marking": 0.12,
    # tape: the WO-F winner separates real tape from junk by confidence —
    # 0.6 keeps recall 0.65 while cutting 97% of false positives (val sweep,
    # artifacts/runpod/rfdetr_bakeoff_20260720_v3/TAPE_THRESHOLD_SWEEP.json).
    # Robert-approved promotion at this operating threshold, 2026-07-24.
    "tape": 0.60,
    "spine_issue": 0.10,
    "staple_detached": 0.10,
    "detached_cover": 0.60,
    "missing_piece": 0.10,
    "water_damage": 0.60,
    "color_fading": 0.12,
    "staple_issue": 0.10,
}


@dataclass(frozen=True)
class RFDETRSpecialistSpec:
    class_name: str
    class_id: int
    checkpoint_path: Path
    model_variant: str
    model_id: str
    map50: float
    sha256: Optional[str] = None
    # When the checkpoint is a multi-class model (e.g. the unified-flat 14-class
    # RF-DETR Large trained 2026-09-15), emit_classes lists the subset the
    # runtime is allowed to forward as proposals. Specialists leave this None
    # and emit their single class only.
    emit_classes: Optional[tuple[str, ...]] = None
    # Number of classes the checkpoint's head was trained with. Required to
    # instantiate RFDETRLarge correctly when loading a multi-class model under
    # production rfdetr 1.5.2.
    num_classes: int = 0


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        logger.warning("Invalid %s=%r; using %.3f", name, raw, default)
        return default


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        logger.warning("Invalid %s=%r; using %d", name, raw, default)
        return default


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _locked_defect_merge_mode() -> str:
    """PREMIUM_LOCKED_DEFECT_MERGE: ``off``; ``tight`` (true-ish: keep the tightest box,
    locked 2026-09-24); ``combine`` (grow the kept box to the union, Robert 2026-10-11)."""
    raw = (os.getenv("PREMIUM_LOCKED_DEFECT_MERGE") or "").strip().lower()
    if raw == "combine":
        return "combine"
    if raw in {"", "0", "false", "no", "off"}:
        return "off"
    return "tight"


_EVAL_DETECTOR_ONLY_GRADE_FALLBACK_ON = {
    "1",
    "true",
    "yes",
    "on",
    "eval",
    "diagnostic",
}


def eval_detector_only_grade_fallback_enabled() -> bool:
    """Product default is fail-closed. Named eval/diagnostic values opt in."""
    raw = os.getenv(_EVAL_DETECTOR_ONLY_GRADE_FALLBACK_ENV)
    if raw is None or raw.strip() == "":
        return False
    return raw.strip().lower() in _EVAL_DETECTOR_ONLY_GRADE_FALLBACK_ON


def _parse_threshold_value(name: str, key: str, raw_value: str) -> Optional[float]:
    value_text = raw_value.strip()
    try:
        if value_text.endswith("%"):
            value = float(value_text[:-1]) / 100.0
        else:
            value = float(value_text)
    except ValueError:
        logger.warning("Invalid %s entry %s=%r; ignoring", name, key, raw_value)
        return None
    if value < 0.0 or value > 1.0:
        logger.warning("Invalid %s entry %s=%r; expected 0.0-1.0", name, key, raw_value)
        return None
    return value


def _threshold_map_env(
    name: str,
    defaults: Mapping[str, float],
) -> Dict[str, float]:
    thresholds = {key.lower(): float(value) for key, value in defaults.items()}
    raw = os.getenv(name, "").strip()
    if not raw:
        return thresholds

    for item in raw.split(","):
        part = item.strip()
        if not part:
            continue
        if "=" in part:
            key, raw_value = part.split("=", 1)
        elif ":" in part:
            key, raw_value = part.split(":", 1)
        else:
            logger.warning("Invalid %s entry %r; use class=value", name, part)
            continue
        normalized_key = key.strip().lower()
        if not normalized_key:
            logger.warning("Invalid %s entry %r; class/family key is empty", name, part)
            continue
        value = _parse_threshold_value(name, normalized_key, raw_value)
        if value is not None:
            thresholds[normalized_key] = value

    return thresholds


def _class_threshold(
    class_name: str,
    thresholds: Mapping[str, float],
    fallback: float,
) -> float:
    normalized_class = class_name.strip().lower()
    if normalized_class in thresholds:
        return thresholds[normalized_class]
    family_key = family_key_for_class(normalized_class)
    if family_key and family_key in thresholds:
        return thresholds[family_key]
    if "default" in thresholds:
        return thresholds["default"]
    return fallback


def _family_key_for_class(class_name: str) -> str:
    return family_key_for_class(class_name)


def _clean_diff_class_name(value: Any) -> str:
    normalized = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "edge_wear": "corner_wear",
        "edgewear": "corner_wear",
        "spine_tick": "spine_stress",
        "spine_ticks": "spine_stress",
    }
    normalized = aliases.get(normalized, normalized)
    normalized = canonical_yolo_class_name(normalized)
    return normalized if normalized in YOLO_CLASS_NAMES else "surface_wear"


def _finite_bbox(values: List[float]) -> bool:
    return len(values) == 4 and all(math.isfinite(value) for value in values)


def _aggregate_geometry_snap_metrics(
    by_view: Mapping[str, Mapping[str, Any]],
) -> Dict[str, Any]:
    keys = ProposalGeometryStats().as_dict().keys()
    views = list(by_view.values())
    totals: Dict[str, int | bool] = {}
    for key in keys:
        if key == "enabled":
            continue
        totals[key] = sum(int(stats.get(key) or 0) for stats in views)
    totals["requested"] = any(bool(stats.get("requested")) for stats in views)
    totals["snapper_available"] = any(
        bool(stats.get("snapper_available")) for stats in views
    )
    totals["effective_enabled"] = any(
        bool(stats.get("effective_enabled")) for stats in views
    )
    totals["enabled"] = totals["effective_enabled"]
    return {
        "by_view": {view: dict(stats) for view, stats in by_view.items()},
        "totals": totals,
    }


def _proposal_detector_names() -> set[str]:
    raw = getattr(app_settings, "PREMIUM_PROPOSAL_DETECTORS", None) or (
        os.getenv("PREMIUM_PROPOSAL_DETECTORS", "rfdetr,yolo_sahi")
    )
    return {part.strip().lower() for part in raw.split(",") if part.strip()}


# Proposal sources a copy without local models can use (alpha plan M3, 3.4; decision D7).
NO_LOCAL_MODEL_SOURCES = {"none", "remote"}


def _detector_plan(names: set[str], staged_triage_mode: str) -> Dict[str, Any]:
    """Which proposal sources to build: the local RF-DETR models, the remote detection service, both, or
    none. "none" and "remote" load no local model. Remote detection gives raw predictions, which only the
    staged-triage path takes, and it needs its address and key: without them the worker refuses to start."""
    plan: Dict[str, Any] = {"local": not names <= NO_LOCAL_MODEL_SOURCES, "remote": None}
    if "remote" in names:
        missing = [name for name in ("PREMIUM_REMOTE_DETECTOR_URL", "PREMIUM_REMOTE_DETECTOR_KEY")
                   if not os.getenv(name, "").strip()]
        if missing:
            raise RuntimeError(f"PREMIUM_PROPOSAL_DETECTORS=remote needs {', '.join(missing)}")
        if staged_triage_mode != "active":
            raise RuntimeError("PREMIUM_PROPOSAL_DETECTORS=remote needs PREMIUM_STAGED_TRIAGE_MODE=active: "
                               "the detection service gives raw predictions, which only staged triage takes")
        from app.harness.remote_detector import RemoteDetectorAgent

        plan["remote"] = RemoteDetectorAgent(os.environ["PREMIUM_REMOTE_DETECTOR_URL"].strip(),
                                             os.environ["PREMIUM_REMOTE_DETECTOR_KEY"].strip())
    return plan


def _with_model_sha(prediction: Mapping[str, Any], model_sha: Optional[str]) -> Dict[str, Any]:
    """A local detector's rows get their spec's checkpoint hash; a remote row already names its model's."""
    return {**prediction, "model_sha256": prediction.get("model_sha256") or model_sha or ""}


def _shadow_memory_judge_pairs(
    detections: Iterable[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    """Return compact baseline-vs-memory shadow judge records for telemetry."""

    passthrough_keys = (
        "candidate_id",
        "detection_id",
        "proposal_id",
        "id",
        "job_id",
        "image_id",
        "view",
        "bbox",
        "bbox_xyxy",
        "class_name",
        "confidence",
        "source",
        "detection_source",
        "consensus_group_id",
        "proposal_sources",
        "proposal_source_count",
        "fused_group_size",
        "vlm_verdict",
        "vlm_judge_attempted",
        "vlm_judge_call_count",
        "vlm_judge_visual_pass",
        "vlm_qwen_codex_flow",
        "vlm_final_judge_source",
        "vlm_arbitration_reason",
        "vlm_edge_consensus_required",
        "vlm_edge_consensus_met",
        "vlm_context_verdict",
        "vlm_context_visual_evidence",
        "vlm_zoom_verdict",
        "vlm_zoom_visual_evidence",
        "vlm_critic_verdict",
        "vlm_critic_visual_evidence",
        "vlm_visual_packet_ids",
        "vlm_rejected",
        "vlm_uncertain",
        "vlm_required_missing",
        "vlm_adjusted_confidence",
        "vlm_corrected_class",
        "vlm_canonical_class",
        "vlm_family_id",
        "family_id",
        "family",
        "vlm_judge_critic_severity",
        "vlm_shadow_memory_judge",
        "vlm_shadow_memory_judge_delta",
        "vlm_shadow_memory_judge_verdict",
        "vlm_shadow_memory_judge_confidence",
        "vlm_shadow_memory_judge_reason",
        "vlm_shadow_memory_judge_critic_severity",
        "vlm_shadow_memory_retrieved_example_counts",
        "vlm_shadow_memory_allowed_buckets",
        "shadow_memory_judge",
        "shadow_memory_judge_delta",
        "shadow_memory_judge_verdict",
        "shadow_memory_judge_confidence",
        "shadow_memory_judge_reason",
        "shadow_memory_judge_critic_severity",
        "shadow_memory_retrieved_example_counts",
        "shadow_memory_allowed_buckets",
    )
    pairs: List[Dict[str, Any]] = []
    for detection in detections:
        has_shadow = any(
            key in detection
            for key in (
                "vlm_shadow_memory_judge",
                "vlm_shadow_memory_judge_verdict",
                "vlm_shadow_memory_judge_delta",
                "vlm_shadow_memory_allowed_buckets",
                "shadow_memory_judge",
                "shadow_memory_judge_verdict",
                "shadow_memory_judge_delta",
                "shadow_memory_allowed_buckets",
            )
        )
        if not has_shadow:
            continue
        row = {
            key: detection[key]
            for key in passthrough_keys
            if key in detection and detection[key] is not None
        }
        row.setdefault(
            "candidate_id",
            str(
                detection.get("candidate_id")
                or detection.get("detection_id")
                or detection.get("proposal_id")
                or detection.get("id")
                or "unknown_candidate"
            ),
        )
        row.setdefault("origin_detection_id", row["candidate_id"])
        safe = "".join(
            ch if ch.isalnum() or ch == "_" else "_"
            for ch in str(row["candidate_id"])
        ).strip("_")
        if safe:
            row.setdefault("expected_defect_id", f"def_{safe[:48]}")
        pairs.append(row)
    return pairs


def _coerce_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _repo_relative_or_absolute(path_value: str, manifest_path: Path) -> Path:
    path = Path(path_value)
    if path.is_absolute():
        return path
    candidates = [_REPO_ROOT / path]
    # Production mounts the repository's model bundle at /app/models and
    # points the detector override into /app/models/runs. Source code is under
    # /app/app there, so its calculated _REPO_ROOT is not the artifact root.
    # Resolve repository-relative manifest paths from the enclosing runs mount.
    runs_root = next((parent for parent in manifest_path.parents
                      if parent.name == "runs"), None)
    if runs_root is not None:
        candidates.append(runs_root.parent / path)
    candidates.append(manifest_path.parent / path)
    return next((candidate for candidate in candidates if candidate.exists()),
                candidates[0])


def _is_sha256(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdefABCDEF" for char in value)
    )


def _resolve_rfdetr_root() -> Optional[Path]:
    override = os.getenv("PREMIUM_RFDETR_SPECIALIST_DIR", "").strip()
    candidates = [Path(override)] if override else list(_DEFAULT_RFDETR_DIRS)
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def _load_rfdetr_specs() -> List[RFDETRSpecialistSpec]:
    roots: List[Path] = []
    override = os.getenv("PREMIUM_RFDETR_SPECIALIST_DIR", "").strip()
    # A home-trained model (MODELS.md): folders that each hold one model or a folder per model. When set,
    # these replace the hosted layout below.
    model_dirs = [part.strip() for part in os.getenv("PREMIUM_RFDETR_MODEL_DIRS", "").split(",") if part.strip()]
    if model_dirs:
        candidates = [Path(part) for part in model_dirs]
    elif override:
        specialist_root = Path(override)
        # Production mounts both runs beneath /app/models/runs while keeping
        # the legacy specialist override pointed at specialists_v7_combined.
        # Include the sibling unified run so the override does not silently
        # disable the multi-class model advertised by the deployment image.
        candidates = [specialist_root, specialist_root.parent / "unified_flat_v3_152"]
    else:
        candidates = list(_DEFAULT_RFDETR_DIRS)
    for candidate in candidates:
        if candidate.exists():
            roots.append(candidate)
    if not roots:
        return []

    min_map50 = _float_env("PREMIUM_RFDETR_MIN_MAP50", _DEFAULT_RFDETR_MIN_MAP50)
    # Classes taken off the unified model so a single-class specialist can serve
    # them (writing release, 2026-11-06). Empty keeps the unified emit list as is.
    unified_exclude = {
        canonical_yolo_class_name(name.strip())
        for name in os.getenv("PREMIUM_RFDETR_UNIFIED_EXCLUDE", "").split(",")
        if name.strip()
    }
    specs: List[RFDETRSpecialistSpec] = []
    manifest_paths: List[Path] = []
    for root in roots:
        # Specialist layout: one manifest per class subdir.
        manifest_paths.extend(sorted(root.glob("*/run_manifest.json")))
        # Unified multi-class layout: single manifest at the root itself.
        single = root / "run_manifest.json"
        if single.exists():
            manifest_paths.append(single)

    for manifest_path in manifest_paths:
        try:
            import json
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not read RF-DETR manifest %s: %s", manifest_path, exc)
            continue

        if not isinstance(manifest, dict):
            logger.warning("RF-DETR manifest must be an object: %s", manifest_path)
            continue
        if str(manifest.get("backend", "")).lower() != "rfdetr":
            continue

        # Multi-class unified manifests declare emit_classes and a num_classes;
        # slot is a human label, not a YOLO class name, so skip the specialist
        # gate. The downstream agent consumes all of emit_classes.
        multi_class = bool(manifest.get("multi_class"))
        emit_classes_raw = manifest.get("emit_classes") or []

        if multi_class:
            # This adapter's class ID map is the canonical 14-class head.
            # Reject incompatible metadata before suppressing specialist lanes.
            if manifest.get("num_classes") != 14 or not isinstance(emit_classes_raw, list):
                logger.warning("Invalid RF-DETR unified class contract: %s", manifest_path)
                continue
            if manifest.get("class_names") != list(_UNIFIED_RFDETR_CLASS_NAMES):
                logger.warning(
                    "Unified RF-DETR manifest lacks the exact ordered class binding: %s",
                    manifest_path,
                )
                continue
            # Training provenance and evaluation metrics qualify accuracy claims;
            # they are not checkpoint-loading requirements. Identity, class order,
            # and checkpoint bytes remain mandatory runtime checks.
            emit: List[str] = []
            for name in emit_classes_raw:
                cn = canonical_yolo_class_name(str(name))
                if cn in YOLO_CLASS_NAMES and cn not in emit and cn not in unified_exclude:
                    emit.append(cn)
            if not emit:
                logger.warning(
                    "RF-DETR unified manifest %s declares multi_class but no valid emit_classes",
                    manifest_path,
                )
                continue
            # Use the first emit class as the spec's anchor class_name for
            # backwards compatibility with existing bookkeeping; the agent
            # will filter by the full emit list.
            class_name = emit[0]
        else:
            emit = []
            class_name = canonical_yolo_class_name(str(manifest.get("slot") or manifest_path.parent.name))
            if class_name not in YOLO_CLASS_NAMES:
                logger.warning("RF-DETR specialist %s is not in harness taxonomy", class_name)
                continue

        metrics = manifest.get("best_metrics") or manifest.get("metrics") or {}
        map50 = _coerce_float(
            metrics.get("val/mAP_50")
            or metrics.get("mAP_50")
            or metrics.get("map50")
        )
        if map50 < min_map50:
            logger.info(
                "Skipping RF-DETR %s (mAP50 %.4f < floor %.4f)",
                class_name,
                map50,
                min_map50,
            )
            continue

        checkpoint = _repo_relative_or_absolute(
            str(
                manifest.get("best_checkpoint_path")
                or manifest_path.parent / "checkpoint_best_regular.pth"
            ),
            manifest_path,
        )
        if not checkpoint.exists():
            fallback = manifest_path.parent / "checkpoint_best_regular.pth"
            checkpoint = fallback if fallback.exists() else checkpoint
        if not checkpoint.exists():
            logger.warning("RF-DETR checkpoint missing for %s: %s", class_name, checkpoint)
            continue

        expected_sha = manifest.get("best_checkpoint_sha256")
        if multi_class:
            if not _is_sha256(expected_sha):
                logger.warning("Unified RF-DETR checkpoint is not hash-bound: %s", manifest_path)
                continue
            if _file_sha256(checkpoint).lower() != expected_sha.lower():
                logger.error("Unified RF-DETR checkpoint hash mismatch: %s", checkpoint)
                continue

        version = manifest.get("version") or "rfdetr"
        specs.append(RFDETRSpecialistSpec(
            class_name=class_name,
            class_id=YOLO_CLASS_NAMES.index(class_name),
            checkpoint_path=checkpoint,
            model_variant=str(manifest.get("model_variant") or "RFDETRMedium"),
            model_id=f"{manifest.get('slot') or class_name}:{version}" if multi_class else f"{class_name}:{version}",
            map50=map50,
            sha256=manifest.get("best_checkpoint_sha256"),
            emit_classes=tuple(emit) if multi_class else None,
            num_classes=int(manifest.get("num_classes") or 0) if multi_class else 0,
        ))

    # If any multi-class manifest contributes classes, and a single-class
    # specialist exists for one of the same classes, prefer the multi-class
    # manifest: it was trained on the newer consolidated corpus, and the
    # specialist checkpoints for these classes are older/lower-quality.
    multi_emit: set[str] = set()
    for spec in specs:
        if spec.emit_classes:
            multi_emit.update(spec.emit_classes)
    if multi_emit:
        specs = [
            s for s in specs
            if s.emit_classes or s.class_name not in multi_emit
        ]

    specs.sort(key=lambda spec: spec.map50, reverse=True)
    return specs


def _bbox_iou_xywh(a: List[float], b: List[float]) -> float:
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    ax2, ay2 = ax1 + aw, ay1 + ah
    bx2, by2 = bx1 + bw, by1 + bh
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    union = max(0.0, aw) * max(0.0, ah) + max(0.0, bw) * max(0.0, bh) - inter
    return inter / union if union > 0 else 0.0


def _bbox_overlap_min_xywh(a: List[float], b: List[float]) -> float:
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    ax2, ay2 = ax1 + aw, ay1 + ah
    bx2, by2 = bx1 + bw, by1 + bh
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    min_area = min(max(0.0, aw) * max(0.0, ah), max(0.0, bw) * max(0.0, bh))
    return inter / min_area if min_area > 0 else 0.0


def _bbox_center_distance_xywh(a: List[float], b: List[float]) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return math.hypot((ax + aw / 2.0) - (bx + bw / 2.0), (ay + ah / 2.0) - (by + bh / 2.0))


def _bbox_area_xywh(box: List[float]) -> float:
    if len(box) != 4:
        return 0.0
    return max(0.0, float(box[2])) * max(0.0, float(box[3]))


def _xyxy_to_xywh(box: List[float]) -> List[float]:
    x1, y1, x2, y2 = [float(value) for value in box[:4]]
    if x2 < x1:
        x1, x2 = x2, x1
    if y2 < y1:
        y1, y2 = y2, y1
    return [x1, y1, max(0.0, x2 - x1), max(0.0, y2 - y1)]


def _clamp_xywh(box: List[float], img_w: int, img_h: int) -> List[float]:
    x, y, w, h = [float(value) for value in box[:4]]
    x = max(0.0, min(float(img_w), x))
    y = max(0.0, min(float(img_h), y))
    w = max(1.0, min(float(img_w) - x, w))
    h = max(1.0, min(float(img_h) - y, h))
    return [x, y, w, h]


def _source_priority(source: str) -> int:
    if source == _GOLD_ROI_SOURCE:
        return 4
    if source == "rfdetr":
        return 3
    if source in {"yolo", "sahi_tile", "yolo_sahi"}:
        return 2
    return 1


def _detection_source_priority(detection: Mapping[str, Any]) -> int:
    proposal_sources = {
        str(source)
        for source in (detection.get("proposal_sources") or [])
        if source
    }
    source = str(detection.get("source", ""))
    if source == _GOLD_ROI_SOURCE or _GOLD_ROI_SOURCE in proposal_sources:
        return _source_priority(_GOLD_ROI_SOURCE)
    return _source_priority(source)


def _cover_geometry_variant() -> str:
    """Receipt tag for geometry settings that change routed boxes; '' when all are default."""
    from app.services.cover_footprint import _edge_snap_enabled, _scan_guard_enabled

    parts = []
    if _edge_snap_enabled():
        parts.append("edgesnap")
    if _scan_guard_enabled():
        parts.append("trust")
    margin = _cover_clip_margin()
    if margin is not None:
        parts.append(f"clip{int(round(margin * 1000))}e3")
    share = _cover_min_on_cover()
    if share is not None:
        parts.append(f"oncover{int(round(share * 100))}")
    floor = _min_region_score()
    if floor is not None:
        parts.append(f"minscore{int(round(floor * 10000)):04d}")
    floor_set = active_floor_set()
    if floor_set is not None:
        parts.append(floor_set.variant())
    return "_".join(parts)


def _region_score_hold(
    group: Mapping[str, Any],
    candidate_by_id: Mapping[str, Mapping[str, Any]],
    floor: Optional[float],
    floor_set: Optional[FloorSet] = None,
) -> Optional[Dict[str, Any]]:
    """Hold decision for a triage region whose best RF-DETR score is below its floor.

    With a ``floor_set`` active the floor is the region family's fitted floor, falling back to the
    global ``floor`` for a family the set does not name; without one it is ``floor`` alone (v1).
    """
    family_floor = floor_set.floor_for(group.get("family"), floor) if floor_set is not None else floor
    if family_floor is None:
        return None
    score = max(
        (float(candidate_by_id.get(member, {}).get("confidence") or 0.0)
         for member in group["member_ids"]),
        default=0.0,
    )
    if score >= family_floor:
        return None
    held = {"group_id": group["group_id"], "action": "hold", "reason": "below_region_score_floor",
            "region_score": round(score, 6), "policy": "region_score_floor.v1"}
    if floor_set is not None:
        held.update({
            "policy": REGION_FLOORS_POLICY, "floor": family_floor,
            "floor_family": floor_family(group.get("family")), "floors_set": floor_set.name,
        })
    return held


def _min_region_score() -> Optional[float]:
    """PREMIUM_MIN_REGION_SCORE: skip triage regions whose best RF-DETR score is below this; unset = off."""
    raw = os.getenv("PREMIUM_MIN_REGION_SCORE", "").strip()
    if not raw:
        return None
    try:
        return parse_score_floor(raw)
    except ValueError:
        logger.warning("Invalid PREMIUM_MIN_REGION_SCORE=%r; region score floor off", raw)
        return None


def _cover_min_on_cover() -> Optional[float]:
    """PREMIUM_COVER_MIN_ON_COVER: hold back boxes with less than this share on the cover; unset = off."""
    raw = os.getenv("PREMIUM_COVER_MIN_ON_COVER", "").strip()
    if not raw:
        return None
    try:
        return min(1.0, max(0.0, float(raw)))
    except ValueError:
        logger.warning("Invalid PREMIUM_COVER_MIN_ON_COVER=%r; off-cover share rule off", raw)
        return None


def _cover_clip_margin() -> Optional[float]:
    """PREMIUM_COVER_CLIP_MARGIN: trim kept boxes to the cover plus this fraction of its height; unset = off."""
    raw = os.getenv("PREMIUM_COVER_CLIP_MARGIN", "").strip()
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        logger.warning("Invalid PREMIUM_COVER_CLIP_MARGIN=%r; cover clipping off", raw)
        return None


class HarnessPipelineService(PremiumPipelineService):
    """Harness-backed pipeline service with the same API surface as PremiumPipelineService."""

    # Class-level defaults keep staged triage off for instances that bypass
    # __init__ (offline diagnostic tests build the service via object.__new__).
    _staged_triage_mode = "off"
    _staged_triage_ledger_dir = ""
    _staged_triage_head_path = ""
    _staged_triage_region_policy = "overlap"
    _cross_view_anchor = False
    _locked_cover_stages = False
    _staged_triage_encoder: "DINORegionEncoder | None" = None

    def __init__(self) -> None:
        super().__init__()
        self._crop_service = CropService()
        self._trust_assigner = TrustAssigner()
        self._proposal_detectors = _proposal_detector_names()
        self._staged_triage_mode = os.getenv("PREMIUM_STAGED_TRIAGE_MODE", "off").strip().lower()
        if self._staged_triage_mode not in {"off", "shadow", "active"}:
            raise ValueError("PREMIUM_STAGED_TRIAGE_MODE must be off, shadow, or active")
        self._staged_judge_images = os.getenv("PREMIUM_STAGED_JUDGE_IMAGES", "paired").strip().lower()
        if self._staged_judge_images not in {"local", "paired"}:
            raise ValueError("PREMIUM_STAGED_JUDGE_IMAGES must be paired or local")
        self._staged_triage_ledger_dir = os.getenv("PREMIUM_STAGED_TRIAGE_LEDGER_DIR", "").strip()
        self._staged_triage_head_path = os.getenv("PREMIUM_STAGED_TRIAGE_HEAD_PATH", "").strip()
        # "seed" = tight same-family regions locked on owner labels (2026-09-24).
        self._staged_triage_region_policy = (
            os.getenv("PREMIUM_STAGED_TRIAGE_REGION_POLICY", "overlap").strip().lower() or "overlap"
        )
        if self._staged_triage_region_policy not in {"overlap", "seed"}:
            raise ValueError("PREMIUM_STAGED_TRIAGE_REGION_POLICY must be overlap or seed")
        # Locked on owner labels 2026-09-24; both apply only in active staged triage.
        self._cross_view_anchor = _bool_env("PREMIUM_CROSS_VIEW_ANCHOR", False)
        self._locked_cover_stages = _bool_env("PREMIUM_LOCKED_COVER_STAGES", False)
        self._spine_side_from_gate = _bool_env(_spine_side_gate.SPINE_SIDE_FROM_GATE_ENV, False)
        self._staged_triage_encoder: DINORegionEncoder | None = None
        if self._staged_triage_mode != "off" and not self._staged_triage_ledger_dir:
            raise ValueError("staged triage requires PREMIUM_STAGED_TRIAGE_LEDGER_DIR")
        self._proposal_health_by_view: Dict[str, Dict[str, Dict[str, Any]]] = {}
        rfdetr_conf = _float_env("PREMIUM_RFDETR_CONF_THRESHOLD", 0.10)
        self._proposal_confidence_fallback = rfdetr_conf
        self._proposal_thresholds = _threshold_map_env(
            "PREMIUM_PROPOSAL_CONF_THRESHOLDS",
            _DEFAULT_CLASS_CONFIDENCE_THRESHOLDS,
        )
        self._review_confidence_fallback = _float_env(
            "PREMIUM_REVIEW_CANDIDATE_MIN_CONFIDENCE",
            0.20,
        )
        self._review_thresholds = _threshold_map_env(
            "PREMIUM_REVIEW_CANDIDATE_CONF_THRESHOLDS",
            self._proposal_thresholds,
        )
        self._proposal_geometry_snap_enabled = _bool_env(
            "PREMIUM_ENABLE_STRUCTURAL_GEOMETRY_SNAP",
            True,
        )
        self._proposal_geometry_snapper = None
        self._geometry_snap_metrics_by_view: Dict[str, Dict[str, Any]] = {}
        self._edge_border_sanity_filter_enabled = _bool_env(
            _EDGE_BORDER_SANITY_FILTER_ENV,
            False,
        )
        self._proposal_sanity_filter_config = current_harness_sanity_filter_config(
            enabled=self._edge_border_sanity_filter_enabled,
        )
        self._proposal_sanity_metrics_by_view: Dict[str, Dict[str, Any]] = {}
        self._cover_footprint_gate_enabled = (
            False if self._staged_triage_mode == "active"
            else _bool_env(_COVER_FOOTPRINT_GATE_ENV, True)
        )
        self._cover_footprint_service = CoverFootprintService()
        self._detector = YOLODetectorAgent(
            model_path=app_settings.YOLO_MODEL_PATH,
            confidence_threshold=self._detector_proposal_floor(),
            crop_service=self._crop_service,
        )
        self._detector._crop_service = self._crop_service
        detector_plan = _detector_plan(self._proposal_detectors, self._staged_triage_mode)
        self._rfdetr_specs = _load_rfdetr_specs() if detector_plan["local"] else []
        from app.harness.agents import MultiClassRFDETRAgent

        self._rfdetr_detectors = []
        for spec in self._rfdetr_specs:
            if spec.emit_classes:
                self._rfdetr_detectors.append(
                    MultiClassRFDETRAgent(
                        model_path=str(spec.checkpoint_path),
                        emit_class_names=list(spec.emit_classes),
                        num_classes=spec.num_classes,
                        confidence_threshold=self._proposal_threshold_for_class(spec.class_name),
                        crop_service=self._crop_service,
                        model_variant=spec.model_variant,
                        model_id=spec.model_id,
                    )
                )
            else:
                self._rfdetr_detectors.append(
                    RFDETRDetectorAgent(
                        model_path=str(spec.checkpoint_path),
                        target_class_name=spec.class_name,
                        target_class_id=spec.class_id,
                        confidence_threshold=self._proposal_threshold_for_class(spec.class_name),
                        crop_service=self._crop_service,
                        model_variant=spec.model_variant,
                        model_id=spec.model_id,
                    )
                )
        if detector_plan["remote"] is not None:
            self._rfdetr_detectors.append(detector_plan["remote"])
        self._lane_runtime = FamilyLaneRuntime(
            crop_service=self._crop_service,
            trust_assigner=self._trust_assigner,
        )
        if self._staged_triage_mode == "active":
            # Locked seed regions are already family-only; an explicit "off"
            # keeps production cross-family packets out of staged review.
            if self._lane_runtime._family_packet_mode != "off":
                self._lane_runtime._family_packet_mode = "active"
            self._lane_runtime._heuristics_mode = "observe"
            self._lane_runtime._pre_vlm_learned_pruning_mode = "off"
        if self._rfdetr_specs:
            logger.info(
                "Harness RF-DETR specialists enabled: %s",
                ", ".join(f"{s.class_name}={s.map50:.3f}" for s in self._rfdetr_specs),
            )
            logger.info(
                "Harness per-class proposal thresholds: %s",
                ", ".join(
                    f"{name}={value:.2f}"
                    for name, value in sorted(self._proposal_thresholds.items())
                ),
            )
            logger.info(
                "Harness per-class review thresholds: %s",
                ", ".join(
                    f"{name}={value:.2f}"
                    for name, value in sorted(self._review_thresholds.items())
                ),
            )

    def _detector_proposal_floor(self) -> float:
        candidates = [
            self._proposal_confidence_fallback,
            *self._proposal_thresholds.values(),
        ]
        return max(0.0, min(candidates) if candidates else self._proposal_confidence_fallback)

    def _proposal_threshold_for_class(self, class_name: str) -> float:
        return _class_threshold(
            class_name,
            self._proposal_thresholds,
            self._proposal_confidence_fallback,
        )

    def _review_threshold_for_class(self, class_name: str) -> float:
        return _class_threshold(
            class_name,
            self._review_thresholds,
            self._review_confidence_fallback,
        )

    def _vlm_reject_auto_prune_families(self) -> set[str]:
        raw = os.getenv(_VLM_REJECT_AUTO_PRUNE_FAMILIES_ENV)
        if raw is None:
            return set(_DEFAULT_VLM_REJECT_AUTO_PRUNE_FAMILIES)
        return {
            canonical_yolo_class_name(value.strip())
            for value in raw.split(",")
            if value.strip()
        }

    @staticmethod
    def _proposal_source_count(candidate: Mapping[str, Any]) -> int:
        raw_sources = list(candidate.get("proposal_sources") or [])
        raw_sources.extend(candidate.get("fused_member_sources") or [])
        if not raw_sources:
            source = str(candidate.get("source") or "").strip()
            if source:
                raw_sources.append(source)
        sources = {
            str(value).strip()
            for value in raw_sources
            if str(value or "").strip()
        }
        return max(
            int(candidate.get("proposal_source_count") or 0),
            len(sources),
        )

    def _vlm_reject_auto_prune_reason(
        self,
        candidate: Mapping[str, Any],
    ) -> Optional[str]:
        """Return the active policy reason when a judge reject may be set aside."""
        if not _bool_env(_VLM_REJECT_AUTO_PRUNE_ENV, True):
            return None
        if not candidate.get("vlm_rejected"):
            return None
        if not candidate.get("vlm_judge_attempted"):
            return None
        if str(candidate.get("vlm_verdict") or "").strip().lower() != "reject":
            return None
        class_name = canonical_yolo_class_name(
            str(candidate.get("class_name") or candidate.get("defect_type") or "")
        )
        if class_name not in self._vlm_reject_auto_prune_families():
            return None
        if (
            candidate.get("source") == _GOLD_ROI_SOURCE
            or _GOLD_ROI_SOURCE in (candidate.get("proposal_sources") or [])
            or candidate.get("independent_corroboration") is True
            or candidate.get("vlm_judge_critic_force_review")
            or candidate.get("vlm_prejudge_human_audit_required")
            or candidate.get("vlm_high_impact_missing_human_audit_required")
            or candidate.get("vlm_color_fading_human_audit_required")
        ):
            return None
        if (
            _bool_env(_VLM_REJECT_REQUIRE_SINGLE_SOURCE_ENV, True)
            and self._proposal_source_count(candidate) > 1
        ):
            return None
        return _VLM_REJECT_AUTO_PRUNE_POLICY_VERSION

    def _view_path_for_run(
        self,
        view_data: Mapping[str, Any],
        *,
        is_audit_single: bool,
    ) -> tuple[Path, bool]:
        if view_data.get("book_window_grading_blocked"):
            raise ValueError(
                "slab book-window crop is unavailable; full slab inference is disabled"
            )
        if view_data.get("intake_classification_blocked"):
            raise ValueError(
                "comic intake classification is unresolved; defect inference is disabled"
            )
        working_path_value = view_data.get("path")
        detector_path_value = view_data.get("detector_path")
        native_path_value = view_data.get("native_path") or view_data.get("original_path")
        if (
            is_audit_single
            and _bool_env(_AUDIT_NATIVE_IMAGES_ENV, False)
            and native_path_value
        ):
            native_path = Path(str(native_path_value))
            if native_path.exists():
                return native_path, True
        if detector_path_value:
            detector_path = Path(str(detector_path_value))
            if detector_path.exists():
                native_path = Path(str(native_path_value)) if native_path_value else None
                return detector_path, detector_path == native_path
        if working_path_value:
            working_path = Path(str(working_path_value))
            if working_path.exists():
                return working_path, False
        if native_path_value:
            native_path = Path(str(native_path_value))
            if native_path.exists():
                return native_path, True
        raise ValueError("view has no usable image path")

    def selected_view_identity_receipts(
        self,
        comic_id: str,
        view_slots: Iterable[str],
    ) -> Dict[str, Dict[str, Any]]:
        """Return identity receipts for exactly the pixels this harness will use.

        This is an opt-in preflight for paired evaluation.  It follows the
        same path-selection and decode conversion as ``_run_pipeline_inner``
        and returns hashes/metadata only—never the selected path or image
        bytes.  Callers use it before either arm invokes ``run_pipeline``.
        """

        session = self.get_session_if_exists(comic_id)
        if session is None or not isinstance(session.get("views"), Mapping):
            raise ValueError("No views uploaded for this comic")
        slots = tuple(view_slots)
        if not slots or len(slots) != len(set(slots)):
            raise ValueError("view_slots must be non-empty and unique")
        is_audit_single = session.get("job_mode") == _AUDIT_SINGLE_MODE
        receipts: Dict[str, Dict[str, Any]] = {}
        for view_name in slots:
            try:
                slot = ViewSlot(view_name)
            except ValueError as exc:
                raise ValueError(f"unknown view slot: {view_name}") from exc
            view_data = session["views"].get(slot.value)
            if not isinstance(view_data, Mapping):
                raise ValueError(f"No {slot.value} view uploaded for this comic")
            path, used_native_image = self._view_path_for_run(
                view_data,
                is_audit_single=is_audit_single,
            )
            with Image.open(path) as src:
                decoded = ImageOps.exif_transpose(src).convert("RGB").copy()
            receipts[slot.value] = {
                "selected_source_sha256": _file_sha256(path),
                "selected_pixel_sha256": image_pixel_sha256(decoded),
                "used_native_image": used_native_image,
                "resolution_mode": "native" if used_native_image else "working",
            }
        return receipts

    def _view_resolution_snapshot(
        self,
        view_data: Mapping[str, Any],
        image: Image.Image,
        *,
        used_native: bool,
    ) -> Dict[str, Any]:
        detector_w, detector_h = image.size
        working_w = int(view_data.get("working_width") or view_data.get("width") or detector_w)
        working_h = int(view_data.get("working_height") or view_data.get("height") or detector_h)
        native_w = int(view_data.get("native_width") or detector_w)
        native_h = int(view_data.get("native_height") or detector_h)
        snapshot = {
            "detector_width": detector_w,
            "detector_height": detector_h,
            "native_width": native_w,
            "native_height": native_h,
            "working_width": working_w,
            "working_height": working_h,
            "used_native": used_native,
            "resolution_mode": str(
                "native"
                if used_native
                else view_data.get("detector_resolution_mode") or "working"
            ),
        }
        for field in (
            "detector_source_width",
            "detector_source_height",
            "detector_scale",
            "detector_target_long_side",
            "detector_max_pixels",
            "estimated_sahi_slices",
        ):
            if field in view_data:
                snapshot[field] = view_data[field]
        return snapshot

    def _passes_proposal_threshold(self, detection: Dict[str, Any]) -> bool:
        class_name = str(detection.get("class_name", ""))
        threshold = self._proposal_threshold_for_class(class_name)
        confidence = _coerce_float(detection.get("confidence"))
        if confidence < threshold:
            return False
        detection["proposal_confidence_threshold"] = threshold
        return True

    def _gold_roi_detections_from_view_data(
        self,
        view_data: Mapping[str, Any],
        image: Image.Image,
        slot: ViewSlot,
    ) -> tuple[List[Dict[str, Any]], List[str]]:
        raw_proposals = view_data.get("gold_roi_proposals") or []
        if not raw_proposals:
            return [], []
        if not isinstance(raw_proposals, list):
            return [], [f"gold_roi_proposals for {slot.value} is not a list"]

        detections: List[Dict[str, Any]] = []
        warnings: List[str] = []
        for index, raw in enumerate(raw_proposals, start=1):
            if not isinstance(raw, Mapping):
                warnings.append(f"Skipping malformed gold_roi proposal {index} for {slot.value}")
                continue
            try:
                detections.append(
                    self._prepare_gold_roi_detection(raw, image, slot, index=index)
                )
            except ValueError as exc:
                warnings.append(f"Skipping gold_roi proposal {index} for {slot.value}: {exc}")
        return detections, warnings

    def paired_evaluation_vlm_execution_status(self) -> Dict[str, Any]:
        """Report whether this configured service could issue a VLM request.

        This read-only preflight exists for the paired-evaluation adapter.  It
        does not inspect credentials or contact a provider; the adapter blocks
        a provider-capable service because it has no paired-arm hard budget
        enforcement contract.
        """

        provider = str(getattr(app_settings, "PREMIUM_VLM_PROVIDER", "")).strip().lower()
        return {
            "vlm_provider_configured": provider,
            "vlm_execution_enabled": provider not in {"", "disabled", "none", "off"},
            # The harness can consult reference/appearance services outside
            # the VLM lane. This narrow preflight cannot certify network-free
            # execution, so the paired adapter must reject it by default.
            "network_free_verified": False,
        }

    def _prepare_gold_roi_detection(
        self,
        proposal: Mapping[str, Any],
        image: Image.Image,
        slot: ViewSlot,
        *,
        index: int,
    ) -> Dict[str, Any]:
        img_w, img_h = image.size
        raw_bbox = proposal.get("bbox") or []
        if not isinstance(raw_bbox, (list, tuple)) or len(raw_bbox) < 4:
            raise ValueError("missing bbox")
        try:
            values = [float(value) for value in raw_bbox[:4]]
        except (TypeError, ValueError) as exc:
            raise ValueError("bbox is not numeric") from exc

        bbox_format = str(proposal.get("bbox_format") or "yolo_normalized_xywh").lower()
        if bbox_format == "yolo_normalized_xywh":
            cx, cy, width, height = values
            bbox = [
                (cx - width / 2.0) * img_w,
                (cy - height / 2.0) * img_h,
                width * img_w,
                height * img_h,
            ]
        elif bbox_format in {"xywh", "image_xywh", "pixel_xywh"}:
            bbox = values
        elif bbox_format in {"xyxy", "image_xyxy", "pixel_xyxy"}:
            bbox = _xyxy_to_xywh(values)
        else:
            raise ValueError(f"unsupported bbox_format={bbox_format}")
        bbox = _clamp_xywh(bbox, img_w, img_h)

        class_name = _clean_diff_class_name(
            proposal.get("class_name")
            or proposal.get("family_id")
            or proposal.get("gold_roi_source_class")
        )
        if class_name not in YOLO_CLASS_NAMES:
            raise ValueError(f"unsupported class_name={class_name}")
        confidence = _coerce_float(proposal.get("confidence"), 0.99)
        source_index = proposal.get("gold_roi_source_index")
        detection_id = (
            str(proposal.get("detection_id"))
            if proposal.get("detection_id")
            else f"goldroi_{source_index or 'row'}_{index}"
        )
        prepared = {
            **dict(proposal),
            "bbox": bbox,
            "bbox_format": "xywh",
            "class_name": class_name,
            "class_id": self._class_id_for_name(class_name),
            "confidence": confidence,
            "detector_confidence": confidence,
            "source": _GOLD_ROI_SOURCE,
            "view": slot.value,
            "detection_id": detection_id,
            "proposal_only": True,
            "proposal_sources": [_GOLD_ROI_SOURCE],
            "proposal_source_count": 1,
            "consensus_sources": [_GOLD_ROI_SOURCE],
            "consensus_count": 1,
            "gold_roi_seeded": True,
            "gold_roi_bbox_format": bbox_format,
        }
        return prepared

    async def _detect_view(
        self,
        image: Image.Image,
        slot: ViewSlot,
        *,
        image_id: str = "",
        image_path: str | Path = "",
        arm: str = "",
        seeded_detections: Optional[Iterable[Dict[str, Any]]] = None,
        cover_footprint: Optional[CoverFootprintEvidence] = None,
        footprint_metrics_by_view: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> tuple[List[Dict[str, Any]], List[str]]:
        warnings: List[str] = []
        detections: List[Dict[str, Any]] = []
        cross_view_ctx = _CROSS_VIEW_CONTEXT.get()
        if (
            self._staged_triage_mode == "active"
            and cross_view_ctx is not None
            and slot.value in cross_view_ctx["anchored"]
        ):
            return [], [f"{slot.value} is judged through its flat view (cross-view anchor)"]
        active_footprint = cover_footprint or _COVER_FOOTPRINT_CONTEXT.get()
        active_footprint_metrics = (
            footprint_metrics_by_view
            if footprint_metrics_by_view is not None
            else _COVER_FOOTPRINT_METRICS_CONTEXT.get()
        )
        ledger_context = _PROPOSAL_LEDGER_CONTEXT.get() or {}
        ledger_image_id = image_id or str(ledger_context.get("image_id") or "")
        ledger_image_path = str(image_path or ledger_context.get("image_path") or "")
        ledger_arm = arm or str(ledger_context.get("arm") or "")
        diagnostic_run = _HARNESS_DIAGNOSTIC_RUN_CONTEXT.get()
        ledger_path = (
            diagnostic_run.ledger_path if diagnostic_run is not None else None
        )

        source_health: Dict[str, Dict[str, Any]] = {}
        triage_raw_predict: List[Dict[str, Any]] = []
        if {"rfdetr", "remote"} & self._proposal_detectors:
            if not self._rfdetr_detectors:
                warnings.append("RF-DETR specialists unavailable; using YOLO/SAHI fallback only")
                source_health["rfdetr"] = {
                    "attempted": False,
                    "succeeded": False,
                    "empty": False,
                    "failed": True,
                    "error": "no_configured_specialists",
                }
            for index, detector in enumerate(self._rfdetr_detectors, start=1):
                # Lightweight injected detectors used by local tests/previews
                # predate the model-id health contract.
                model_id = getattr(detector, "_model_id", f"specialist_{index}")
                source = f"rfdetr:{model_id}"
                if self._staged_triage_mode == "active":
                    raw_predict_rows = await detector.detect_raw(image, slot)
                    rows = []
                    model_sha = next(
                        (spec.sha256 for spec in self._rfdetr_specs
                         if spec.model_id == model_id),
                        None,
                    )
                    triage_raw_predict.extend(
                        _with_model_sha(prediction, model_sha)
                        for prediction in raw_predict_rows
                    )
                else:
                    raw_predict_rows = []
                capture_raw_predict = bool(
                    self._staged_triage_mode != "active"
                    and isinstance(detector, RFDETRDetectorAgent)
                    and (
                        self._staged_triage_mode == "shadow"
                        or (
                            diagnostic_run is not None
                            and diagnostic_run.capture_rfdetr_raw_predict
                        )
                    )
                )
                if capture_raw_predict:
                    rows, raw_predict_rows = await detector.detect_with_raw_predict(
                        image,
                        slot,
                    )
                    if self._staged_triage_mode == "shadow":
                        model_sha = next(
                            (spec.sha256 for spec in self._rfdetr_specs
                             if spec.model_id == model_id),
                            None,
                        )
                        triage_raw_predict.extend(
                            {**prediction, "model_sha256": model_sha or ""}
                            for prediction in raw_predict_rows
                        )
                    if diagnostic_run is not None and diagnostic_run.capture_rfdetr_raw_predict:
                        append_stage_ledger(
                            build_rfdetr_raw_predict_rows(
                                view=slot.value,
                                image=image,
                                predictions=raw_predict_rows,
                                model_id=str(model_id),
                                class_name=str(getattr(detector, "_target_class_name", "")),
                                predict_threshold=0.0,
                                production_confidence_floor=float(
                                    getattr(detector, "_confidence_threshold", 0.0)
                                ),
                                arm=ledger_arm or diagnostic_run.arm_id,
                                run_id=str(ledger_context.get("run_id") or diagnostic_run.run_id),
                            ),
                            path=ledger_path,
                            require_success=True,
                        )
                elif self._staged_triage_mode != "active":
                    rows = await detector.detect(image, slot)
                detections.extend(rows)
                health = detector_health(detector)
                outcome = str(health.get("outcome") or ("succeeded" if rows else "empty"))
                source_health[source] = {
                    "attempted": outcome != "not_attempted",
                    "succeeded": outcome == "succeeded",
                    "empty": outcome == "empty",
                    "failed": outcome == "failed",
                    "error": health.get("error"),
                    "proposal_count": int(
                        health.get("raw_predict_count") or health.get("proposal_count")
                        or len(raw_predict_rows) or len(rows)
                    ),
                }

        if self._staged_triage_mode != "active" and self._uses_yolo_fallback():
            rows = await self._detector.detect(image, slot)
            detections.extend(rows)
            health = detector_health(self._detector)
            outcome = str(health.get("outcome") or ("succeeded" if rows else "empty"))
            source_health["yolo_sahi"] = {
                "attempted": outcome != "not_attempted",
                "succeeded": outcome == "succeeded",
                "empty": outcome == "empty",
                "failed": outcome == "failed",
                "error": health.get("error"),
                "proposal_count": int(health.get("proposal_count") or len(rows)),
            }
        self._proposal_health_by_view_for_current_run()[slot.value] = source_health

        if self._staged_triage_mode == "active":
            return await self._route_active_triage(
                image=image, image_path=image_path, ledger_image_path=ledger_image_path,
                slot=slot, raw_predict=triage_raw_predict, source_health=source_health,
                seeded_detections=seeded_detections, warnings=warnings,
            )

        if self._staged_triage_mode == "shadow":
            try:
                await self._record_shadow_triage(
                    image=image, image_path=image_path, ledger_image_path=ledger_image_path,
                    slot=slot, raw_predict=triage_raw_predict, source_health=source_health,
                )
            except Exception:
                logger.exception("Staged visual triage shadow receipt failed for %s", slot.value)

        raw_detections = list(detections)
        thresholded_detections = [
            detection for detection in detections
            if self._passes_proposal_threshold(detection)
        ]
        sanity_detections = self._apply_proposal_sanity_filter(
            thresholded_detections,
            image,
            slot,
        )
        detections = list(sanity_detections)
        seeded_rows: List[Dict[str, Any]] = []
        if seeded_detections:
            seeded_rows = [dict(detection) for detection in seeded_detections]
            detections.extend(seeded_rows)
        fused_once = self._dedupe_detections(detections, image=image)
        geometry_snapped = self._apply_structural_geometry_snaps(fused_once, image, slot)
        selected = self._dedupe_detections(geometry_snapped, image=image)
        fused_final = list(selected)
        if active_footprint is not None:
            selected = self._apply_cover_footprint_gate(
                selected,
                active_footprint,
                slot,
                metrics_by_view=active_footprint_metrics,
            )
        cover_footprint_kept = list(selected)
        self._refresh_detection_crops(selected, image, slot)
        max_per_view = _int_env("PREMIUM_MAX_DETECTIONS_PER_VIEW", 0)
        if max_per_view > 0 and len(selected) > max_per_view:
            selected = selected[:max_per_view]
            warnings.append(
                f"Detector proposals capped at {max_per_view} for {slot.value}"
            )
        if diagnostics_enabled(ledger_path):
            annotate_diagnostic_candidates(selected, image=image, view=slot.value)
            append_stage_ledger(
                build_stage_ledger_rows(
                    view=slot.value,
                    image=image,
                    image_id=ledger_image_id,
                    image_path=ledger_image_path,
                    arm=(
                        ledger_arm
                        or os.getenv("PREMIUM_RUN_ARM", "").strip()
                        or os.getenv("PREMIUM_EXPERIMENT_ARM", "").strip()
                        or "production"
                    ),
                    run_id=str(ledger_context.get("run_id") or ""),
                    raw=[*raw_detections, *seeded_rows],
                    thresholded=[*thresholded_detections, *seeded_rows],
                    sanity_kept=[*sanity_detections, *seeded_rows],
                    fused_once=fused_once,
                    geometry_snapped=geometry_snapped,
                    fused_final=fused_final,
                    cover_footprint_kept=cover_footprint_kept,
                    detector_cap_kept=selected,
                ),
                path=ledger_path,
                require_success=diagnostic_run is not None,
            )
        return selected, warnings

    async def _record_shadow_triage(
        self, *, image: Image.Image, image_path: str | Path,
        ledger_image_path: str, slot: ViewSlot,
        raw_predict: List[Dict[str, Any]], source_health: Dict[str, Dict[str, Any]],
    ) -> None:
        source_hash = source_image_sha256(image_path, image)
        receipt = route_geometry(
            raw_predict, image_sha256=source_hash, image_size=image.size,
            policy=self._staged_triage_region_policy,
        )
        detector_manifest = self._detector_manifest()
        receipt.update({
            "view": slot.value, "image_path": ledger_image_path, "mode": "shadow",
            "source_health": source_health,
            "detector_manifest_sha256": hashlib.sha256(
                repr(detector_manifest).encode()
            ).hexdigest(),
        })
        if self._staged_triage_head_path:
            artifact_path = Path(self._staged_triage_head_path)
            receipt["model_artifact_sha256"] = (
                _file_sha256(artifact_path) if artifact_path.is_file()
                else hashlib.sha256(str(artifact_path).encode()).hexdigest()
            )
            artifact = load_validated_head(artifact_path)
            if artifact is None:
                receipt["visual_triage_status"] = "invalid_or_missing_head"
            elif not any(cell.get("validated") for cell in artifact["cells"].values()):
                receipt["visual_triage_status"] = "no_validated_cells"
            else:
                try:
                    supported_groups = [
                        group for group in receipt["groups"]
                        if (artifact["cells"].get(f"{group['family']}/{group['view']}") or {}).get(
                            "validated"
                        )
                    ]
                    if self._staged_triage_encoder is None:
                        self._staged_triage_encoder = DINORegionEncoder()
                    started = time.perf_counter()
                    features = await asyncio.to_thread(
                        self._staged_triage_encoder.encode, image, supported_groups
                    )
                    receipt["dino_backbone_revision"] = self._staged_triage_encoder.revision
                    if self._staged_triage_encoder.revision != artifact.get("backbone_revision"):
                        features = {}
                        receipt["visual_triage_status"] = "backbone_mismatch_pass_through"
                    else:
                        receipt["visual_triage_status"] = "complete"
                    receipt["visual_triage_elapsed_s"] = round(time.perf_counter() - started, 3)
                    receipt["visual_triage_decisions"] = [
                        {"group_id": group["group_id"], **triage_decision(
                            artifact, family=group["family"], view=group["view"],
                            features=features.get(group["group_id"]), shadow=True,
                        )}
                        for group in receipt["groups"]
                    ]
                except Exception as exc:
                    receipt["visual_triage_status"] = "error"
                    receipt["visual_triage_error"] = type(exc).__name__
        write_staged_triage_receipt(self._staged_triage_ledger_dir, receipt)

    async def _route_active_triage(
        self, *, image: Image.Image, image_path: str | Path,
        ledger_image_path: str, slot: ViewSlot,
        raw_predict: List[Dict[str, Any]], source_health: Dict[str, Dict[str, Any]],
        seeded_detections: Optional[List[Dict[str, Any]]], warnings: List[str],
    ) -> tuple[List[Dict[str, Any]], List[str]]:
        """Route every valid RF-DETR query through bounded same-family groups."""
        source_hash = source_image_sha256(image_path, image)
        anchor = await self._anchor_angled_view(image, slot, raw_predict, warnings)
        cover_stage = None
        grouping_rows = raw_predict
        spine_gate_read: Optional[Dict[str, Any]] = None
        spine_edge, spine_side_source = _FLAT_SPINE_EDGE.get(slot.value, "left"), "default"
        if self._locked_cover_stages:
            quad = self._locked_flat_cover_quad(slot, image)
            # The new cover rules only run on an outline with real background outside it;
            # full-bleed covers and inner-frame outlines keep the older stages only.
            footprint = _COVER_FOOTPRINT_CONTEXT.get()
            outline_ok = UNTRUSTED_OUTLINE not in str(getattr(footprint, "reason", "") or "")
            spine_edge = _FLAT_SPINE_EDGE.get(slot.value, "left")
            if self._spine_side_from_gate and slot.value == "back_flat":
                # An upside-down back has its binding on image-left; the gate reads the
                # captured image once and only moves the spine zone, nothing else.
                spine_gate_read = _spine_side_gate.read_gate(image)
                spine_edge, spine_side_source = _spine_side_gate.spine_edge_for(spine_gate_read, spine_edge)
            cover_stage = apply_cover_stages(
                raw_predict, quad, spine_edge,
                clip_margin=_cover_clip_margin() if outline_ok else None,
                min_on_cover=_cover_min_on_cover() if outline_ok else None,
            )
            grouping_rows = cover_stage["forward"]
        receipt = route_geometry(
            grouping_rows, image_sha256=source_hash, image_size=image.size,
            policy=self._staged_triage_region_policy,
        )
        receipt.update({
            "view": slot.value, "image_path": ledger_image_path, "mode": "active",
            "source_health": source_health,
            "detector_manifest_sha256": hashlib.sha256(
                repr(self._detector_manifest()).encode()
            ).hexdigest(),
        })
        artifact = None
        features: Dict[str, List[float]] = {}
        if self._staged_triage_head_path:
            artifact_path = Path(self._staged_triage_head_path)
            receipt["model_artifact_sha256"] = (
                _file_sha256(artifact_path) if artifact_path.is_file()
                else hashlib.sha256(str(artifact_path).encode()).hexdigest()
            )
            artifact = load_validated_head(artifact_path)
            if artifact is None:
                receipt["visual_triage_status"] = "invalid_or_missing_head_pass_through"
            elif any(cell.get("promoted") for cell in artifact["cells"].values()):
                try:
                    supported_groups = [
                        group for group in receipt["groups"]
                        if (artifact["cells"].get(f"{group['family']}/{group['view']}") or {}).get(
                            "promoted"
                        )
                    ]
                    if self._staged_triage_encoder is None:
                        self._staged_triage_encoder = DINORegionEncoder()
                    started = time.perf_counter()
                    features = await asyncio.to_thread(
                        self._staged_triage_encoder.encode, image, supported_groups
                    )
                    receipt["dino_backbone_revision"] = self._staged_triage_encoder.revision
                    if self._staged_triage_encoder.revision != artifact.get("backbone_revision"):
                        features = {}
                        receipt["visual_triage_status"] = "backbone_mismatch_pass_through"
                    else:
                        receipt["visual_triage_status"] = "complete"
                    receipt["visual_triage_elapsed_s"] = round(time.perf_counter() - started, 3)
                except Exception as exc:
                    receipt["visual_triage_status"] = "error_pass_through"
                    receipt["visual_triage_error"] = type(exc).__name__
                    features = {}
            else:
                receipt["visual_triage_status"] = "no_promoted_cells_pass_through"
        raw_by_id = {str(row.get("detection_id")): row for row in raw_predict}
        candidate_by_id = {row["candidate_id"]: row for row in receipt["candidates"]}
        selected: List[Dict[str, Any]] = []
        decisions = []
        score_floor = _min_region_score()
        floor_set = active_floor_set()
        for group in receipt["groups"]:
            held = _region_score_hold(group, candidate_by_id, score_floor, floor_set)
            if held is not None:
                decisions.append(held)
                continue
            decision = triage_decision(
                artifact, family=group["family"], view=group["view"],
                features=features.get(group["group_id"]),
            )
            decisions.append({"group_id": group["group_id"], **decision})
            if decision["action"] == "defer":
                continue
            representative = candidate_by_id[group["representative_id"]]
            source = raw_by_id[representative["source_detection_id"]]
            x1, y1, x2, y2 = group.get("region_bbox_xyxy") or group["union_bbox_xyxy"]
            bbox = [x1, y1, x2 - x1, y2 - y1]
            selected.append({
                **source, "detection_id": group["group_id"], "bbox": bbox,
                "staged_member_ids": group["member_ids"],
                "staged_representative_id": group["representative_id"],
                "staged_routing_action": decision["action"],
                "staged_routing_reason": decision["reason"],
                "staged_routing_policy": decision["policy"],
                "staged_region_policy": receipt["policy"],
                "staged_region_oversize": bool(group.get("oversize")),
            })
        if cover_stage is not None:
            for fused in cover_stage["fused_corners"]:
                representative = fused["members"][0]
                bbox = [float(value) for value in fused["bbox"]]
                selected.append({
                    **representative,
                    "detection_id": f"corner:{slot.value}:{fused['comic_corner']}",
                    "class_name": "corner_wear", "bbox": bbox,
                    "confidence": fused["peak_score"], "comic_corner": fused["comic_corner"],
                    "staged_member_ids": [m.get("detection_id") for m in fused["members"]],
                    "staged_representative_id": representative.get("detection_id"),
                    "staged_routing_action": "forward",
                    "staged_routing_reason": "locked_corner_fusion",
                    "staged_routing_policy": LOCKED_REGIONS_POLICY,
                    "staged_region_policy": LOCKED_REGIONS_POLICY,
                    "staged_region_oversize": False,
                })
            receipt["locked_cover_stages"] = {
                "status": cover_stage["status"], "policy": cover_stage["policy"],
                "forward_count": len(cover_stage["forward"]),
                "fused_corner_count": len(cover_stage["fused_corners"]),
                "dispositions": [
                    {**row, **{
                        key: raw_by_id.get(str(row.get("detection_id")), {}).get(key)
                        for key in ("class_name", "bbox", "confidence", "view")
                    }}
                    for row in cover_stage["dispositions"]
                ],
            }
        if anchor is not None:
            for detection in selected:
                self._attach_angled_crop(detection, anchor)
        ctx = _CROSS_VIEW_CONTEXT.get()
        if ctx is not None and slot.value in ctx["registrations"]:
            receipt["cross_view_anchor"] = ctx["registrations"][slot.value]
        if seeded_detections:
            selected.extend(dict(row) for row in seeded_detections)
        # Build from final group boxes (including fused corners and seeded rows).
        # The active path returns before the legacy detector's refresh.
        self._refresh_detection_crops(selected, image, slot)
        receipt["visual_triage_decisions"] = decisions
        receipt["forwarded_group_count"] = len(selected) - len(seeded_detections or [])
        if spine_gate_read is not None:
            receipt["spine_side_source"] = spine_side_source
            receipt["spine_side"] = spine_edge
            receipt["spine_side_gate"] = spine_gate_read
        receipt["deferred_group_count"] = sum(
            row["action"] == "defer" for row in decisions
        )
        receipt["deferred_qa_sample_policy"] = DEFERRAL_QA_SAMPLE_VERSION
        deferred_by_family: Dict[str, List[str]] = {}
        family_by_group = {group["group_id"]: group["family"] for group in receipt["groups"]}
        for row in decisions:
            if row["action"] == "defer":
                deferred_by_family.setdefault(family_by_group[row["group_id"]], []).append(
                    row["group_id"]
                )
        receipt["deferred_qa_sample_ids"] = sorted(
            group_id
            for ids in deferred_by_family.values()
            for group_id in deferred_qa_sample(ids)
        )
        receipt["local_descriptor_status"] = "unvalidated_worker_capacity_pass_through"
        if floor_set is not None:
            receipt["region_score_floors"] = floor_set.receipt(decisions)
        receipt["geometry_variant"] = _cover_geometry_variant()
        receipt["judge_images"] = self._staged_judge_images
        write_staged_triage_receipt(self._staged_triage_ledger_dir, receipt)
        return selected, warnings

    async def _raw_rfdetr_rows(self, image: Image.Image, slot: ViewSlot) -> List[Dict[str, Any]]:
        """Zero-floor RF-DETR rows for one image, as active staged triage collects them."""
        rows: List[Dict[str, Any]] = []
        for index, detector in enumerate(self._rfdetr_detectors, start=1):
            model_id = getattr(detector, "_model_id", f"specialist_{index}")
            model_sha = next(
                (spec.sha256 for spec in self._rfdetr_specs if spec.model_id == model_id), None,
            )
            rows.extend(
                {**prediction, "model_sha256": model_sha or ""}
                for prediction in await detector.detect_raw(image, slot)
            )
        return rows

    async def _anchor_angled_view(
        self, image: Image.Image, slot: ViewSlot,
        raw_predict: List[Dict[str, Any]], warnings: List[str],
    ) -> Optional[Dict[str, Any]]:
        """Pool the sibling angled photo's raw boxes into this flat view's coordinates.

        Registration maps angled pixels onto flat pixels by feature matching, so no
        cover corners are needed. On success the angled boxes join ``raw_predict``
        (projected, tagged with their source view) and the angled view is judged
        here instead of on its own; on failure the angled view runs independently.
        """
        ctx = _CROSS_VIEW_CONTEXT.get()
        pending = (ctx or {}).get("pending", {}).pop(slot.value, None)
        if not pending:
            return None
        angled_slot: ViewSlot = pending["angled_slot"]
        angled_image: Image.Image = pending["angled_image"]
        registration = await asyncio.to_thread(
            register_views,
            cv2.cvtColor(np.asarray(angled_image), cv2.COLOR_RGB2BGR),
            cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR),
        )
        if registration is None:
            ctx["registrations"][slot.value] = {
                "status": "registration_failed_independent_views",
                "angled_view": angled_slot.value, "policy": LOCKED_REGIONS_POLICY,
            }
            warnings.append(
                f"Cross-view anchor: {angled_slot.value} did not register to {slot.value}; "
                "judging it on its own"
            )
            return None
        angled_rows = await self._raw_rfdetr_rows(angled_image, angled_slot)
        for row in angled_rows:
            raw_predict.append({
                **row,
                "detection_id": f"{angled_slot.value}:{row.get('detection_id')}",
                "bbox": project_xywh(row["bbox"], registration["angled_to_flat"]),
                "view": slot.value,
                "source_view": angled_slot.value,
                "source_bbox": [float(value) for value in row["bbox"]],
            })
        ctx["anchored"].add(angled_slot.value)
        ctx["registrations"][slot.value] = {
            "status": "anchored", "angled_view": angled_slot.value,
            "angled_image_sha256": source_image_sha256("", angled_image),
            "matches": registration["matches"], "inliers": registration["inliers"],
            # An angled photo may be sideways. Keep the exact transformation used
            # for the pooled proposals so later human drawings share that frame.
            "angled_to_flat": registration["angled_to_flat"].tolist(),
            "angled_size": list(angled_image.size), "flat_size": list(image.size),
            "angled_raw_rows": len(angled_rows), "policy": LOCKED_REGIONS_POLICY,
        }
        return {**registration, "angled_image": angled_image, "angled_slot": angled_slot}

    def _attach_angled_crop(self, detection: Dict[str, Any], anchor: Dict[str, Any]) -> None:
        """Register the same area from the angled photo as an extra judge/describe image."""
        angled_image: Image.Image = anchor["angled_image"]
        box = project_xywh(detection["bbox"], anchor["flat_to_angled"])
        x1 = max(0.0, box[0])
        y1 = max(0.0, box[1])
        x2 = min(float(angled_image.width), box[0] + box[2])
        y2 = min(float(angled_image.height), box[1] + box[3])
        if x2 - x1 < 2 or y2 - y1 < 2:
            return
        crop = self._crop_service.extract(
            angled_image, [x1, y1, x2 - x1, y2 - y1], anchor["angled_slot"],
        )
        detection["judge_angled_crop_key"] = crop.key
        detection["cross_view_anchor"] = {
            "angled_view": anchor["angled_slot"].value,
            "angled_bbox": [x1, y1, x2 - x1, y2 - y1],
            "registration_inliers": anchor["inliers"],
            "policy": LOCKED_REGIONS_POLICY,
        }

    def _locked_flat_cover_quad(self, slot: ViewSlot, image: Image.Image):
        """Ordered cover corners for a flat view from the automatic footprint, else None."""
        if slot.value not in _FLAT_SPINE_EDGE:
            return None
        footprint = _COVER_FOOTPRINT_CONTEXT.get()
        polygon = getattr(footprint, "polygon_xy", None) if footprint is not None else None
        return order_cover_quad(polygon, image.size)

    def _apply_cover_footprint_gate(
        self,
        detections: List[Dict[str, Any]],
        footprint: CoverFootprintEvidence,
        slot: ViewSlot,
        *,
        metrics_by_view: Optional[Dict[str, Dict[str, Any]]] = None,
        only_unclassified: bool = False,
    ) -> List[Dict[str, Any]]:
        filtered, stats = apply_cover_footprint_gate(
            detections,
            footprint=footprint,
            enabled=self._cover_footprint_gate_enabled,
            only_unclassified=only_unclassified,
        )
        if metrics_by_view is not None:
            metrics_by_view[slot.value] = merge_cover_footprint_stats(
                metrics_by_view.get(slot.value),
                stats,
            )
        return filtered

    @staticmethod
    def _explicit_cover_polygon(
        view_data: Mapping[str, Any],
        *,
        detector_size: Optional[tuple[int, int]] = None,
    ) -> Optional[List[List[float]]]:
        """Return an explicit footprint in the detector image's coordinates.

        Book-window polygons are created from the resized working crop. Audit
        runs can intentionally use the native crop, so only polygons carrying
        their explicit source dimensions are rescaled here. Legacy/manual
        polygons without that provenance keep their existing interpretation.
        """
        for key in (
            "book_window_polygon",
            "cover_footprint_polygon",
            "cover_polygon",
        ):
            value = view_data.get(key)
            if isinstance(value, (list, tuple)) and len(value) >= 3:
                points: List[List[float]] = []
                for point in value:
                    if not isinstance(point, (list, tuple)) or len(point) < 2:
                        continue
                    try:
                        points.append([float(point[0]), float(point[1])])
                    except (TypeError, ValueError):
                        continue
                if len(points) >= 3:
                    if key == "cover_footprint_polygon":
                        source_size = view_data.get(
                            "cover_footprint_polygon_image_size"
                        )
                        if (
                            isinstance(source_size, (list, tuple))
                            and len(source_size) >= 2
                            and detector_size is not None
                        ):
                            try:
                                source_width = float(source_size[0])
                                source_height = float(source_size[1])
                                detector_width = float(detector_size[0])
                                detector_height = float(detector_size[1])
                            except (TypeError, ValueError):
                                source_width = source_height = 0.0
                                detector_width = detector_height = 0.0
                            if (
                                source_width > 0.0
                                and source_height > 0.0
                                and detector_width > 0.0
                                and detector_height > 0.0
                            ):
                                x_scale = detector_width / source_width
                                y_scale = detector_height / source_height
                                points = [
                                    [point[0] * x_scale, point[1] * y_scale]
                                    for point in points
                                ]
                    return points
        return None

    def _apply_proposal_sanity_filter(
        self,
        detections: List[Dict[str, Any]],
        image: Image.Image,
        slot: ViewSlot,
    ) -> List[Dict[str, Any]]:
        filtered, stats = apply_edge_border_sanity_filter(
            detections,
            image_size=image.size,
            config=self._proposal_sanity_filter_config,
        )
        metrics_by_view = _PROPOSAL_SANITY_METRICS_CONTEXT.get()
        if metrics_by_view is None:
            metrics_by_view = self._proposal_sanity_metrics_by_view
        metrics_by_view[slot.value] = stats.as_dict()
        return filtered

    def _geometry_snap_effective_enabled(self) -> bool:
        return bool(
            self._proposal_geometry_snap_enabled
            and self._proposal_geometry_snapper is not None
        )

    def _apply_structural_geometry_snaps(
        self,
        detections: List[Dict[str, Any]],
        image: Image.Image,
        slot: ViewSlot,
    ) -> List[Dict[str, Any]]:
        snapped, stats = apply_structural_proposal_snaps(
            detections,
            image=image,
            snapper=self._proposal_geometry_snapper,
            enabled=self._proposal_geometry_snap_enabled,
        )
        metrics_by_view = _GEOMETRY_SNAP_METRICS_CONTEXT.get()
        if metrics_by_view is None:
            metrics_by_view = self._geometry_snap_metrics_by_view
        metrics_by_view[slot.value] = {
            **stats.as_dict(),
            "requested": bool(self._proposal_geometry_snap_enabled),
            "snapper_available": self._proposal_geometry_snapper is not None,
            "effective_enabled": self._geometry_snap_effective_enabled(),
        }
        return snapped

    def _detector_manifest(self) -> List[List[Any]]:
        """What made the proposals, for the staged-triage receipt's name: the local models as before, then
        a detection service's models and floor set (M3, 3.4). Without the service's part, a photo graded
        with no detector and then remotely wrote two receipts under one name."""
        manifest: List[List[Any]] = [[spec.model_id, spec.sha256] for spec in self._rfdetr_specs]
        for detector in self._rfdetr_detectors:
            if getattr(detector, "_model_id", None) != "remote":
                continue
            manifest.extend(["remote", str(model.get("model_id")), str(model.get("sha256") or "")]
                            for model in getattr(detector, "last_models", []) or [])
            manifest.append(["remote-floors", str(getattr(detector, "last_floor_set", None) or "")])
        return manifest

    def _uses_yolo_fallback(self) -> bool:
        return any(
            name in self._proposal_detectors
            for name in ("yolo", "yolo_sahi", "sahi", "yolov26")
        )

    def _unhealthy_required_proposal_views(
        self,
        required_views: Iterable[str],
    ) -> List[str]:
        """Return required views where every configured source failed to run."""
        unavailable: List[str] = []
        for view in sorted(set(required_views)):
            health = self._proposal_health_by_view_for_current_run().get(view)
            # An injected detector used by a legacy test has no health record;
            # do not reinterpret that test seam as a detector outage.
            if health and not any(
                bool(source.get("succeeded")) or bool(source.get("empty"))
                for source in health.values()
            ):
                unavailable.append(view)
        return unavailable

    def _proposal_health_by_view_for_current_run(self) -> Dict[str, Dict[str, Dict[str, Any]]]:
        """Use task-local health during a live run; retain direct-test access."""
        active = _PROPOSAL_HEALTH_CONTEXT.get()
        return active if active is not None else self._proposal_health_by_view

    def _dedupe_detections(
        self,
        detections: Iterable[Dict[str, Any]],
        image: Image.Image | None = None,
    ) -> List[Dict[str, Any]]:
        ranked = sorted(
            detections,
            key=lambda d: (
                _detection_source_priority(d),
                _coerce_float(d.get("confidence")),
            ),
            reverse=True,
        )
        fused = fuse_same_view_proposals(
            ranked,
            bbox_format="xywh",
            iou_threshold=_WBF_IOU_THRESHOLD,
            overlap_min_threshold=_WBF_OVERLAP_MIN_THRESHOLD,
            image_width=image.size[0] if image is not None else None,
            image_height=image.size[1] if image is not None else None,
        )
        return [
            {
                **detection,
                "bbox": [float(value) for value in detection.get("bbox", [])[:4]],
            }
            for detection in fused
            if len(detection.get("bbox", [])[:4]) == 4
        ]

    def _refresh_detection_crops(
        self,
        detections: List[Dict[str, Any]],
        image: Image.Image,
        slot: ViewSlot,
    ) -> None:
        for detection in detections:
            detection.setdefault("detection_id", uuid.uuid4().hex[:10])
            detection["view"] = slot.value
            crop = self._crop_service.extract(image, detection["bbox"], slot)
            detection["crop_key"] = crop.key
            self._attach_qwen_codex_reviewer_sheets(detection, image, slot, crop)

    def _attach_qwen_codex_reviewer_sheets(
        self,
        detection: Dict[str, Any],
        image: Image.Image,
        slot: ViewSlot,
        crop: CropArtifact,
    ) -> None:
        if self._staged_triage_mode == "active" and self._staged_judge_images == "local":
            for role in ("context", "zoom"):
                detection.pop(f"judge_{role}_crop_key", None)
                detection.pop(f"vlm_packet_sha256_{role}", None)
            return
        if not _qwen_codex_reviewer_sheets_enabled():
            return
        bbox = [float(value) for value in detection.get("bbox", [])[:4]]
        if len(bbox) != 4:
            return
        class_name = str(detection.get("class_name") or "unknown")
        context_sheet = _context_reviewer_sheet(image, bbox, class_name, slot)
        zoom_sheet = _zoom_reviewer_sheet(crop, bbox, class_name, slot)
        context_sheet = _compact_qwen_codex_packet_image(context_sheet, packet_kind="context")
        zoom_sheet = _compact_qwen_codex_packet_image(zoom_sheet, packet_kind="zoom")
        if detection.get("staged_routing_action"):
            # Do not retain two full canvases per proposal for the life of the job.
            context_sheet = judge_wire_image(context_sheet)
            zoom_sheet = judge_wire_image(zoom_sheet)
        context_artifact = self._crop_service.register_image(
            context_sheet,
            slot,
            image_width=image.width,
            image_height=image.height,
            crop_xyxy=[0.0, 0.0, float(image.width), float(image.height)],
        )
        zoom_artifact = self._crop_service.register_image(
            zoom_sheet,
            slot,
            image_width=image.width,
            image_height=image.height,
            crop_xyxy=[float(value) for value in crop.crop_xyxy],
            context_ratio=crop.context_ratio,
        )
        detection["judge_context_crop_key"] = context_artifact.key
        detection["judge_zoom_crop_key"] = zoom_artifact.key
        # Packet identity for replay verification (2026-07-05 determinism
        # finding: regenerated sheets were same-size but not pixel-identical).
        detection["vlm_packet_sha256_context"] = context_artifact.content_sha256()
        detection["vlm_packet_sha256_zoom"] = zoom_artifact.content_sha256()

    def _attach_qwen_codex_reference_comparator_sheets(
        self,
        detections: List[Dict[str, Any]],
        image: Image.Image,
        slot: ViewSlot,
        clean_reference_path: str | Path | None,
        *,
        clean_reference_source: str | None = None,
    ) -> None:
        if not _qwen_codex_reviewer_sheets_enabled() or not clean_reference_path:
            return
        reference_path = Path(str(clean_reference_path))
        if not reference_path.exists():
            for detection in detections:
                detection["clean_reference_comparator_available"] = False
                detection["clean_reference_comparator_reason"] = "reference file missing"
            return
        try:
            with Image.open(reference_path) as src:
                reference = ImageOps.exif_transpose(src).convert("RGB").copy()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not open clean reference comparator image %s: %s", reference_path, exc)
            for detection in detections:
                detection["clean_reference_comparator_available"] = False
                detection["clean_reference_comparator_reason"] = f"reference open failed: {exc}"
            return

        reference_label = reference_path.name
        for detection in detections:
            bbox = [float(value) for value in detection.get("bbox", [])[:4]]
            if len(bbox) != 4:
                continue
            if _bbox_near_image_frame_for_reference(bbox, image.size):
                detection["clean_reference_comparator_available"] = False
                detection["clean_reference_comparator_reason"] = (
                    "candidate bbox is near the scan image frame; normalized clean-reference mapping is unreliable"
                )
                continue
            class_name = str(detection.get("class_name") or "unknown")
            sheet = _reference_comparator_sheet(
                image,
                reference,
                bbox,
                class_name,
                slot,
                reference_label=reference_label,
            )
            sheet = _compact_qwen_codex_packet_image(sheet, packet_kind="reference")
            artifact = self._crop_service.register_image(
                sheet,
                slot,
                image_width=image.width,
                image_height=image.height,
                crop_xyxy=[0.0, 0.0, float(image.width), float(image.height)],
            )
            detection["judge_reference_crop_key"] = artifact.key
            detection["clean_reference_comparator_available"] = True
            detection["clean_reference_path"] = str(reference_path)
            detection.setdefault(
                "clean_reference_source", clean_reference_source or "clean_reference_comparator"
            )
            detection.setdefault("clean_reference_reason", "Clean reference comparator available")

    def _class_id_for_name(self, class_name: str) -> int:
        return YOLO_CLASS_NAMES.index(class_name) if class_name in YOLO_CLASS_NAMES else -1

    def _prepare_reference_detection(
        self,
        detection: Dict[str, Any],
        image: Image.Image,
        slot: ViewSlot,
        *,
        id_prefix: str,
    ) -> Dict[str, Any]:
        img_w, img_h = image.size
        prepared = dict(detection)
        bbox = _clamp_xywh([float(value) for value in prepared.get("bbox", [])[:4]], img_w, img_h)
        crop = self._crop_service.extract(image, bbox, slot)
        class_name = str(prepared.get("class_name") or "surface_wear")
        try:
            class_id = int(prepared.get("class_id"))
        except (TypeError, ValueError):
            class_id = self._class_id_for_name(class_name)
        prepared.update(
            {
                "bbox": bbox,
                "class_name": class_name,
                "class_id": class_id,
                "confidence": _coerce_float(prepared.get("confidence"), 0.5),
                "view": slot.value,
                "crop_key": crop.key,
                "detection_id": prepared.get("detection_id") or f"{id_prefix}_{uuid.uuid4().hex[:10]}",
            }
        )
        self._attach_qwen_codex_reviewer_sheets(prepared, image, slot, crop)
        return prepared

    def _diff_detection_to_harness(
        self,
        diff: Dict[str, Any],
        img_w: int,
        img_h: int,
    ) -> Dict[str, Any]:
        raw_bbox = [float(value) for value in diff.get("bbox", [])[:4]]
        if not _finite_bbox(raw_bbox):
            raise ValueError("clean diff detection missing bbox")

        bbox_space = str(diff.get("bbox_space") or "").lower()
        fmt = str(diff.get("bbox_source_format") or "xyxy").lower()
        alignment_status = str(diff.get("alignment_status") or "").lower()
        if alignment_status in {
            "failed",
            "skipped",
            "alignment_failed",
            "low_quality",
            "resized",
        }:
            raise ValueError(f"clean diff alignment unusable: {alignment_status}")
        alignment_quality = diff.get("alignment_quality")
        if alignment_quality is not None:
            min_quality = _float_env(_CLEAN_DIFF_MIN_ALIGNMENT_QUALITY_ENV, 0.15)
            if _coerce_float(alignment_quality) < min_quality:
                raise ValueError(
                    "clean diff alignment below quality floor "
                    f"{_coerce_float(alignment_quality):.3f} < {min_quality:.3f}"
                )

        if bbox_space in {"image_xywh", "image_xywh_abs"}:
            bbox = raw_bbox
        elif bbox_space in {"image", "image_xyxy", "image_xyxy_abs"}:
            bbox = _xyxy_to_xywh(raw_bbox)
        elif bbox_space in {"v3_xyxy", "v3", "scaled_xyxy"}:
            source_w = _coerce_float(
                diff.get("coordinate_width")
                or diff.get("bbox_coordinate_width")
                or diff.get("source_width"),
            )
            source_h = _coerce_float(
                diff.get("coordinate_height")
                or diff.get("bbox_coordinate_height")
                or diff.get("source_height"),
            )
            if source_w <= 0.0 or source_h <= 0.0:
                raise ValueError("legacy clean diff bbox missing coordinate dimensions")
            scale_x = float(img_w) / source_w
            scale_y = float(img_h) / source_h
            scaled = [
                raw_bbox[0] * scale_x,
                raw_bbox[1] * scale_y,
                raw_bbox[2] * scale_x,
                raw_bbox[3] * scale_y,
            ]
            bbox = _xyxy_to_xywh(scaled)
        elif fmt == "xywh" and not bbox_space:
            # Legacy callers may still pass image-space xywh via bbox_source_format.
            bbox = raw_bbox
        else:
            raise ValueError(
                "clean diff bbox must declare image or coordinate-space metadata"
            )

        class_name = _clean_diff_class_name(
            diff.get("class_name") or diff.get("label") or diff.get("defect_type")
        )
        clamped_bbox = _clamp_xywh(bbox, img_w, img_h)
        return {
            **diff,
            "source_bbox": diff.get("source_bbox") or raw_bbox,
            "bbox": clamped_bbox,
            "bbox_space": "image_xywh",
            "bbox_source_format": "xywh",
            "class_name": class_name,
            "class_id": self._class_id_for_name(class_name),
            "confidence": _coerce_float(diff.get("confidence"), 0.5),
            "source": "clean_diff",
            "consensus_sources": ["clean_diff"],
            "consensus_count": 1,
            "clean_reference_available": True,
            "clean_reference_source": diff.get("clean_reference_source") or "clean_diff",
            "clean_reference_decision": diff.get("clean_reference_decision") or "confirms_physical_defect",
            "clean_reference_confidence": _coerce_float(diff.get("confidence"), 0.5),
            "clean_reference_reason": diff.get("evidence") or "Detected by clean-cover pixel comparison",
            "clean_reference_alignment_status": diff.get("alignment_status"),
            "clean_reference_alignment_quality": diff.get("alignment_quality"),
            "clean_reference_provenance": diff.get("clean_reference_provenance")
            or diff.get("provenance")
            or "clean_cover_diff",
        }

    def _merge_clean_diff_detections(
        self,
        detections: List[Dict[str, Any]],
        diff_detections: List[Dict[str, Any]],
        image: Image.Image,
        slot: ViewSlot,
    ) -> List[Dict[str, Any]]:
        if not diff_detections:
            return detections

        img_w, img_h = image.size
        merged = [dict(detection) for detection in detections]
        for raw_diff in diff_detections:
            try:
                diff = self._diff_detection_to_harness(raw_diff, img_w, img_h)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Skipping malformed clean-diff detection: %s", exc)
                continue

            best_idx = -1
            best_iou = 0.0
            best_any_idx = -1
            best_any_iou = 0.0
            best_any_overlap_min = 0.0
            diff_family = _family_key_for_class(str(diff.get("class_name", "")))
            for idx, candidate in enumerate(merged):
                if candidate.get("proposal_only"):
                    continue
                overlap = _bbox_iou_xywh(diff["bbox"], candidate.get("bbox", [0, 0, 0, 0]))
                overlap_min = _bbox_overlap_min_xywh(
                    diff["bbox"],
                    candidate.get("bbox", [0, 0, 0, 0]),
                )
                if (overlap_min, overlap) > (best_any_overlap_min, best_any_iou):
                    best_any_idx = idx
                    best_any_iou = overlap
                    best_any_overlap_min = overlap_min
                candidate_family = _family_key_for_class(
                    str(candidate.get("class_name", ""))
                )
                if candidate_family != diff_family:
                    continue
                if overlap > best_iou:
                    best_iou = overlap
                    best_idx = idx

            match_idx = -1
            match_iou = 0.0
            cross_family_match = False
            if best_idx >= 0 and best_iou >= _CLEAN_DIFF_MATCH_IOU_THRESHOLD:
                match_idx = best_idx
                match_iou = best_iou
            elif (
                best_any_idx >= 0
                and (
                    best_any_iou >= _CLEAN_DIFF_CROSS_FAMILY_IOU_THRESHOLD
                    or best_any_overlap_min >= _CLEAN_DIFF_CROSS_FAMILY_OVERLAP_MIN_THRESHOLD
                )
            ):
                match_idx = best_any_idx
                match_iou = best_any_iou
                cross_family_match = True

            if match_idx >= 0:
                candidate = merged[match_idx]
                sources = set(candidate.get("consensus_sources") or [candidate.get("source", "detector")])
                sources.add("clean_diff")
                candidate["consensus_sources"] = sorted(str(source) for source in sources if source)
                candidate["consensus_count"] = len(candidate["consensus_sources"])
                candidate["clean_diff_evidence"] = True
                candidate["matched_diff_class_name"] = diff.get("class_name")
                candidate["matched_diff_iou"] = round(match_iou, 4)
                if cross_family_match:
                    candidate["clean_diff_cross_family_match"] = True
                    candidate["matched_diff_overlap_min"] = round(best_any_overlap_min, 4)
                candidate["diff_stats"] = diff.get("diff_stats")
                candidate["clean_reference_available"] = True
                candidate["clean_reference_source"] = diff.get("clean_reference_source")
                candidate["clean_reference_decision"] = "confirms_physical_defect"
                candidate["clean_reference_confidence"] = diff.get("confidence")
                candidate["clean_reference_reason"] = diff.get("evidence") or "Overlaps clean-cover diff region"
                candidate["clean_reference_alignment_status"] = diff.get("clean_reference_alignment_status")
                candidate["clean_reference_alignment_quality"] = diff.get("clean_reference_alignment_quality")
                candidate["clean_reference_provenance"] = diff.get("clean_reference_provenance")
                if diff.get("homography_clean_to_scan") is not None:
                    candidate["homography_clean_to_scan"] = diff.get("homography_clean_to_scan")
                continue

            merged.append(
                self._prepare_reference_detection(
                    diff,
                    image,
                    slot,
                    id_prefix="clean_diff",
                )
            )
        return merged

    def _annotate_dino_tile_heat(
        self,
        detections: List[Dict[str, Any]],
        tile_heat_records: List[Dict[str, Any]],
        img_w: int,
        img_h: int,
    ) -> List[Dict[str, Any]]:
        if not tile_heat_records:
            return detections

        annotated: List[Dict[str, Any]] = []
        for detection in detections:
            enriched = dict(detection)
            heat = self._dino_heat_for_bbox(
                enriched.get("bbox"),
                tile_heat_records,
                img_w,
                img_h,
            )
            if heat:
                enriched.update(heat)
            annotated.append(enriched)
        return annotated

    @staticmethod
    def _dino_heat_for_bbox(
        bbox: Any,
        tile_heat_records: List[Dict[str, Any]],
        img_w: int,
        img_h: int,
    ) -> Dict[str, Any]:
        try:
            x, y, w, h = [float(value) for value in list(bbox)[:4]]
        except (TypeError, ValueError):
            return {}
        if img_w <= 0 or img_h <= 0 or w <= 0 or h <= 0:
            return {}

        det_norm = [
            max(0.0, min(1.0, x / img_w)),
            max(0.0, min(1.0, y / img_h)),
            max(0.0, min(1.0, w / img_w)),
            max(0.0, min(1.0, h / img_h)),
        ]
        if det_norm[2] <= 0 or det_norm[3] <= 0:
            return {}

        best_record: Dict[str, Any] | None = None
        best_rank: tuple[float, float, float, float] | None = None
        best_iou = 0.0
        best_overlap_min = 0.0
        for record in tile_heat_records:
            box = record.get("box") or record.get("bbox_norm") or record.get("bbox")
            try:
                x0, y0, x1, y1 = [
                    max(0.0, min(1.0, float(value)))
                    for value in list(box)[:4]
                ]
            except (TypeError, ValueError):
                continue
            if x1 <= x0 or y1 <= y0:
                continue
            tile_norm = [x0, y0, x1 - x0, y1 - y0]
            overlap_min = _bbox_overlap_min_xywh(det_norm, tile_norm)
            if overlap_min <= 0.0:
                continue
            iou_value = _bbox_iou_xywh(det_norm, tile_norm)
            score = _coerce_float(record.get("score"), 0.0)
            percentile = _coerce_float(record.get("percentile"), 0.0)
            rank = (score, percentile, overlap_min, iou_value)
            if best_rank is None or rank > best_rank:
                best_rank = rank
                best_record = record
                best_iou = iou_value
                best_overlap_min = overlap_min

        if best_record is None:
            return {}

        heat: Dict[str, Any] = {
            "dino_heat_score": _coerce_float(best_record.get("score"), 0.0),
            "dino_heat_percentile": _coerce_float(best_record.get("percentile"), 0.0),
            "dino_heat_overlap_min": round(best_overlap_min, 4),
            "dino_heat_iou": round(best_iou, 4),
        }
        tile_index = best_record.get("tile_index")
        if tile_index is not None:
            try:
                heat["dino_heat_tile_index"] = int(tile_index)
            except (TypeError, ValueError):
                pass
        for source_key, target_key in (
            ("dino_parent_tile_index", "dino_heat_parent_tile_index"),
            ("dino_patch_index", "dino_heat_patch_index"),
        ):
            value = best_record.get(source_key)
            if value is not None:
                try:
                    heat[target_key] = int(value)
                except (TypeError, ValueError):
                    pass
        return heat

    def _merge_dino_reference_evidence(
        self,
        detections: List[Dict[str, Any]],
        dino_detections: List[Dict[str, Any]],
    ) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        if not dino_detections:
            return detections, []

        merged = [dict(detection) for detection in detections]
        unmatched_dino: List[Dict[str, Any]] = []
        for dino in dino_detections:
            best_idx = -1
            best_iou = 0.0
            best_overlap_min = 0.0
            for idx, candidate in enumerate(merged):
                if candidate.get("proposal_only"):
                    continue
                iou_value = _bbox_iou_xywh(dino["bbox"], candidate.get("bbox", [0, 0, 0, 0]))
                overlap_min = _bbox_overlap_min_xywh(
                    dino["bbox"],
                    candidate.get("bbox", [0, 0, 0, 0]),
                )
                if (overlap_min, iou_value) > (best_overlap_min, best_iou):
                    best_idx = idx
                    best_iou = iou_value
                    best_overlap_min = overlap_min

            if (
                best_idx < 0
                or (
                    best_iou < _DINO_EVIDENCE_IOU_THRESHOLD
                    and best_overlap_min < _DINO_EVIDENCE_OVERLAP_MIN_THRESHOLD
                )
            ):
                unmatched_dino.append(dino)
                continue

            candidate = merged[best_idx]
            # Existence-evidence tier: a DINO overlap corroborates the detector
            # box for trust/audit purposes but never enters consensus_sources —
            # the grading consensus bar still requires a VLM verdict.
            candidate["dino_reference_evidence"] = True
            new_score = _coerce_float(dino.get("dino_anomaly_score"), 0.0)
            existing_score = _coerce_float(candidate.get("dino_anomaly_score"), 0.0)
            if candidate.get("matched_dino_iou") is not None and new_score <= existing_score:
                # A stronger DINO match already supplied this candidate's
                # evidence fields; the weaker overlap is still consumed.
                continue
            candidate["matched_dino_iou"] = round(best_iou, 4)
            candidate["matched_dino_overlap_min"] = round(best_overlap_min, 4)
            for key in (
                "dino_anomaly_rank",
                "dino_anomaly_score",
                "dino_anomaly_percentile",
                "dino_component_pad",
                "dino_model_id",
                "dino_proposal_mode",
                "dino_tile_count",
                "dino_tile_indices",
                "clean_reference_path",
            ):
                value = dino.get(key)
                if value is not None:
                    candidate[key] = value
        return merged, unmatched_dino

    def _prepare_dino_detections(
        self,
        dino_detections: List[Dict[str, Any]],
        image: Image.Image,
        slot: ViewSlot,
    ) -> List[Dict[str, Any]]:
        prepared: List[Dict[str, Any]] = []
        for detection in dino_detections:
            det = dict(detection)
            det.setdefault("proposal_only", True)
            det.setdefault("consensus_sources", ["dino_reference_delta"])
            det.setdefault("consensus_count", 1)
            det.setdefault("vlm_description", "DINO clean-reference anomaly proposal; needs downstream classification")
            prepared.append(
                self._prepare_reference_detection(
                    det,
                    image,
                    slot,
                    id_prefix="dino_ref",
                )
            )
        return prepared

    def _select_review_candidates(
        self,
        detections: Iterable[Dict[str, Any]],
        *,
        is_audit_single: bool = False,
    ) -> List[Dict[str, Any]]:
        detections = list(detections)
        if self._staged_triage_mode == "active":
            return sorted(
                detections,
                key=lambda det: _coerce_float(det.get("confidence")),
                reverse=True,
            )
        max_per_view = _int_env("PREMIUM_MAX_REVIEW_CANDIDATES_PER_VIEW", 24)

        def is_required_color_fading_review(det: Dict[str, Any]) -> bool:
            return bool(det.get("vlm_color_fading_human_audit_required"))

        def confidence(det: Dict[str, Any]) -> float:
            return _coerce_float(
                det.get("detector_confidence"),
                _coerce_float(det.get("confidence")),
            )

        def is_rebox_reclass(det: Dict[str, Any]) -> bool:
            return str(det.get("vlm_verdict") or "").strip() == _REBOX_RECLASS_VERDICT

        def passes_threshold(det: Dict[str, Any]) -> bool:
            if is_required_color_fading_review(det):
                det["review_confidence_threshold_bypassed"] = True
                det["review_confidence_bypass_reason"] = COLOR_FADING_REVIEW_REASON
                return True
            if is_audit_single and is_rebox_reclass(det):
                det["review_confidence_threshold_bypassed"] = True
                det["review_confidence_bypass_reason"] = _REBOX_RECLASS_VERDICT
                return True
            class_name = str(det.get("class_name", ""))
            threshold = self._review_threshold_for_class(class_name)
            if confidence(det) < threshold:
                return False
            det["review_confidence_threshold"] = threshold
            return True

        ranked = sorted(
            (det for det in detections if passes_threshold(det)),
            key=lambda det: (
                is_audit_single and is_rebox_reclass(det),
                confidence(det),
            ),
            reverse=True,
        )
        required = [det for det in ranked if is_required_color_fading_review(det)]
        optional = [det for det in ranked if not is_required_color_fading_review(det)]
        if max_per_view <= 0:
            return required
        if len(optional) <= max_per_view:
            return ranked

        selected: List[Dict[str, Any]] = []
        selected_ids: set[str] = set()
        by_class: Dict[str, List[Dict[str, Any]]] = {}
        for detection in optional:
            by_class.setdefault(str(detection.get("class_name", "")), []).append(detection)

        class_heads = sorted(
            (group[0] for group in by_class.values() if group),
            key=lambda det: (
                is_audit_single and is_rebox_reclass(det),
                confidence(det),
            ),
            reverse=True,
        )
        for detection in class_heads:
            selected.append(detection)
            selected_ids.add(str(detection.get("detection_id")))
            if len(selected) >= max_per_view:
                return [*required, *selected]

        for detection in optional:
            detection_id = str(detection.get("detection_id"))
            if detection_id in selected_ids:
                continue
            selected.append(detection)
            selected_ids.add(detection_id)
            if len(selected) >= max_per_view:
                break
        return [*required, *selected]

    def _rfdetr_model_versions(self) -> Dict[str, str]:
        versions: Dict[str, str] = {}
        for spec in self._rfdetr_specs:
            suffix = f":{spec.sha256[:12]}" if spec.sha256 else ""
            versions[spec.class_name] = f"{spec.model_id}{suffix}"
        return versions

    def _grade_eligible_defect(self, defect: DefectEvidence) -> bool:
        if (
            getattr(defect, "vlm_color_fading_human_audit_required", False)
            or getattr(defect, "vlm_color_fading_automated_grade_excluded", False)
        ):
            return False
        if self._is_rebox_reclass_review_candidate(defect):
            return False
        if (
            getattr(defect, "heuristic_active_rejected", False)
            or getattr(defect, "heuristic_rejected", False)
            or getattr(defect, "vlm_rejected", False)
        ):
            return False

        sources = {
            str(source)
            for source in (getattr(defect, "consensus_sources", None) or [])
            if source
        }
        consensus_count = int(getattr(defect, "consensus_count", 0) or len(sources))
        if consensus_count < 2:
            return False

        has_vlm = "vlm" in sources
        has_calibration_override = bool(
            getattr(defect, "vlm_required_missing_overridden", False)
            or getattr(defect, "audit_auto_accept", False)
            or "audit_calibration" in sources
        )
        if _bool_env(_REQUIRE_VLM_CONFIRMATION_ENV, True) and not (
            has_vlm or has_calibration_override
        ):
            return False

        non_reference_sources = sources - _REFERENCE_EVIDENCE_SOURCES
        return bool(non_reference_sources)

    def _detector_only_grade_fallback(
        self,
        active_defects: Iterable[DefectEvidence],
    ) -> List[DefectEvidence]:
        fallback: List[DefectEvidence] = []
        min_confidence = self._trust_assigner.config.min_yolo_only_conf
        max_per_view = max(1, _int_env(_DETECTOR_FALLBACK_MAX_PER_VIEW_ENV, 6))
        per_view_counts: Dict[str, int] = {}
        ranked = sorted(
            active_defects,
            key=lambda item: (
                bool(
                    getattr(item, "clean_diff_evidence", False)
                    or getattr(item, "dino_reference_evidence", False)
                    or (
                        set(getattr(item, "consensus_sources", None) or [])
                        & _REFERENCE_EVIDENCE_SOURCES
                    )
                ),
                float(getattr(item, "confidence", 0.0) or 0.0),
            ),
            reverse=True,
        )
        for defect in ranked:
            if (
                getattr(defect, "vlm_color_fading_human_audit_required", False)
                or getattr(defect, "vlm_color_fading_automated_grade_excluded", False)
            ):
                continue
            source = str(defect.detection_source or "detector")
            if source not in _DETECTOR_FALLBACK_SOURCES:
                continue
            if float(getattr(defect, "confidence", 0.0) or 0.0) < min_confidence:
                continue
            if (
                getattr(defect, "heuristic_active_rejected", False)
                or getattr(defect, "heuristic_rejected", False)
                or getattr(defect, "vlm_rejected", False)
            ):
                continue
            consensus_sources = {
                str(source_name)
                for source_name in (getattr(defect, "consensus_sources", None) or [])
            }
            if "vlm" in consensus_sources:
                continue
            non_reference_sources = consensus_sources - _REFERENCE_EVIDENCE_SOURCES
            if non_reference_sources and not (
                non_reference_sources & _DETECTOR_FALLBACK_SOURCES
                or source in _DETECTOR_FALLBACK_SOURCES
            ):
                continue
            view_key = str(getattr(defect, "view", "unknown"))
            if per_view_counts.get(view_key, 0) >= max_per_view:
                continue
            fallback.append(defect)
            per_view_counts[view_key] = per_view_counts.get(view_key, 0) + 1
        return fallback

    def _zero_confirm_review_top_k(self) -> int:
        return max(
            0,
            _int_env(
                _ZERO_CONFIRM_REVIEW_TOP_K_ENV,
                _ZERO_CONFIRM_DEFAULT_TOP_K,
            ),
        )

    def _human_review_budget_info(
        self,
        active_defects: Optional[Iterable[DefectEvidence]] = None,
        *,
        is_audit_single: bool = False,
    ) -> Dict[str, Any]:
        explicit_budget = os.getenv(_HUMAN_REVIEW_BUDGET_ENV)
        if explicit_budget is not None:
            return {
                "budget": max(0, _int_env(_HUMAN_REVIEW_BUDGET_ENV, 0)),
                "mode": "explicit",
                "audit_adaptive_reason": None,
                "audit_region_cluster_count": None,
                "audit_candidate_count": None,
                "audit_candidate_density_budget": None,
                "audit_candidates_per_slot": None,
                "floor": None,
                "cap": None,
            }

        default_budget = self._zero_confirm_review_top_k()
        if not is_audit_single or active_defects is None:
            return {
                "budget": default_budget,
                "mode": "fixed_default",
                "audit_adaptive_reason": None,
                "audit_region_cluster_count": None,
                "audit_candidate_count": None,
                "audit_candidate_density_budget": None,
                "audit_candidates_per_slot": None,
                "floor": None,
                "cap": None,
            }

        defects = list(active_defects)
        trusted_gold_audit = self._audit_has_gold_roi(defects)
        explicit_adaptive = _bool_env(_AUDIT_ADAPTIVE_BUDGET_ENV, False)
        if not trusted_gold_audit and not explicit_adaptive:
            return {
                "budget": default_budget,
                "mode": "audit_fixed_default",
                "audit_adaptive_reason": None,
                "audit_region_cluster_count": None,
                "audit_candidate_count": None,
                "audit_candidate_density_budget": None,
                "audit_candidates_per_slot": None,
                "floor": None,
                "cap": None,
            }

        floor = max(
            0,
            _int_env(_AUDIT_HUMAN_REVIEW_BUDGET_FLOOR_ENV, default_budget),
        )
        cap = max(
            floor,
            _int_env(
                _AUDIT_HUMAN_REVIEW_BUDGET_CAP_ENV,
                _AUDIT_HUMAN_REVIEW_DEFAULT_CAP,
            ),
        )
        region_clusters = self._cluster_review_regions(
            defect
            for defect in defects
            if self._adaptive_budget_region_candidate(defect)
        )
        candidate_count = sum(
            1 for defect in defects if self._adaptive_budget_region_candidate(defect)
        )
        cluster_count = len(region_clusters)
        candidates_per_slot = max(
            1.0,
            _float_env(
                _AUDIT_HUMAN_REVIEW_CANDIDATES_PER_SLOT_ENV,
                _AUDIT_HUMAN_REVIEW_DEFAULT_CANDIDATES_PER_SLOT,
            ),
        )
        candidate_density_budget = math.ceil(candidate_count / candidates_per_slot)
        return {
            "budget": min(cap, max(floor, cluster_count, candidate_density_budget)),
            "mode": "audit_adaptive",
            "audit_adaptive_reason": (
                "gold_roi" if trusted_gold_audit else "env_opt_in"
            ),
            "audit_region_cluster_count": cluster_count,
            "audit_candidate_count": candidate_count,
            "audit_candidate_density_budget": candidate_density_budget,
            "audit_candidates_per_slot": candidates_per_slot,
            "floor": floor,
            "cap": cap,
        }

    def _remaining_human_review_budget(
        self,
        active_defects: Iterable[DefectEvidence],
        budget: int,
    ) -> int:
        used = sum(1 for defect in active_defects if defect.needs_human_review)
        return max(0, budget - used)

    def _append_human_review_reason(self, defect: DefectEvidence, reason: str) -> None:
        if reason not in defect.human_review_reason_codes:
            defect.human_review_reason_codes.append(reason)

    def _defect_bbox(self, defect: DefectEvidence) -> List[float]:
        values = [float(value) for value in (getattr(defect, "bbox", None) or [])[:4]]
        return values if len(values) == 4 else []

    def _same_review_region(
        self,
        left: DefectEvidence,
        right: DefectEvidence,
        overlap_min_threshold: Optional[float] = None,
    ) -> bool:
        left_group = str(getattr(left, "consensus_group_id", "") or "")
        right_group = str(getattr(right, "consensus_group_id", "") or "")
        if left_group and left_group == right_group:
            return True
        left_box = self._defect_bbox(left)
        right_box = self._defect_bbox(right)
        if len(left_box) != 4 or len(right_box) != 4:
            return False
        threshold = (
            self._rejected_region_cluster_overlap_min()
            if overlap_min_threshold is None
            else overlap_min_threshold
        )
        if _bbox_overlap_min_xywh(left_box, right_box) >= threshold:
            return True
        return _bbox_center_distance_xywh(left_box, right_box) <= 35.0

    def _cluster_review_regions(
        self,
        defects: Iterable[DefectEvidence],
    ) -> List[List[DefectEvidence]]:
        clusters: List[List[DefectEvidence]] = []
        for defect in defects:
            placed = False
            for cluster in clusters:
                if any(self._same_review_region(defect, existing) for existing in cluster):
                    cluster.append(defect)
                    placed = True
                    break
            if not placed:
                clusters.append([defect])
        return clusters

    def _adaptive_budget_region_candidate(self, defect: DefectEvidence) -> bool:
        if getattr(defect, "grade_eligible", False):
            return False
        if (
            getattr(defect, "heuristic_rejected", False)
            or getattr(defect, "heuristic_active_rejected", False)
        ):
            return False
        return True

    def _audit_has_gold_roi(self, defects: Iterable[DefectEvidence]) -> bool:
        return any(self._is_gold_roi_defect(defect) for defect in defects)

    def _gate_surface_defects(
        self,
        defects: Iterable[DefectEvidence],
    ) -> List[DefectEvidence]:
        return [
            defect
            for defect in defects
            if defect.needs_human_review or bool(getattr(defect, "grade_eligible", False))
        ]

    def _region_already_surfaced(
        self,
        defect: DefectEvidence,
        surfaced_defects: Iterable[DefectEvidence],
    ) -> bool:
        return any(self._same_review_region(defect, existing) for existing in surfaced_defects)

    def _review_zone_keys(self, defect: DefectEvidence) -> List[str]:
        zones = {
            str(getattr(zone, "value", zone))
            for zone in (getattr(defect, "proximity_zones", None) or [])
        }
        ordered = [zone for zone in _REVIEW_ZONE_DIVERSITY_ORDER if zone in zones]
        if ordered:
            return ordered
        return ["center"] if "center" in zones else ["unknown"]

    def _order_review_items_by_zone_diversity(
        self,
        items: Iterable[Any],
        *,
        representative_fn: Any,
        rank_fn: Any,
    ) -> List[Any]:
        ranked_items = sorted(
            list(items),
            key=lambda item: rank_fn(representative_fn(item)),
            reverse=True,
        )
        remaining = list(ranked_items)
        ordered: List[Any] = []
        selected_ids: set[int] = set()

        for zone in _REVIEW_ZONE_DIVERSITY_ORDER:
            zone_items = [
                item
                for item in remaining
                if id(item) not in selected_ids
                and zone in self._review_zone_keys(representative_fn(item))
            ]
            if not zone_items:
                continue
            best_item = max(
                zone_items,
                key=lambda item: rank_fn(representative_fn(item)),
            )
            ordered.append(best_item)
            selected_ids.add(id(best_item))

        ordered.extend(item for item in remaining if id(item) not in selected_ids)
        return ordered

    def _judge_disagreement_priority(self, defect: DefectEvidence) -> int:
        parts = [
            str(getattr(defect, "vlm_description", "") or ""),
            str(getattr(defect, "vlm_visual_evidence", "") or ""),
            str(getattr(defect, "vlm_arbitration_reason", "") or ""),
            str(getattr(defect, "vlm_critic_reason", "") or ""),
            str(getattr(defect, "vlm_critic_visual_evidence", "") or ""),
            " ".join(str(reason) for reason in (defect.vlm_review_reasons or [])),
        ]
        text = " ".join(parts).lower()
        priority = 0
        if "possible physical damage" in text:
            priority += 2
        if "critic" in text and ("reject" in text or "routed to review" in text):
            priority += 1
        if self._is_rebox_reclass_review_candidate(defect):
            priority += 1
        return priority

    def _is_rebox_reclass_review_candidate(self, defect: DefectEvidence) -> bool:
        return (
            str(getattr(defect, "vlm_verdict", "") or "").strip()
            == _REBOX_RECLASS_VERDICT
        )

    def _rebox_reclass_candidate_rank(
        self,
        defect: DefectEvidence,
    ) -> tuple[Any, ...]:
        return (
            self._judge_disagreement_priority(defect),
            _bbox_area_xywh(self._defect_bbox(defect)),
            self._zero_confirm_zone_score(defect),
            float(getattr(defect, "confidence", 0.0) or 0.0),
        )

    def _rank_rebox_reclass_reviews(
        self,
        active_defects: Iterable[DefectEvidence],
    ) -> List[DefectEvidence]:
        candidates = [
            defect
            for defect in active_defects
            if self._is_rebox_reclass_review_candidate(defect)
            and not defect.needs_human_review
            and not getattr(defect, "vlm_rejected", False)
            and not getattr(defect, "heuristic_rejected", False)
            and not getattr(defect, "heuristic_active_rejected", False)
        ]
        return sorted(
            candidates,
            key=self._rebox_reclass_candidate_rank,
            reverse=True,
        )

    def _rebox_reclass_representative(
        self,
        cluster: List[DefectEvidence],
    ) -> DefectEvidence:
        return max(cluster, key=self._rebox_reclass_candidate_rank)

    def _surface_rebox_reclass_reviews(
        self,
        active_defects: Iterable[DefectEvidence],
        *,
        budget: int,
        is_audit_single: bool,
    ) -> Dict[str, Any]:
        defects = list(active_defects)
        if not is_audit_single:
            return {
                "enabled": False,
                "candidate_count": 0,
                "selected_count": 0,
                "suppressed_count": 0,
                "by_class": {},
            }

        candidates = self._rank_rebox_reclass_reviews(defects)
        clusters = self._order_review_items_by_zone_diversity(
            self._cluster_review_regions(candidates),
            representative_fn=self._rebox_reclass_representative,
            rank_fn=self._rebox_reclass_candidate_rank,
        )
        remaining = self._remaining_human_review_budget(defects, budget)
        selected: List[DefectEvidence] = []
        selected_by_class: Dict[str, int] = {}
        redundant_count = 0
        for cluster in clusters:
            if len(selected) >= remaining:
                break
            representative = self._rebox_reclass_representative(cluster)
            if self._region_already_surfaced(
                representative,
                self._gate_surface_defects(defects),
            ):
                redundant_count += 1
                continue
            selected.append(representative)
            representative.needs_human_review = True
            self._append_human_review_reason(
                representative,
                _REBOX_RECLASS_REVIEW_REASON,
            )
            class_name = canonical_yolo_class_name(representative.defect_type)
            selected_by_class[class_name] = selected_by_class.get(class_name, 0) + 1

        return {
            "enabled": True,
            "candidate_count": len(candidates),
            "cluster_count": len(clusters),
            "selected_count": len(selected),
            "suppressed_count": max(0, len(candidates) - len(selected)),
            "redundant_region_count": redundant_count,
            "by_class": selected_by_class,
        }

    def _zero_confirm_zone_score(self, defect: DefectEvidence) -> int:
        class_name = canonical_yolo_class_name(getattr(defect, "defect_type", ""))
        priors = _ZERO_CONFIRM_ZONE_PRIORS.get(class_name, set())
        if not priors:
            return 0
        zones = {
            str(getattr(zone, "value", zone))
            for zone in (getattr(defect, "proximity_zones", None) or [])
        }
        return 1 if zones & priors else 0

    def _rank_zero_confirm_review_candidates(
        self,
        active_defects: Iterable[DefectEvidence],
    ) -> List[DefectEvidence]:
        ranked = sorted(
            enumerate(active_defects),
            key=lambda item: (
                canonical_yolo_class_name(item[1].defect_type)
                in _ZERO_CONFIRM_PROTECTED_CLASSES,
                self._zero_confirm_zone_score(item[1]),
                float(getattr(item[1], "confidence", 0.0) or 0.0),
                -item[0],
            ),
            reverse=True,
        )
        return [defect for _, defect in ranked]

    def _rank_zero_confirm_review_candidates_for_audit(
        self,
        active_defects: Iterable[DefectEvidence],
    ) -> List[DefectEvidence]:
        return self._order_review_items_by_zone_diversity(
            self._rank_zero_confirm_review_candidates(active_defects),
            representative_fn=lambda defect: defect,
            rank_fn=lambda defect: (
                canonical_yolo_class_name(defect.defect_type)
                in _ZERO_CONFIRM_PROTECTED_CLASSES,
                self._zero_confirm_zone_score(defect),
                float(getattr(defect, "confidence", 0.0) or 0.0),
            ),
        )

    def _rejected_region_review_enabled(self, *, is_audit_single: bool) -> bool:
        return is_audit_single and _bool_env(_REJECTED_REGION_REVIEW_ENV, True)

    def _rejected_region_cluster_overlap_min(self) -> float:
        return max(
            0.0,
            min(
                1.0,
                _float_env(
                    _REJECTED_REGION_CLUSTER_OVERLAP_MIN_ENV,
                    _REJECTED_REGION_DEFAULT_CLUSTER_OVERLAP_MIN,
                ),
            ),
        )

    def _rejected_region_corroborated(self, defect: DefectEvidence) -> bool:
        class_name = canonical_yolo_class_name(defect.defect_type)
        candidate = {
            "class_name": class_name,
            "source": defect.detection_source,
            "proposal_sources": defect.proposal_sources,
            "proposal_source_count": defect.proposal_source_count,
            "fused_member_sources": defect.fused_member_sources,
            "independent_corroboration": defect.independent_corroboration,
            "vlm_judge_attempted": defect.vlm_judge_attempted,
            "vlm_verdict": defect.vlm_verdict,
            "vlm_rejected": defect.vlm_rejected,
            "vlm_color_fading_human_audit_required": (
                defect.vlm_color_fading_human_audit_required
            ),
        }
        if self._vlm_reject_auto_prune_reason(candidate) is not None:
            return False
        # Tear/chip and foxing are explicit holdouts because the live human
        # audit contradicted every sampled VLM reject for both families.
        return (
            class_name in _VLM_REJECT_HUMAN_REVIEW_HOLDOUT_FAMILIES
            or class_name in _ZERO_CONFIRM_PROTECTED_CLASSES
            or self._zero_confirm_zone_score(defect) > 0
            or self._judge_disagreement_priority(defect) > 0
        )

    def _is_rejected_region_candidate(
        self,
        defect: DefectEvidence,
        *,
        trusted_gold_audit: bool = False,
    ) -> bool:
        if not (
            getattr(defect, "vlm_rejected", False)
            and not getattr(defect, "heuristic_rejected", False)
            and not getattr(defect, "heuristic_active_rejected", False)
            and not self._is_gold_roi_defect(defect)
        ):
            return False
        return trusted_gold_audit or self._rejected_region_corroborated(defect)

    def _same_rejected_region(
        self,
        left: DefectEvidence,
        right: DefectEvidence,
        overlap_min_threshold: float,
    ) -> bool:
        return self._same_review_region(left, right, overlap_min_threshold)

    def _rejected_region_candidate_rank(self, defect: DefectEvidence) -> tuple[Any, ...]:
        class_name = canonical_yolo_class_name(getattr(defect, "defect_type", ""))
        return (
            class_name in _ZERO_CONFIRM_PROTECTED_CLASSES,
            self._zero_confirm_zone_score(defect),
            _bbox_area_xywh(self._defect_bbox(defect)),
            float(getattr(defect, "confidence", 0.0) or 0.0),
        )

    def _cluster_rejected_region_candidates(
        self,
        active_defects: Iterable[DefectEvidence],
        *,
        trusted_gold_audit: bool = False,
    ) -> List[List[DefectEvidence]]:
        overlap_min_threshold = self._rejected_region_cluster_overlap_min()
        candidates = sorted(
            (
                defect
                for defect in active_defects
                if self._is_rejected_region_candidate(
                    defect,
                    trusted_gold_audit=trusted_gold_audit,
                )
                and not defect.needs_human_review
            ),
            key=self._rejected_region_candidate_rank,
            reverse=True,
        )
        clusters: List[List[DefectEvidence]] = []
        for candidate in candidates:
            placed = False
            for cluster in clusters:
                if any(
                    self._same_rejected_region(candidate, existing, overlap_min_threshold)
                    for existing in cluster
                ):
                    cluster.append(candidate)
                    placed = True
                    break
            if not placed:
                clusters.append([candidate])
        return self._order_review_items_by_zone_diversity(
            clusters,
            representative_fn=self._rejected_region_representative,
            rank_fn=self._rejected_region_candidate_rank,
        )

    def _rejected_region_representative(
        self,
        cluster: List[DefectEvidence],
    ) -> DefectEvidence:
        if len(cluster) == 1:
            return cluster[0]

        def centrality(defect: DefectEvidence) -> float:
            defect_box = [float(value) for value in (defect.bbox or [])[:4]]
            if len(defect_box) != 4:
                return 0.0
            total = 0.0
            for other in cluster:
                other_box = [float(value) for value in (other.bbox or [])[:4]]
                if len(other_box) == 4:
                    total += _bbox_overlap_min_xywh(defect_box, other_box)
            return total / max(1, len(cluster) - 1)

        return max(
            cluster,
            key=lambda defect: (
                centrality(defect),
                *self._rejected_region_candidate_rank(defect),
            ),
        )

    def _mark_rejected_region_for_human_review(
        self,
        representative: DefectEvidence,
        cluster: List[DefectEvidence],
    ) -> None:
        representative.needs_human_review = True
        self._append_human_review_reason(representative, _REJECTED_REGION_REVIEW_REASON)
        existing_reasons = list(representative.vlm_review_reasons or [])
        cluster_id = str(representative.consensus_group_id or representative.id)
        existing_reasons.append(
            f"rejected_region_cluster={cluster_id}; size={len(cluster)}"
        )
        seen = set(existing_reasons)
        for defect in cluster:
            if defect is representative:
                continue
            description = str(defect.vlm_description or "").strip()
            if not description:
                continue
            summary = (
                f"cluster_rejection: {defect.defect_type}"
                f":{defect.origin_detection_id or defect.id}: {description[:220]}"
            )
            if summary not in seen:
                existing_reasons.append(summary)
                seen.add(summary)
            if len(existing_reasons) >= 6:
                break
        representative.vlm_review_reasons = existing_reasons

    def _surface_rejected_region_reviews(
        self,
        active_defects: Iterable[DefectEvidence],
        *,
        budget: int,
        is_audit_single: bool,
    ) -> Dict[str, Any]:
        defects = list(active_defects)
        if not self._rejected_region_review_enabled(is_audit_single=is_audit_single):
            return {
                "enabled": False,
                "cluster_count": 0,
                "candidate_count": 0,
                "selected_count": 0,
                "suppressed_count": 0,
                "uncorroborated_count": 0,
                "by_class": {},
            }

        trusted_gold_audit = self._audit_has_gold_roi(defects)
        uncorroborated_count = sum(
            1
            for defect in defects
            if getattr(defect, "vlm_rejected", False)
            and not getattr(defect, "heuristic_rejected", False)
            and not getattr(defect, "heuristic_active_rejected", False)
            and not self._is_gold_roi_defect(defect)
            and not self._rejected_region_corroborated(defect)
        )
        clusters = self._cluster_rejected_region_candidates(
            defects,
            trusted_gold_audit=trusted_gold_audit,
        )
        remaining = self._remaining_human_review_budget(defects, budget)
        selected_clusters: List[List[DefectEvidence]] = []
        selected_by_class: Dict[str, int] = {}
        redundant_count = 0
        for cluster in clusters:
            if len(selected_clusters) >= remaining:
                break
            representative = self._rejected_region_representative(cluster)
            if self._region_already_surfaced(
                representative,
                self._gate_surface_defects(defects),
            ):
                redundant_count += 1
                continue
            selected_clusters.append(cluster)
            self._mark_rejected_region_for_human_review(representative, cluster)
            class_name = canonical_yolo_class_name(representative.defect_type)
            selected_by_class[class_name] = selected_by_class.get(class_name, 0) + 1

        return {
            "enabled": True,
            "cluster_count": len(clusters),
            "candidate_count": sum(len(cluster) for cluster in clusters),
            "selected_count": len(selected_clusters),
            "suppressed_count": max(0, len(clusters) - len(selected_clusters)),
            "redundant_region_count": redundant_count,
            "trusted_gold_audit": trusted_gold_audit,
            "uncorroborated_count": 0 if trusted_gold_audit else uncorroborated_count,
            "by_class": selected_by_class,
        }

    def _is_gold_roi_defect(self, defect: DefectEvidence) -> bool:
        proposal_sources = {
            str(source)
            for source in (getattr(defect, "proposal_sources", None) or [])
            if source
        }
        return (
            str(getattr(defect, "detection_source", "") or "") == _GOLD_ROI_SOURCE
            or _GOLD_ROI_SOURCE in proposal_sources
        )

    def _mark_unresolved_gold_roi_for_human_review(self, defect: DefectEvidence) -> None:
        defect.needs_human_review = True
        if getattr(defect, "vlm_rejected", False):
            reason = "gold_roi_verified_reject"
        else:
            reason = "gold_roi_verification_unresolved"
        if reason not in defect.human_review_reason_codes:
            defect.human_review_reason_codes.append(reason)

    async def run_pipeline(
        self,
        comic_id: str,
        *,
        diagnostic_run: Optional[HarnessDiagnosticRun] = None,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> PremiumGradeResult:
        crop_tracking_token = self._crop_service.begin_run_tracking()
        proposal_health_token = _PROPOSAL_HEALTH_CONTEXT.set({})
        detector_health_token = _DETECTION_HEALTH_CONTEXT.set({})
        diagnostic_run_token = _HARNESS_DIAGNOSTIC_RUN_CONTEXT.set(diagnostic_run)
        progress_token = (
            CANDIDATE_PROGRESS_CALLBACK.set(progress_callback)
            if progress_callback is not None else None
        )
        checkpoint_token = (
            CANDIDATE_PROGRESS_PATH.set(
                Path(self._staged_triage_ledger_dir) / "candidate_progress"
                / f"{hashlib.sha256(comic_id.encode()).hexdigest()}.jsonl"
            )
            if self._staged_triage_mode == "active" else None
        )
        ledger_binding_token = (
            bind_explicit_stage_ledger(
                run_id=diagnostic_run.run_id,
                arm_id=diagnostic_run.arm_id,
                path=diagnostic_run.ledger_path,
            )
            if diagnostic_run is not None
            else None
        )
        try:
            return await self._run_pipeline_inner(comic_id)
        finally:
            if progress_token is not None:
                CANDIDATE_PROGRESS_CALLBACK.reset(progress_token)
            if checkpoint_token is not None:
                CANDIDATE_PROGRESS_PATH.reset(checkpoint_token)
            if ledger_binding_token is not None:
                reset_explicit_stage_ledger(ledger_binding_token)
            _HARNESS_DIAGNOSTIC_RUN_CONTEXT.reset(diagnostic_run_token)
            _DETECTION_HEALTH_CONTEXT.reset(detector_health_token)
            _PROPOSAL_HEALTH_CONTEXT.reset(proposal_health_token)
            self._crop_service.finish_run_tracking(crop_tracking_token)

    async def _run_pipeline_inner(self, comic_id: str) -> PremiumGradeResult:
        t0 = time.time()
        # wo20260822F hardening (re-audit): lookup-only, mirroring the base
        # service. Grading an un-uploaded comic is a caller bug; creating an
        # ownerless session here would poison switch-plan ownership.
        session = self.get_session_if_exists(comic_id)
        if session is None or not session["views"]:
            raise ValueError("No views uploaded for this comic")
        slab_metadata = self._session_slab_metadata(session)
        if (
            slab_label_grade_bypass_enabled()
            and slab_metadata is not None
            and slab_metadata.is_slabbed
        ):
            return self._slab_label_grade_result(comic_id, session, t0=t0)
        is_audit_single = session.get("job_mode") == _AUDIT_SINGLE_MODE
        judge_call_cap, judge_call_cap_env = self._lane_runtime.judge_call_cap_config()

        warnings: List[str] = []
        all_defects = []
        all_detection_dicts: List[Dict[str, Any]] = []
        auto_accept_evaluation_records: List[Dict[str, Any]] = []
        view_evidences: List[ViewEvidence] = []
        vlm_calls = 0
        vlm_ms = 0.0
        page_quality: Optional[str] = None
        dino_total_ms = 0.0
        dino_proposal_total = 0
        dino_status_records: List[Dict[str, Any]] = []
        dino_tile_heat_by_view: Dict[str, List[Dict[str, Any]]] = {}
        clean_diff_status_records: List[Dict[str, Any]] = []
        appearance_lane_telemetry_records: List[Dict[str, Any]] = []
        clean_diff_total_ms = 0.0
        clean_diff_region_total = 0
        gold_roi_proposal_total = 0
        gold_roi_proposals_by_view: Dict[str, int] = {}
        view_resolution: Dict[str, Dict[str, Any]] = {}
        stage_timings_by_view: Dict[str, Dict[str, float]] = {}
        vlm_successes = 0
        vlm_failures = 0
        vlm_skipped_by_confidence_floor = 0
        vlm_skipped_by_call_cap = 0
        vlm_parse_failures_by_model: Dict[str, int] = {}
        vlm_terminal_parse_failures_by_model: Dict[str, int] = {}
        vlm_reject_auto_pruned_by_class: Dict[str, int] = {}
        vlm_reject_auto_pruned_by_view: Dict[str, int] = {}
        vlm_reject_auto_pruned_records: List[Dict[str, Any]] = []
        shadow_memory_judge_calls = 0
        shadow_memory_judge_successes = 0
        shadow_memory_judge_failures = 0
        shadow_memory_judge_ms = 0.0
        geometry_snap_metrics_by_view: Dict[str, Dict[str, Any]] = {}
        proposal_sanity_metrics_by_view: Dict[str, Dict[str, Any]] = {}
        footprint_metrics_by_view: Dict[str, Dict[str, Any]] = {}
        cover_footprints_by_view: Dict[str, CoverFootprintEvidence] = {}
        terminal_view_inputs: Dict[str, Dict[str, Any]] = {}
        explicit_diagnostic_run = _HARNESS_DIAGNOSTIC_RUN_CONTEXT.get()
        bouncer_outcomes: Dict[str, int] = {
            "selected": 0,
            "accepted_grade_eligible": 0,
            "review_candidate_total": 0,
            "review_selected": 0,
            "review_not_selected": 0,
            "review_vlm_rebox_reclass": 0,
            "review_vlm_rejected": 0,
            "review_vlm_rejected_auto_pruned": 0,
            "review_vlm_uncertain": 0,
            "review_vlm_required_missing": 0,
            "review_heuristic_rejected": 0,
            "review_proposal_only_unverified": 0,
            "review_policy_marginal": 0,
            "m2f_quality_reject": 0,
        }

        vlm_provider = getattr(app_settings, "PREMIUM_VLM_PROVIDER", "ollama").lower()
        if vlm_provider == "openrouter" and not getattr(app_settings, "OPENROUTER_API_KEY", None):
            warnings.append("OPENROUTER_API_KEY not configured; harness judge disabled")

        cross_view_ctx: Optional[Dict[str, Any]] = (
            {"pending": {}, "anchored": set(), "registrations": {}}
            if self._cross_view_anchor and self._staged_triage_mode == "active"
            else None
        )
        _CROSS_VIEW_CONTEXT.set(cross_view_ctx)
        view_items = (
            _flat_before_angled(session["views"].items())
            if cross_view_ctx is not None
            else session["views"].items()
        )
        for view_name, view_data in view_items:
            slot = ViewSlot(view_name)
            try:
                path, used_native_image = self._view_path_for_run(
                    view_data,
                    is_audit_single=is_audit_single,
                )
            except ValueError as exc:
                warnings.append(f"Skipping {view_name}: {exc}")
                continue
            view_t0 = time.time()
            image_load_t0 = time.time()
            with Image.open(path) as src:
                img = ImageOps.exif_transpose(src).convert("RGB").copy()
            image_load_ms = (time.time() - image_load_t0) * 1000

            img_w, img_h = img.size
            resolution_snapshot = self._view_resolution_snapshot(
                view_data,
                img,
                used_native=used_native_image,
            )
            view_resolution[view_name] = resolution_snapshot
            if (
                explicit_diagnostic_run is not None
                and explicit_diagnostic_run.expected_detector_scale is not None
            ):
                _validate_detector_resolution_replay_snapshot(
                    explicit_diagnostic_run,
                    resolution_snapshot,
                    view_name=view_name,
                )
                native_path_value = view_data.get("native_path") or view_data.get(
                    "original_path"
                )
                if not native_path_value or not Path(str(native_path_value)).is_file():
                    raise ValueError(
                        f"detector resolution replay requires retained native input for {view_name}"
                    )
                append_stage_ledger(
                    build_detector_input_rows(
                        view=view_name,
                        image=img,
                        detector_source_sha256=_file_sha256(
                            Path(str(native_path_value))
                        ),
                        resolution=resolution_snapshot,
                        arm=explicit_diagnostic_run.arm_id,
                        run_id=explicit_diagnostic_run.run_id,
                    ),
                    path=explicit_diagnostic_run.ledger_path,
                    require_success=True,
                )

            clean_reference_path_for_view: Optional[str] = None
            reference_resolution_for_view: Dict[str, Any] = {
                "source_tier": None,
                "path": None,
                "validation_state": "missing",
            }
            reference_lookup_t0 = time.time()
            if slot in _REFERENCE_STAGE_SLOTS:
                clean_reference_path_for_view = await self._find_clean_reference_cover(
                    comic_id,
                    session,
                    view_slot=slot,
                )
                reference_resolution_for_view = _appearance_reference_resolution(
                    session,
                    view_name=view_name,
                    reference_path=clean_reference_path_for_view,
                )
                if clean_reference_path_for_view:
                    session.setdefault("clean_reference_paths", {})[slot.value] = (
                        clean_reference_path_for_view
                    )
            reference_lookup_ms = (time.time() - reference_lookup_t0) * 1000

            slab_metadata = session.get("slab_metadata") or {}
            cover_footprint_t0 = time.time()
            cover_footprint = await self._cover_footprint_service.resolve(
                image=img,
                image_path=path,
                view=slot,
                clean_reference_path=clean_reference_path_for_view,
                explicit_polygon=self._explicit_cover_polygon(
                    view_data,
                    detector_size=img.size,
                ),
                is_slabbed=bool(slab_metadata.get("is_slabbed")),
            )
            cover_footprint_ms = (time.time() - cover_footprint_t0) * 1000
            cover_footprints_by_view[view_name] = cover_footprint
            session.setdefault("cover_footprints", {})[view_name] = (
                cover_footprint.model_dump()
            )
            if cross_view_ctx is not None and view_name in _ANGLED_SIBLING:
                sibling_name = _ANGLED_SIBLING[view_name]
                sibling_data = session["views"].get(sibling_name)
                if sibling_data:
                    try:
                        sibling_path, _ = self._view_path_for_run(
                            sibling_data, is_audit_single=is_audit_single,
                        )
                        with Image.open(sibling_path) as sibling_src:
                            sibling_img = ImageOps.exif_transpose(sibling_src).convert("RGB").copy()
                        cross_view_ctx["pending"][view_name] = {
                            "angled_slot": ViewSlot(sibling_name), "angled_image": sibling_img,
                        }
                    except (ValueError, OSError) as exc:
                        warnings.append(f"Cross-view anchor skipped for {view_name}: {exc}")
            geometry_snap_token = _GEOMETRY_SNAP_METRICS_CONTEXT.set(
                geometry_snap_metrics_by_view
            )
            proposal_sanity_token = _PROPOSAL_SANITY_METRICS_CONTEXT.set(
                proposal_sanity_metrics_by_view
            )
            cover_footprint_token = _COVER_FOOTPRINT_CONTEXT.set(cover_footprint)
            cover_footprint_metrics_token = _COVER_FOOTPRINT_METRICS_CONTEXT.set(
                footprint_metrics_by_view
            )
            diagnostic_run = _HARNESS_DIAGNOSTIC_RUN_CONTEXT.get()
            proposal_ledger_token = _PROPOSAL_LEDGER_CONTEXT.set(
                {
                    "image_id": f"{comic_id}:{view_name}",
                    "image_path": str(path),
                    "arm": (
                        diagnostic_run.arm_id
                        if diagnostic_run is not None
                        else os.getenv("PREMIUM_RUN_ARM", "").strip()
                        or os.getenv("PREMIUM_EXPERIMENT_ARM", "").strip()
                        or "production"
                    ),
                    "run_id": diagnostic_run.run_id if diagnostic_run is not None else "",
                }
            )
            proposal_t0 = time.time()
            try:
                gold_roi_detections, gold_roi_warnings = self._gold_roi_detections_from_view_data(
                    view_data,
                    img,
                    slot,
                )
                gold_roi_proposal_total += len(gold_roi_detections)
                gold_roi_proposals_by_view[view_name] = len(gold_roi_detections)
                warnings.extend(gold_roi_warnings)
                if gold_roi_detections:
                    detections, detector_warnings = await self._detect_view(
                        img,
                        slot,
                        seeded_detections=gold_roi_detections,
                    )
                else:
                    detections, detector_warnings = await self._detect_view(img, slot)
                detections = self._apply_cover_footprint_gate(
                    detections,
                    cover_footprint,
                    slot,
                    metrics_by_view=footprint_metrics_by_view,
                    only_unclassified=True,
                )
            finally:
                _PROPOSAL_LEDGER_CONTEXT.reset(proposal_ledger_token)
                _COVER_FOOTPRINT_METRICS_CONTEXT.reset(
                    cover_footprint_metrics_token
                )
                _COVER_FOOTPRINT_CONTEXT.reset(cover_footprint_token)
                _PROPOSAL_SANITY_METRICS_CONTEXT.reset(proposal_sanity_token)
                _GEOMETRY_SNAP_METRICS_CONTEXT.reset(geometry_snap_token)
            warnings.extend(detector_warnings)
            proposal_ms = (time.time() - proposal_t0) * 1000

            dino_elapsed_ms = 0.0
            clean_diff_elapsed_ms = 0.0
            if slot in _REFERENCE_STAGE_SLOTS:
                dino_t0 = time.time()
                dino_status_start = len(dino_status_records)
                dino_status_token = DINO_REFERENCE_STATUS_CONTEXT.set(
                    dino_status_records
                )
                dino_heat_token = DINO_REFERENCE_TILE_HEAT_CONTEXT.set(
                    dino_tile_heat_by_view
                )
                try:
                    dino_detections = await self._run_dino_reference_proposals(
                        comic_id=comic_id,
                        session=session,
                        scan_path=str(path),
                        img_w=img_w,
                        img_h=img_h,
                        view_slot=slot,
                    )
                finally:
                    DINO_REFERENCE_TILE_HEAT_CONTEXT.reset(dino_heat_token)
                    DINO_REFERENCE_STATUS_CONTEXT.reset(dino_status_token)
                dino_elapsed_ms = (time.time() - dino_t0) * 1000
                dino_total_ms += dino_elapsed_ms
                dino_proposal_total += len(dino_detections)
                if dino_detections and len(dino_status_records) == dino_status_start:
                    dino_status_records.append(
                        {
                            "status": "ok",
                            "proposal_count": len(dino_detections),
                        }
                    )
                dino_enabled = bool(
                    getattr(app_settings, "DINO_REFERENCE_ANOMALY_ENABLED", False)
                )
                new_dino_statuses = dino_status_records[dino_status_start:]
                if new_dino_statuses:
                    dino_status_record = new_dino_statuses[-1]
                elif dino_detections:
                    dino_status_record = {"status": "ok"}
                elif not dino_enabled:
                    dino_status_record = {"status": "disabled"}
                elif not clean_reference_path_for_view:
                    dino_status_record = {"status": "missing_reference"}
                else:
                    dino_status_record = {"status": "ok"}
                _append_appearance_lane_telemetry(
                    appearance_lane_telemetry_records,
                    session,
                    _build_appearance_lane_telemetry_record(
                        lane="dino_reference",
                        view_name=view_name,
                        status_record=dino_status_record,
                        reference_resolution=reference_resolution_for_view,
                        dino_enabled=dino_enabled,
                        proposal_count=len(dino_detections),
                        duration_ms=dino_elapsed_ms,
                    ),
                )
                dino_tile_heat_records = dino_tile_heat_by_view.get(view_name, [])
                if dino_tile_heat_records:
                    detections = self._annotate_dino_tile_heat(
                        detections,
                        dino_tile_heat_records,
                        img_w,
                        img_h,
                    )
                if dino_detections:
                    prepared_dino = self._prepare_dino_detections(dino_detections, img, slot)
                    if dino_tile_heat_records:
                        prepared_dino = self._annotate_dino_tile_heat(
                            prepared_dino,
                            dino_tile_heat_records,
                            img_w,
                            img_h,
                        )
                    detections, unmatched_dino = self._merge_dino_reference_evidence(
                        detections,
                        prepared_dino,
                    )
                    detections.extend(unmatched_dino)
                    detections = self._apply_cover_footprint_gate(
                        detections,
                        cover_footprint,
                        slot,
                        metrics_by_view=footprint_metrics_by_view,
                        only_unclassified=True,
                    )

                diff_t0 = time.time()
                clean_status_start = len(clean_diff_status_records)
                clean_status_token = CLEAN_REFERENCE_DIFF_STATUS_CONTEXT.set(
                    clean_diff_status_records
                )
                try:
                    diff_detections = await self._run_clean_cover_diff(
                        comic_id,
                        session,
                        str(path),
                        view_slot=slot,
                    )
                finally:
                    CLEAN_REFERENCE_DIFF_STATUS_CONTEXT.reset(clean_status_token)
                clean_diff_elapsed_ms = (time.time() - diff_t0) * 1000
                clean_diff_total_ms += clean_diff_elapsed_ms
                clean_diff_region_total += len(diff_detections)
                new_clean_statuses = clean_diff_status_records[clean_status_start:]
                if new_clean_statuses:
                    clean_status_record = new_clean_statuses[-1]
                elif diff_detections:
                    clean_status_record = {"status": "ok"}
                elif not clean_reference_path_for_view:
                    clean_status_record = {"status": "missing_reference"}
                else:
                    clean_status_record = {"status": "ok"}
                _append_appearance_lane_telemetry(
                    appearance_lane_telemetry_records,
                    session,
                    _build_appearance_lane_telemetry_record(
                        lane="clean_cover_diff",
                        view_name=view_name,
                        status_record=clean_status_record,
                        reference_resolution=reference_resolution_for_view,
                        dino_enabled=dino_enabled,
                        proposal_count=len(diff_detections),
                        duration_ms=clean_diff_elapsed_ms,
                    ),
                )
                detections = self._merge_clean_diff_detections(
                    detections,
                    diff_detections,
                    img,
                    slot,
                )
                detections = self._apply_cover_footprint_gate(
                    detections,
                    cover_footprint,
                    slot,
                    metrics_by_view=footprint_metrics_by_view,
                    only_unclassified=True,
                )
                self._attach_qwen_codex_reference_comparator_sheets(
                    detections,
                    img,
                    slot,
                    clean_reference_path_for_view,
                    clean_reference_source=session.get(
                        "clean_reference_source_by_view", {}
                    ).get(slot.value),
                )

            counters = {
                "selected": len(detections),
                "m2f_kept": 0,
                "m2f_quality_reject": 0,
                "m2f_no_detect": 0,
                "critical_override": 0,
                "passthrough": 0,
                "accepted_grade_eligible": 0,
                "review_candidate_total": 0,
                "review_selected": 0,
                "review_not_selected": 0,
                "review_vlm_rebox_reclass": 0,
                "review_vlm_rejected": 0,
                "review_vlm_rejected_auto_pruned": 0,
                "review_vlm_uncertain": 0,
                "review_vlm_required_missing": 0,
                "review_heuristic_rejected": 0,
                "review_proposal_only_unverified": 0,
                "review_policy_marginal": 0,
            }

            identity = session.get("identity") or {}
            publication_year = identity.get("year") or session.get("year")
            for detection in detections:
                if publication_year not in (None, "", 0, "0"):
                    detection.setdefault("publication_year", publication_year)

            judge_lane_t0 = time.time()
            scheduling_budget = judge_call_cap
            if self._staged_triage_mode == "active":
                configured_budgets = [
                    _int_env("PREMIUM_MAX_DETECTIONS_PER_VIEW", 0),
                    _int_env("PREMIUM_MAX_REVIEW_CANDIDATES_PER_VIEW", 24),
                ]
                configured_budgets = [value for value in configured_budgets if value > 0]
                if scheduling_budget is None:
                    scheduling_budget = min(configured_budgets) if configured_budgets else None
                elif configured_budgets:
                    scheduling_budget = min(scheduling_budget, *configured_budgets)
            lane_outcome = await self._lane_runtime.analyze_view(
                detections=detections,
                view=slot,
                img_w=img_w,
                img_h=img_h,
                image_id=(
                    f"{comic_id}:{view_name}:{source_image_sha256(path, img)}:"
                    f"{hashlib.sha256(repr([(spec.model_id, spec.sha256) for spec in self._rfdetr_specs]).encode()).hexdigest()}:"
                    f"{CURRENT_POLICY_VERSION}:"
                    f"{getattr(self._lane_runtime, 'knowledge_card_set_id', '')}:"
                    f"{getattr(self._lane_runtime, '_pipeline_profile', '')}"
                    if self._staged_triage_mode == "active"
                    else f"{comic_id}:{view_name}"
                ),
                max_judge_calls=scheduling_budget,
                staged_triage_active=self._staged_triage_mode == "active",
            )
            judge_lane_ms = (time.time() - judge_lane_t0) * 1000
            vlm_calls += lane_outcome.vlm_calls
            vlm_successes += lane_outcome.vlm_successes
            vlm_failures += lane_outcome.vlm_failures
            vlm_skipped_by_confidence_floor += lane_outcome.vlm_skipped_by_confidence_floor
            vlm_skipped_by_call_cap += lane_outcome.vlm_skipped_by_call_cap
            vlm_ms += lane_outcome.vlm_ms
            shadow_memory_judge_calls += lane_outcome.shadow_memory_judge_calls
            shadow_memory_judge_successes += lane_outcome.shadow_memory_judge_successes
            shadow_memory_judge_failures += lane_outcome.shadow_memory_judge_failures
            shadow_memory_judge_ms += lane_outcome.shadow_memory_judge_ms
            for model, count in lane_outcome.vlm_parse_failures_by_model.items():
                vlm_parse_failures_by_model[model] = (
                    vlm_parse_failures_by_model.get(model, 0) + count
                )
            for model, count in lane_outcome.vlm_terminal_parse_failures_by_model.items():
                vlm_terminal_parse_failures_by_model[model] = (
                    vlm_terminal_parse_failures_by_model.get(model, 0) + count
                )
            warnings.extend(lane_outcome.warnings)
            auto_accept_evaluation_records.extend(lane_outcome.accepted_detections)
            auto_accept_evaluation_records.extend(lane_outcome.review_detections)

            view_defects = []
            for enriched in lane_outcome.accepted_detections:
                if enriched.get("proposal_only") and not enriched.get("proposal_verified"):
                    lane_outcome.review_detections.append(enriched)
                    continue
                crop_ids = enriched.get("crop_artifact_ids") or {}
                if crop_ids:
                    enriched["crop_artifact_ids"] = crop_ids
                enriched["_bouncer_counters"] = counters
                counters["m2f_kept"] += 1
                counters["accepted_grade_eligible"] += 1
                evidence = build_defect_evidence(enriched, slot, img_w, img_h)
                evidence.consensus_sources = list(enriched["consensus_sources"])
                evidence.consensus_count = int(enriched["consensus_count"])
                evidence.crop_artifact_ids = dict(enriched.get("crop_artifact_ids") or {})
                view_defects.append(evidence)
                all_defects.append(evidence)
                all_detection_dicts.append(enriched)

            review_pool = list(lane_outcome.review_detections)
            review_pool_for_selection: List[Dict[str, Any]] = []
            auto_pruned_candidates: List[Dict[str, Any]] = []
            for raw_candidate in review_pool:
                auto_prune_reason = self._vlm_reject_auto_prune_reason(raw_candidate)
                if auto_prune_reason is None:
                    review_pool_for_selection.append(raw_candidate)
                    continue
                candidate = dict(raw_candidate)
                candidate["vlm_reject_auto_pruned"] = True
                candidate["vlm_reject_auto_prune_reason"] = auto_prune_reason
                candidate["vlm_reject_auto_prune_policy_version"] = (
                    _VLM_REJECT_AUTO_PRUNE_POLICY_VERSION
                )
                candidate["_bouncer_counters"] = counters
                auto_pruned_candidates.append(candidate)
                all_detection_dicts.append(candidate)
                class_name = canonical_yolo_class_name(
                    str(candidate.get("class_name") or "")
                )
                vlm_reject_auto_pruned_by_class[class_name] = (
                    vlm_reject_auto_pruned_by_class.get(class_name, 0) + 1
                )
                vlm_reject_auto_pruned_by_view[view_name] = (
                    vlm_reject_auto_pruned_by_view.get(view_name, 0) + 1
                )
                vlm_reject_auto_pruned_records.append(
                    {
                        "origin_detection_id": (
                            candidate.get("detection_id")
                            or candidate.get("candidate_id")
                            or candidate.get("id")
                        ),
                        "view": view_name,
                        "class_name": class_name,
                        "bbox": list(candidate.get("bbox") or []),
                        "detector_confidence": _coerce_float(
                            candidate.get("detector_confidence"),
                            _coerce_float(candidate.get("confidence")),
                        ),
                        "source": candidate.get("source"),
                        "proposal_sources": list(
                            candidate.get("proposal_sources") or []
                        ),
                        "proposal_source_count": self._proposal_source_count(
                            candidate
                        ),
                        "vlm_verdict": candidate.get("vlm_verdict"),
                        "vlm_description": candidate.get("vlm_description"),
                        "policy_reason": auto_prune_reason,
                    }
                )
            selected_review_candidates = self._select_review_candidates(
                review_pool_for_selection,
                is_audit_single=is_audit_single,
            )
            counters["review_candidate_total"] = len(review_pool)
            counters["review_vlm_rejected_auto_pruned"] = len(
                auto_pruned_candidates
            )
            counters["review_selected"] = len(selected_review_candidates)
            counters["review_not_selected"] = max(
                0,
                len(review_pool) - len(selected_review_candidates),
            )
            diagnostic_run = _HARNESS_DIAGNOSTIC_RUN_CONTEXT.get()
            ledger_path = (
                diagnostic_run.ledger_path if diagnostic_run is not None else None
            )
            if diagnostics_enabled(ledger_path):
                append_stage_ledger(
                    build_candidate_selection_rows(
                        image_id=f"{comic_id}:{view_name}",
                        view=slot.value,
                        # VLM-auto-pruned candidates never reached review
                        # selection and must not be reported as cap losses.
                        review_pool=review_pool_for_selection,
                        selected=selected_review_candidates,
                        arm=diagnostic_run.arm_id if diagnostic_run is not None else "",
                        run_id=diagnostic_run.run_id if diagnostic_run is not None else "",
                    ),
                    path=ledger_path,
                    require_success=diagnostic_run is not None,
                )
            for review_candidate in selected_review_candidates:
                candidate = dict(review_candidate)
                if str(candidate.get("vlm_verdict") or "").strip() == _REBOX_RECLASS_VERDICT:
                    counters["review_vlm_rebox_reclass"] += 1
                elif candidate.get("vlm_rejected"):
                    counters["review_vlm_rejected"] += 1
                elif candidate.get("vlm_uncertain"):
                    counters["review_vlm_uncertain"] += 1
                elif candidate.get("vlm_required_missing"):
                    counters["review_vlm_required_missing"] += 1
                elif (
                    candidate.get("heuristic_rejected")
                    or candidate.get("heuristic_active_rejected")
                ):
                    counters["review_heuristic_rejected"] += 1
                elif candidate.get("proposal_only") and not candidate.get("proposal_verified"):
                    counters["review_proposal_only_unverified"] += 1
                else:
                    counters["review_policy_marginal"] += 1
                crop_ids = candidate.get("crop_artifact_ids") or {}
                if crop_ids:
                    candidate["crop_artifact_ids"] = crop_ids
                detector_confidence = _coerce_float(
                    candidate.get("detector_confidence"),
                    _coerce_float(candidate.get("confidence")),
                )
                candidate["confidence"] = detector_confidence
                candidate["consensus_sources"] = list(
                    candidate.get("consensus_sources")
                    or [str(candidate.get("source") or "detector")]
                )
                candidate["consensus_count"] = len(candidate["consensus_sources"])
                if candidate.get("vlm_rejected") and candidate.get("vlm_description"):
                    candidate["vlm_description"] = (
                        f"VLM rejected: {candidate['vlm_description']}"
                    )
                candidate["_bouncer_counters"] = counters
                evidence = build_defect_evidence(candidate, slot, img_w, img_h)
                evidence.consensus_sources = list(candidate["consensus_sources"])
                evidence.consensus_count = int(candidate["consensus_count"])
                evidence.crop_artifact_ids = dict(candidate.get("crop_artifact_ids") or {})
                view_defects.append(evidence)
                all_defects.append(evidence)
                all_detection_dicts.append(candidate)
            counters["m2f_quality_reject"] = max(
                0,
                len(detections) - counters["m2f_kept"],
            )
            for key in bouncer_outcomes:
                bouncer_outcomes[key] += int(counters.get(key, 0) or 0)

            if slot == ViewSlot.CENTERFOLD:
                page_quality = heuristic_page_quality(img)

            view_total_ms = (time.time() - view_t0) * 1000
            measured_ms = (
                image_load_ms
                + reference_lookup_ms
                + cover_footprint_ms
                + proposal_ms
                + dino_elapsed_ms
                + clean_diff_elapsed_ms
                + judge_lane_ms
            )
            stage_timings_by_view[view_name] = {
                "image_load_ms": round(image_load_ms, 1),
                "reference_lookup_ms": round(reference_lookup_ms, 1),
                "cover_footprint_ms": round(cover_footprint_ms, 1),
                "proposal_detection_ms": round(proposal_ms, 1),
                "dino_reference_ms": round(dino_elapsed_ms, 1),
                "clean_reference_diff_ms": round(clean_diff_elapsed_ms, 1),
                "vlm_judge_lane_ms": round(judge_lane_ms, 1),
                "postprocess_ms": round(max(0.0, view_total_ms - measured_ms), 1),
                "view_total_ms": round(view_total_ms, 1),
            }
            view_evidences.append(
                ViewEvidence(
                    view=slot,
                    original_filename=(
                        view_data.get("original_filename")
                        or view_data.get("filename")
                    ),
                    canonical_filename=view_data.get("canonical_filename"),
                    image_width=img_w,
                    image_height=img_h,
                    native_image_width=resolution_snapshot["native_width"],
                    native_image_height=resolution_snapshot["native_height"],
                    working_image_width=resolution_snapshot["working_width"],
                    working_image_height=resolution_snapshot["working_height"],
                    used_native_image=used_native_image,
                    resolution_mode=resolution_snapshot["resolution_mode"],
                    cover_footprint=cover_footprints_by_view.get(view_name),
                    slab_book_window=self._view_slab_book_window(view_data),
                    quality_gate=self._view_upload_quality(view_data),
                    defects=view_defects,
                    inference_ms=round(view_total_ms, 1),
                )
            )
            terminal_hashes = _terminal_selected_hashes_if_explicit(
                explicit_diagnostic_run,
                path=path,
                image=img,
            )
            if terminal_hashes is not None:
                terminal_view_inputs[view_name] = {
                    **terminal_hashes,
                    "proposal_source_health": dict(
                        self._proposal_health_by_view_for_current_run().get(view_name) or {}
                    ),
                    "candidate_selection": {
                        "preprune_total": len(review_pool),
                        "auto_pruned_count": len(auto_pruned_candidates),
                        "selection_pool_count": len(review_pool_for_selection),
                        "selected_count": len(selected_review_candidates),
                        "not_selected_count": max(
                            0,
                            len(review_pool_for_selection) - len(selected_review_candidates),
                        ),
                    },
                    "vlm": {
                        "status": (
                            "disabled_by_config"
                            if vlm_provider in {"", "disabled", "none", "off"}
                            else "observed"
                        ),
                        "disabled_reason": (
                            "provider_disabled" if vlm_provider in {"", "disabled", "none", "off"} else ""
                        ),
                        "calls": int(lane_outcome.vlm_calls),
                        "successes": int(lane_outcome.vlm_successes),
                        "failures": int(lane_outcome.vlm_failures),
                        "skipped_by_confidence_floor": int(
                            lane_outcome.vlm_skipped_by_confidence_floor
                        ),
                        "skipped_by_call_cap": int(lane_outcome.vlm_skipped_by_call_cap),
                        "latency_ms": round(float(lane_outcome.vlm_ms), 1),
                        "parse_failures": int(
                            sum(lane_outcome.vlm_parse_failures_by_model.values())
                        ),
                    },
                    "pruning_protection": {
                        "vlm_reject_auto_pruned": len(auto_pruned_candidates),
                        "accepted_grade_eligible_before_dedup": int(
                            counters.get("accepted_grade_eligible", 0) or 0
                        ),
                    },
                }

        if not view_evidences:
            raise ValueError("No usable views were processed for this comic")

        required_views = {
            evidence.view.value
            for evidence in view_evidences
            if is_audit_single or evidence.view in {ViewSlot.FRONT_FLAT, ViewSlot.BACK_FLAT}
        }
        unavailable_required_views = self._unhealthy_required_proposal_views(required_views)
        if unavailable_required_views:
            # A failed run has no PremiumGradeResult to carry telemetry. Keep
            # the diagnostic on the session and in the job log rather than
            # turning an unavailable detector stack into a plausible clean
            # grade.
            proposal_health_by_view = self._proposal_health_by_view_for_current_run()
            session["proposal_source_health_by_view"] = {
                view: dict(health)
                for view, health in proposal_health_by_view.items()
            }
            logger.error(
                "All configured proposal sources unhealthy for required views %s: %s",
                unavailable_required_views,
                proposal_health_by_view,
            )
            raise ValueError(
                "No healthy configured proposal source for required view(s): "
                + ", ".join(unavailable_required_views)
            )

        locked_merge_mode = _locked_defect_merge_mode()
        all_defects = deduplicate_grading_views(
            all_defects,
            locked_merge_mode,
            {evidence.view: (evidence.image_width, evidence.image_height) for evidence in view_evidences},
        )
        # Recorded only (Robert 14 Nov, "Yes, shadow first"): changes no defect, and a
        # failure here is recorded, never allowed to fail the grade.
        try:
            same_photo_merge_shadow_record = same_photo_merge_shadow(
                all_defects,
                view_sizes={
                    evidence.view: (evidence.image_width, evidence.image_height)
                    for evidence in view_evidences
                },
            )
        except Exception as exc:  # telemetry only
            logger.exception("same_photo_merge_shadow failed; grading continues")
            same_photo_merge_shadow_record = {
                "policy": SAME_PHOTO_MERGE_SHADOW_POLICY,
                "mode": "shadow",
                "error": f"{type(exc).__name__}: {exc}",
            }
        active_defects = [d for d in all_defects if not d.is_duplicate]
        accepted_active_defects = []
        gold_roi_human_review_required_count = 0
        for defect in active_defects:
            defect.grade_eligible = self._grade_eligible_defect(defect)
            if defect.grade_eligible:
                accepted_active_defects.append(defect)
            elif self._is_gold_roi_defect(defect):
                self._mark_unresolved_gold_roi_for_human_review(defect)
                gold_roi_human_review_required_count += 1
        human_review_budget_info = self._human_review_budget_info(
            active_defects,
            is_audit_single=is_audit_single,
        )
        human_review_budget_per_cover = int(human_review_budget_info["budget"])
        rebox_reclass_review_metrics = self._surface_rebox_reclass_reviews(
            active_defects,
            budget=human_review_budget_per_cover,
            is_audit_single=is_audit_single,
        )
        detector_grade_fallback_used = False
        detector_grade_fallback_count = 0
        detector_grade_fallback_allowed = (
            eval_detector_only_grade_fallback_enabled()
        )
        vlm_unavailable_for_grade = (
            not accepted_active_defects
            and active_defects
            and vlm_successes == 0
        )
        if vlm_unavailable_for_grade and detector_grade_fallback_allowed:
            fallback_defects = self._detector_only_grade_fallback(active_defects)
            if fallback_defects:
                detector_grade_fallback_used = True
                detector_grade_fallback_count = len(fallback_defects)
                # Evaluator/diagnostic path only. Product runs fail closed so
                # detector-only boxes cannot become CIL grade input.
                for defect in fallback_defects:
                    defect.grade_eligible = True
                accepted_active_defects = fallback_defects
                warnings.append(
                    "VLM judge produced no successful verdicts; grading with "
                    f"{detector_grade_fallback_count} detector-only fallback defects"
                )
        elif vlm_unavailable_for_grade:
            warnings.append(
                "VLM judge produced no successful verdicts; detector-only "
                "grade fallback is disabled"
            )
        if not accepted_active_defects and active_defects:
            warnings.append(
                "No confirmed grade defects, but review candidates are present; "
                "check VLM judge availability and acceptance policy"
            )
        zero_confirm_review_required = (
            not accepted_active_defects
            and not detector_grade_fallback_used
        )
        zero_confirm_review_reason: Optional[str] = None
        zero_confirm_review_candidate_count = 0
        zero_confirm_review_selected_count = 0
        zero_confirm_review_suppressed_count = 0
        zero_confirm_review_top_k = self._zero_confirm_review_top_k()
        zero_confirm_gemini_review_recommended = False
        clean_cover_possible = False
        if zero_confirm_review_required:
            zero_confirm_gemini_review_recommended = True
            if active_defects:
                zero_confirm_review_reason = "no_confirmed_grade_defects_with_review_candidates"
                zero_confirm_review_candidate_count = len(active_defects)
                remaining_zero_confirm_budget = self._remaining_human_review_budget(
                    active_defects,
                    human_review_budget_per_cover,
                )
                ranked_zero_confirm = (
                    self._rank_zero_confirm_review_candidates_for_audit(active_defects)
                    if is_audit_single
                    else self._rank_zero_confirm_review_candidates(active_defects)
                )
                for rank, defect in enumerate(ranked_zero_confirm, start=1):
                    defect.zero_confirm_review_rank = rank
                    region_already_surfaced = self._region_already_surfaced(
                        defect,
                        self._gate_surface_defects(active_defects),
                    )
                    rank_allowed = is_audit_single or rank <= zero_confirm_review_top_k
                    if (
                        rank_allowed
                        and zero_confirm_review_selected_count < remaining_zero_confirm_budget
                        and not region_already_surfaced
                    ):
                        zero_confirm_review_selected_count += 1
                        defect.needs_human_review = True
                        defect.gemini_review_recommended = True
                        self._append_human_review_reason(
                            defect,
                            "zero_confirm_review_required",
                        )
                    else:
                        zero_confirm_review_suppressed_count += 1
                        defect.zero_confirm_suppressed = True
            else:
                zero_confirm_review_reason = "no_candidates_possible_clean_cover"
                clean_cover_possible = True

        rejected_region_review_metrics = self._surface_rejected_region_reviews(
            active_defects,
            budget=human_review_budget_per_cover,
            is_audit_single=is_audit_single,
        )
        human_review_budget_used_count = sum(
            1 for defect in active_defects if defect.needs_human_review
        )

        # ── Grade computation (CIL) ───────────────────────────────
        # Full wo20260821A contract on the production harness path too:
        # page-quality caps + per-view extent dims feed _compute_grades.
        view_dims: Dict[str, Tuple[int, int]] = {}
        for ve in view_evidences:
            if ve.image_width and ve.image_height:
                view_key = str(getattr(ve.view, "value", ve.view))
                view_dims[view_key] = (ve.image_width, ve.image_height)
        grade_result = self._compute_grades(
            accepted_active_defects,
            page_quality=page_quality,
            view_dims=view_dims,
        )
        diagnostic_run = _HARNESS_DIAGNOSTIC_RUN_CONTEXT.get()
        ledger_path = diagnostic_run.ledger_path if diagnostic_run is not None else None
        if diagnostics_enabled(ledger_path):
            append_stage_ledger(
                build_grade_materialization_rows(
                    defects=all_defects,
                    candidate_records=all_detection_dicts,
                    grade_input_defect_ids=[defect.id for defect in accepted_active_defects],
                    arm=diagnostic_run.arm_id if diagnostic_run is not None else "",
                    run_id=diagnostic_run.run_id if diagnostic_run is not None else "",
                ),
                path=ledger_path,
                require_success=diagnostic_run is not None,
            )
            terminal_rows = _terminal_rows_if_explicit(
                diagnostic_run,
                view_inputs=terminal_view_inputs,
                deduped_defects=all_defects,
                grade_input_defect_ids=[defect.id for defect in accepted_active_defects],
            )
            if terminal_rows:
                append_stage_ledger(
                    terminal_rows,
                    path=ledger_path,
                    require_success=True,
                )
        current_grade = grade_result.current_grade_str
        potential_grade = grade_result.potential_grade_str
        dimension_scores = grade_result.dimension_scores
        grade_confidence = grade_result.confidence_score
        grade_confidence_status = (
            "degraded_no_vlm"
            if detector_grade_fallback_used or vlm_unavailable_for_grade
            else "normal"
        )

        pressing = score_pressing_likelihood(accepted_active_defects)
        await self._enrich_pressing_with_roi(
            pressing=pressing,
            current_grade=current_grade,
            potential_grade=potential_grade,
            comic_id=comic_id,
        )

        pipeline_ms = round((time.time() - t0) * 1000, 1)
        stage_timing_totals_ms = {
            stage: round(
                sum(view_timing.get(stage, 0.0) for view_timing in stage_timings_by_view.values()),
                1,
            )
            for stage in (
                "image_load_ms",
                "reference_lookup_ms",
                "cover_footprint_ms",
                "proposal_detection_ms",
                "dino_reference_ms",
                "clean_reference_diff_ms",
                "vlm_judge_lane_ms",
                "postprocess_ms",
                "view_total_ms",
            )
        }
        bouncer_health = self._compute_bouncer_health(all_detection_dicts)
        if vlm_provider in {"ollama", "codex"}:
            provider_label = "codex" if vlm_provider == "codex" else "ollama"
            vlm_model = f"{provider_label}:{getattr(app_settings, 'PREMIUM_OLLAMA_VLM_MODEL', 'qwen3-vl:32b')}"
            describe_model = (
                f"ollama:{getattr(app_settings, 'PREMIUM_OLLAMA_DESCRIBE_MODEL', 'qwen3-vl:32b')}"
            )
            vlm_fallback_models = getattr(app_settings, "PREMIUM_OLLAMA_VLM_FALLBACK_MODELS", "")
            describe_fallback_models = getattr(
                app_settings,
                "PREMIUM_OLLAMA_DESCRIBE_FALLBACK_MODELS",
                "",
            )
        else:
            vlm_model = (
                os.getenv("PREMIUM_JUDGE_MODEL", "").strip()
                or getattr(app_settings, "OPENROUTER_VLM_MODEL", "qwen/qwen2.5-vl-32b-instruct")
                if getattr(app_settings, "OPENROUTER_API_KEY", None)
                else "disabled"
            )
            describe_model = os.getenv("PREMIUM_DESCRIBE_MODEL", "").strip() or getattr(
                app_settings,
                "VLM_DESCRIBE_MODEL",
                getattr(app_settings, "GEMMA_DESCRIBE_MODEL", "google/gemma-3-27b-it"),
            )
            vlm_fallback_models = ""
            describe_fallback_models = ""

        model_versions = {
            "yolo_sha256": _file_sha256(app_settings.YOLO_MODEL_PATH),
            "m2f_sha256": "not_used",
            "m2f_runtime": "not_used",
            "proposal_detectors": ",".join(sorted(self._proposal_detectors)),
            "rfdetr_specialists": self._rfdetr_model_versions(),
            "proposal_geometry_snap_enabled": str(
                self._geometry_snap_effective_enabled()
            ).lower(),
            "edge_border_sanity_filter_enabled": str(
                self._edge_border_sanity_filter_enabled
            ).lower(),
            "cover_footprint_gate_enabled": str(
                self._cover_footprint_gate_enabled
            ).lower(),
            "cover_footprint_geometry_version": "cover-footprint-v1",
            "slab_book_window_geometry_version": "slab-book-window-v1",
            "proposal_sanity_filter_policy": (
                self._proposal_sanity_filter_config.policy_name
            ),
            "dino_reference_model": getattr(
                app_settings,
                "DINO_REFERENCE_MODEL_ID",
                "facebook/dinov3-vits16-pretrain-lvd1689m",
            ),
            "dino_reference_enabled": str(
                bool(getattr(app_settings, "DINO_REFERENCE_ANOMALY_ENABLED", False))
            ).lower(),
            "clean_reference_provider_order": "local,s3,gocollect,coverbrowser",
            "vlm_provider": vlm_provider,
            "vlm_model": vlm_model,
            "vlm_fallback_models": vlm_fallback_models,
            "qwen_codex_judge_flow": os.getenv(QWEN_CODEX_JUDGE_FLOW_ENV, "off"),
            "describe_model": describe_model,
            "describe_fallback_models": describe_fallback_models,
            "family_knowledge_card_set": getattr(
                self._lane_runtime,
                "knowledge_card_set_id",
                "disabled",
            ),
            "family_knowledge_card_schema": getattr(
                self._lane_runtime,
                "knowledge_card_schema_version",
                "",
            ),
            "vlm_reject_auto_prune_policy": _VLM_REJECT_AUTO_PRUNE_POLICY_VERSION,
            "detector_resolution_mode": (
                "mixed"
                if len({v.get("resolution_mode") for v in view_resolution.values()}) > 1
                else next(
                    iter({v.get("resolution_mode") for v in view_resolution.values()}),
                    "working",
                )
            ),
        }
        telemetry_snapshot = {
            "audit_registrations": dict((cross_view_ctx or {}).get("registrations", {})),
            "staged_judge_images": self._staged_judge_images if self._staged_triage_mode == "active" else None,
            "vlm_calls": vlm_calls,
            "vlm_successes": vlm_successes,
            "vlm_failures": vlm_failures,
            "vlm_skipped_by_confidence_floor": vlm_skipped_by_confidence_floor,
            "vlm_skipped_by_call_cap": vlm_skipped_by_call_cap,
            "vlm_ms": round(vlm_ms, 1),
            "locked_defect_merge": {
                "mode": locked_merge_mode,
                "policy": LOCKED_COMBINE_POLICY if locked_merge_mode == "combine" else None,
                "duplicates_flagged": sum(
                    1 for d in all_defects if d.is_duplicate and d.primary_view == d.view
                ),
                "boxes_grown": sum(1 for d in all_defects if d.merge_policy),
                "members_released": sum(1 for d in all_defects if d.merge_released_from),
                "members_refolded": sum(len(d.merge_refolded_member_ids) for d in all_defects),
                "max_growth": LOCKED_COMBINE_MAX_GROWTH,
                "max_member_view_share": LOCKED_COMBINE_MAX_MEMBER_VIEW_SHARE,
                "max_members": dict(LOCKED_COMBINE_MAX_MEMBERS),
            },
            "same_photo_merge_shadow": same_photo_merge_shadow_record,
            "qwen_codex_judge_flow_enabled": _qwen_codex_reviewer_sheets_enabled(),
            "shadow_memory_judge_calls": shadow_memory_judge_calls,
            "shadow_memory_judge_successes": shadow_memory_judge_successes,
            "shadow_memory_judge_failures": shadow_memory_judge_failures,
            "shadow_memory_judge_ms": round(shadow_memory_judge_ms, 1),
            "shadow_memory_judge_pairs": _shadow_memory_judge_pairs(
                all_detection_dicts
            ),
            "budget_expanded": False,
            "capped": False,
            "cap_reason": None,
            "pipeline_ms": pipeline_ms,
            "stage_timings_by_view": stage_timings_by_view,
            "stage_timing_totals_ms": stage_timing_totals_ms,
            "dino_reference_proposals": dino_proposal_total,
            "dino_reference_ms": round(dino_total_ms, 1),
            "dino_reference_statuses": [
                str(record.get("status", "")) for record in dino_status_records
            ],
            "dino_reference_status_records": dino_status_records,
            "clean_reference_diff_regions": clean_diff_region_total,
            "clean_reference_diff_ms": round(clean_diff_total_ms, 1),
            "clean_reference_diff_status_records": clean_diff_status_records,
            "appearance_lane_telemetry_records": appearance_lane_telemetry_records,
            "gold_roi_proposals": gold_roi_proposal_total,
            "gold_roi_proposals_by_view": gold_roi_proposals_by_view,
            "gold_roi_human_review_required_count": gold_roi_human_review_required_count,
            "audit_single_mode": is_audit_single,
            "view_resolution": view_resolution,
            "detector_resolution_mode": model_versions["detector_resolution_mode"],
            "max_vlm_calls_per_view": judge_call_cap,
            "vlm_call_cap_env": judge_call_cap_env,
            "vlm_parse_failures_by_model": vlm_parse_failures_by_model,
            "vlm_terminal_parse_failures_by_model": (
                vlm_terminal_parse_failures_by_model
            ),
            "bouncer_outcomes": bouncer_outcomes,
            "vlm_reject_auto_prune": {
                "enabled": _bool_env(_VLM_REJECT_AUTO_PRUNE_ENV, True),
                "policy_version": _VLM_REJECT_AUTO_PRUNE_POLICY_VERSION,
                "families": sorted(self._vlm_reject_auto_prune_families()),
                "require_single_source": _bool_env(
                    _VLM_REJECT_REQUIRE_SINGLE_SOURCE_ENV,
                    True,
                ),
                "pruned_count": sum(vlm_reject_auto_pruned_by_class.values()),
                "by_class": dict(sorted(vlm_reject_auto_pruned_by_class.items())),
                "by_view": dict(sorted(vlm_reject_auto_pruned_by_view.items())),
                "records": vlm_reject_auto_pruned_records,
            },
            "detector_grade_fallback_used": detector_grade_fallback_used,
            "detector_grade_fallback_count": detector_grade_fallback_count,
            "human_review_budget_per_cover": human_review_budget_per_cover,
            "human_review_budget_mode": human_review_budget_info["mode"],
            "human_review_budget_audit_adaptive_reason": human_review_budget_info[
                "audit_adaptive_reason"
            ],
            "human_review_budget_audit_region_cluster_count": human_review_budget_info[
                "audit_region_cluster_count"
            ],
            "human_review_budget_audit_candidate_count": human_review_budget_info[
                "audit_candidate_count"
            ],
            "human_review_budget_audit_candidate_density_budget": human_review_budget_info[
                "audit_candidate_density_budget"
            ],
            "human_review_budget_audit_candidates_per_slot": human_review_budget_info[
                "audit_candidates_per_slot"
            ],
            "human_review_budget_floor": human_review_budget_info["floor"],
            "human_review_budget_cap": human_review_budget_info["cap"],
            "human_review_budget_used_count": human_review_budget_used_count,
            "rebox_reclass_review": rebox_reclass_review_metrics,
            "zero_confirm_review_required": zero_confirm_review_required,
            "zero_confirm_review_reason": zero_confirm_review_reason,
            "zero_confirm_review_candidate_count": zero_confirm_review_candidate_count,
            "zero_confirm_review_selected_count": zero_confirm_review_selected_count,
            "zero_confirm_review_suppressed_count": zero_confirm_review_suppressed_count,
            "zero_confirm_review_top_k": zero_confirm_review_top_k,
            "zero_confirm_gemini_review_recommended": zero_confirm_gemini_review_recommended,
            "rejected_region_review": rejected_region_review_metrics,
            "clean_cover_possible": clean_cover_possible,
            "proposal_source_health_by_view": self._proposal_health_by_view_for_current_run(),
            "proposal_source_health_required_views": sorted(required_views),
        }
        auto_accept_summary = None
        if self._lane_runtime.auto_accept_enabled:
            auto_accept_summary = aggregate_auto_accept_summary(
                auto_accept_evaluation_records,
                policy_version=self._lane_runtime.auto_accept_policy_version,
            )
            telemetry_snapshot["auto_accept_summary"] = auto_accept_summary
        proposal_geometry_metrics = _aggregate_geometry_snap_metrics(
            geometry_snap_metrics_by_view
        )
        telemetry_snapshot["proposal_geometry"] = proposal_geometry_metrics
        telemetry_snapshot["boxes_resized_after_snap"] = proposal_geometry_metrics[
            "totals"
        ]["boxes_resized_after_snap"]
        proposal_sanity_metrics = aggregate_proposal_sanity_stats(
            proposal_sanity_metrics_by_view
        )
        telemetry_snapshot["proposal_sanity_filter"] = proposal_sanity_metrics
        telemetry_snapshot["proposal_sanity_rejected"] = proposal_sanity_metrics[
            "totals"
        ]["rejected_detections"]
        cover_footprint_metrics = aggregate_cover_footprint_metrics(
            footprint_metrics_by_view
        )
        telemetry_snapshot["cover_footprint_gate"] = cover_footprint_metrics
        telemetry_snapshot["cover_footprint_rejected"] = cover_footprint_metrics[
            "totals"
        ]["rejected"]
        telemetry_snapshot["slab_book_windows"] = {
            view_name: dict(view_data.get("slab_book_window") or {})
            for view_name, view_data in session["views"].items()
            if view_data.get("slab_book_window")
        }

        return PremiumGradeResult(
            comic_id=comic_id,
            identity=(
                self.get_session_status(comic_id).identity
                if session.get("identity")
                else None
            ),
            slab_metadata=self._session_slab_metadata(session),
            intake_evidence_by_view=self._session_intake_evidence_by_view(session),
            metadata_edits=self._session_metadata_edits(session),
            cover_identity_evidence=self._session_cover_identity_evidence(session),
            identity_match_verdict=self._session_identity_match_verdict(session),
            current_grade=current_grade,
            potential_grade=potential_grade,
            grade_confidence=grade_confidence,
            grade_confidence_status=grade_confidence_status,
            page_quality=page_quality,
            dimension_scores=dimension_scores,
            views=view_evidences,
            defects=all_defects,
            grade_input_defect_ids=[defect.id for defect in accepted_active_defects],
            pressing=pressing,
            bouncer_health=bouncer_health,
            warnings=warnings,
            pipeline_ms=pipeline_ms,
            views_processed=len(view_evidences),
            model_version="harness-rfdetr-v2",
            model_versions=model_versions,
            policy_version=f"{CURRENT_POLICY_VERSION}-harness-rfdetr",
            telemetry_snapshot=telemetry_snapshot,
            auto_accept_summary=auto_accept_summary,
            job_mode=("audit_single" if is_audit_single else "premium_grade"),
            pipeline_action=("auditing" if is_audit_single else "grading"),
            grade_scope=("audit_only" if is_audit_single else "full_book"),
            grading_status=("not_requested" if is_audit_single else "pending_audit"),
        )

    def _slab_label_grade_result(
        self,
        comic_id: str,
        session: Dict[str, Any],
        *,
        t0: float,
    ) -> PremiumGradeResult:
        """Return an authoritative label result without any defect inference."""

        slab_metadata = self._session_slab_metadata(session)
        if slab_metadata is None or not slab_metadata.is_slabbed:
            raise ValueError("Slab label bypass requires confirmed slab metadata")
        label_grade = str(slab_metadata.label_grade or "").strip()
        if not label_grade:
            raise ValueError(
                "Confirmed slab is missing a readable label grade; defect grading "
                "remains bypassed. Retry label intake or enter the slab grade manually."
            )

        views: List[ViewEvidence] = []
        for view_name, view_data in (session.get("views") or {}).items():
            try:
                slot = ViewSlot(view_name)
            except ValueError:
                continue
            image_width = int(view_data.get("full_working_width") or view_data.get("width") or 1)
            image_height = int(view_data.get("full_working_height") or view_data.get("height") or 1)
            views.append(
                ViewEvidence(
                    view=slot,
                    original_filename=(
                        view_data.get("original_filename")
                        or view_data.get("filename")
                    ),
                    canonical_filename=view_data.get("canonical_filename"),
                    image_width=image_width,
                    image_height=image_height,
                    native_image_width=view_data.get("full_native_width") or view_data.get("native_width"),
                    native_image_height=view_data.get("full_native_height") or view_data.get("native_height"),
                    working_image_width=image_width,
                    working_image_height=image_height,
                    used_native_image=False,
                    resolution_mode="slab_label_only",
                    quality_gate=self._view_upload_quality(view_data),
                    defects=[],
                    inference_ms=0.0,
                )
            )

        intake_evidence = self._session_intake_evidence_by_view(session)
        front_intake = intake_evidence.get(ViewSlot.FRONT_FLAT.value)
        intake_vlm_calls = sum(
            1 for evidence in intake_evidence.values() if str(evidence.model or "").strip()
        )
        pipeline_ms = round((time.time() - t0) * 1000, 1)
        return PremiumGradeResult(
            comic_id=comic_id,
            identity=(
                self.get_session_status(comic_id).identity
                if session.get("identity")
                else None
            ),
            slab_metadata=slab_metadata,
            intake_evidence_by_view=intake_evidence,
            metadata_edits=self._session_metadata_edits(session),
            cover_identity_evidence=None,
            identity_match_verdict=self._session_identity_match_verdict(session),
            current_grade=label_grade,
            potential_grade=label_grade,
            grade_confidence=1.0,
            grade_confidence_status="slab_label_authoritative",
            grade_range=[float(label_grade), float(label_grade)],
            page_quality=slab_metadata.label_page_quality,
            dimension_scores={},
            views=views,
            defects=[],
            pressing=PressingAnalysis(
                notes=[
                    "Pressing and defect grading were not assessed while the comic is encapsulated. "
                    "Submit cracked-out raw images to request condition grading."
                ]
            ),
            warnings=[
                "Confirmed slab: label grade accepted as authoritative; YOLO, RF-DETR, "
                "clean-reference diff, DINO, and defect-judge lanes were bypassed."
            ],
            pipeline_ms=pipeline_ms,
            views_processed=len(views),
            model_version="slab-label-intake-v1",
            model_versions={
                "slab_grade_source": "label_ocr",
                "intake_vision_model": front_intake.model if front_intake else "unknown",
                "defect_detection": "bypassed_for_confirmed_slab",
            },
            policy_version="slab-label-authority-v1",
            telemetry_snapshot={
                "slab_label_grade_bypass": True,
                "bypass_reason": "confirmed_slab_label_grade_authoritative",
                "intake_vlm_calls": intake_vlm_calls,
                "defect_detection_calls": 0,
                "defect_judge_vlm_calls": 0,
                # Existing aggregate telemetry describes the grading/judge stage;
                # intake calls are reported separately above.
                "vlm_calls": 0,
                "vlm_ms": 0.0,
                "pipeline_ms": pipeline_ms,
            },
            job_mode=str(session.get("job_mode") or "premium_grade"),
            pipeline_action="grading",
            grade_scope="slab_label",
            grading_status="slab_label_authoritative",
        )


harness_pipeline = HarnessPipelineService()
