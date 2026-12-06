import asyncio
import time
import uuid
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, List, Optional

import numpy as np

from app.core.defect_aggregate import DefectAggregate, aggregate_grading_request
from app.core.telemetry import telemetry
from app.services.vision_client import VisionClient

from .grading_session import FullGradeRequest, FullGradingSession

# Optional torch imports for baseline classifier
try:
    import torch
    from torchvision import transforms

    TORCH_AVAILABLE = True
except ImportError:
    TORCH_AVAILABLE = False
    torch = None  # type: ignore
    transforms = None  # type: ignore


class PageQuality(str, Enum):
    WHITE = "white"
    OFF_WHITE = "off_white"
    CREAM = "cream"
    TAN = "tan"
    BRITTLE = "brittle"


@dataclass
class DefectResult:
    id: str
    type: str
    color_break: bool
    pressability: str
    fix_method_category: str
    safety_level: str
    expected_grade_delta_min: float
    expected_grade_delta_max: float
    bbox: list[float]
    confidence: float


@dataclass
class ModelResult:
    current_grade: str
    potential_grade: str
    defects: List[DefectResult]
    page_quality: str | None = None
    model_version: str = "0.1.0"


# Visual bands moved to grading_logic, imported above

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BASELINE_CLASSIFIER_ENV = "BASELINE_CLASSIFIER_CKPT"
BASELINE_NORM_ENV = "BASELINE_CLASSIFIER_NORM"
BASELINE_ARTIFACT_DIR = PROJECT_ROOT / "artifacts" / "baseline_classifier"
CLASSIFIER_INPUT_SIZE = 768

_BASELINE_CLASSIFIER_RUNNER = None
_BASELINE_CLASSIFIER_DISABLED = False


def get_model_version() -> str:
    return "0.1.0"


import hashlib
import random

from app.core.grading_logic import (
    EXAMPLE_JSON,
    GRADING_RUBRIC,
    _seeded_random_from_image,
    aggregate_results,
    calculate_iou,
    get_prompt_for_role,
)
from app.core.condition_grading import (
    compute_grade_from_profile,
    reload_rules,
    score_to_grade,
)
from app.core.defect_mapper import get_defect_mapper
from app.core.grading_rules_loader import load_grading_rules
from app.core.image_preprocess import IMAGENET_STATS, NormalizationStats
from app.models.analysis import AnalysisResult, Defect

# Conditional import for baseline classifier (requires torch)
if TORCH_AVAILABLE:
    from app.models.baseline_classifier import load_classifier_checkpoint
else:
    load_classifier_checkpoint = None  # type: ignore

# Visual bands for defects (normalized coordinates 0.0-1.0)
SPINE_X_MIN = 0.0
SPINE_X_MAX = 0.15
STAPLE_X_MIN = 0.45
STAPLE_X_MAX = 0.55


import os
import tempfile
from typing import List, Tuple

from PIL import Image


def slice_image_into_quadrants(image_path: str) -> List[Tuple[str, "RoiRegion"]]:
    """
    Slices image into 4 overlapping quadrants using app.core.roi definitions.
    Returns list of (temp_file_path, region_enum).
    """
    from app.core.roi import RoiRegion, get_roi_slice

    img = Image.open(image_path)
    w, h = img.size

    results = []

    # We'll use the 4 quadrant enums
    regions = [RoiRegion.TL, RoiRegion.TR, RoiRegion.BL, RoiRegion.BR]

    for i, region in enumerate(regions):
        # Get normalized slice with overlap
        n_slice = get_roi_slice(region, overlap=0.05)

        # Convert to pixels
        x1 = int(n_slice[0] * w)
        y1 = int(n_slice[1] * h)
        x2 = int(n_slice[2] * w)
        y2 = int(n_slice[3] * h)

        # Clamp to image bounds
        x1 = max(0, x1)
        y1 = max(0, y1)
        x2 = min(w, x2)
        y2 = min(h, y2)

        box = (x1, y1, x2, y2)

        # Crop and save
        crop = img.crop(box)

        # Create temp file
        fd, path = tempfile.mkstemp(suffix=f"_{region.value}.jpg")
        os.close(fd)
        crop.save(path, quality=95)

        # Store path and region
        results.append((path, region))

    return results


class BaselineClassifierRunner:
    """Lightweight wrapper around the baseline classifier checkpoint."""

    def __init__(
        self,
        checkpoint_path: str | Path | None = None,
        norm_stats_path: str | Path | None = None,
        threshold: float = 0.4,
        top_k: int = 3,
        input_size: int = CLASSIFIER_INPUT_SIZE,
    ) -> None:
        self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        self.checkpoint_path = self._resolve_checkpoint(checkpoint_path)
        self.model, metadata = load_classifier_checkpoint(
            self.checkpoint_path, self.device, strict=False
        )
        self.class_names = metadata.get("class_names", [])
        if not self.class_names:
            raise ValueError("Classifier checkpoint missing class name metadata")
        self.norm_stats = self._load_norm_stats(norm_stats_path)
        self.transform = transforms.Compose(
            [
                transforms.Resize(
                    (input_size, input_size), interpolation=Image.Resampling.BICUBIC
                ),
                transforms.ToTensor(),
                transforms.Normalize(
                    mean=self.norm_stats.mean, std=self.norm_stats.std
                ),
            ]
        )
        self.rules = load_grading_rules()
        self.threshold = threshold
        self.top_k = top_k
        self.model_version = f"baseline-classifier/{self.model.backbone_name}"

    def _resolve_checkpoint(self, checkpoint_path: str | Path | None) -> Path:
        if checkpoint_path:
            path = Path(checkpoint_path)
            if path.exists():
                return path
        env_path = os.getenv(BASELINE_CLASSIFIER_ENV)
        if env_path:
            env_candidate = Path(env_path)
            if env_candidate.exists():
                return env_candidate
        latest = BASELINE_ARTIFACT_DIR / "latest.pt"
        if latest.exists():
            return latest
        best_ref = BASELINE_ARTIFACT_DIR / "best_checkpoint.txt"
        if best_ref.exists():
            candidate = (
                BASELINE_ARTIFACT_DIR / best_ref.read_text(encoding="utf-8").strip()
            ).resolve()
            if candidate.exists():
                return candidate
        raise FileNotFoundError("Baseline classifier checkpoint not found.")

    def _load_norm_stats(self, override: str | Path | None) -> NormalizationStats:
        if override:
            path = Path(override)
            if path.exists():
                return NormalizationStats.from_json(path)
        env_path = os.getenv(BASELINE_NORM_ENV)
        if env_path and Path(env_path).exists():
            return NormalizationStats.from_json(env_path)
        default_path = PROJECT_ROOT / "data" / "preprocess" / "norm_stats.json"
        if default_path.exists():
            return NormalizationStats.from_json(default_path)
        return IMAGENET_STATS

    def _load_tensor(self, image_path: str) -> Any:  # torch.Tensor when available
        image = Image.open(image_path).convert("RGB")
        tensor = self.transform(image).unsqueeze(0)
        return tensor.to(self.device, non_blocking=True)

    def _pressability(self, pressable_value) -> str:
        if pressable_value in (True, "always"):
            return "high"
        if pressable_value == "sometimes":
            return "medium"
        return "none"

    def _base_deduction(self, defect_rule: dict) -> float:
        """Mildest band's base deduction, in POINTS (cg_points_v1).

        The classifier carries no measured extent here, so the mildest band is
        the honest floor; severity resolution happens downstream in the
        canonical engine when extent evidence exists.
        """
        bands = defect_rule.get("severity_bands") or []
        if bands:
            return float(bands[0].get("base_deduction", 2.0))
        return 2.0

    def _fix_method(self, pressability: str, category: str) -> str:
        if pressability != "none":
            return "standard_dry_press"
        if category in {"surface", "stain"}:
            return "cleaning"
        return "specialized_restoration"

    def _probabilities_to_defects(
        self, probabilities: np.ndarray, role: str
    ) -> List[Defect]:
        ranked = np.argsort(probabilities)[::-1]
        defects: List[Defect] = []
        for idx in ranked[: self.top_k]:
            score = float(probabilities[idx])
            if score < self.threshold:
                continue
            label = self.class_names[idx]
            defect_rule = self.rules.get("defects", {}).get(label, {})
            pressability = self._pressability(defect_rule.get("pressable"))
            category = defect_rule.get("category", "surface")
            delta = self._base_deduction(defect_rule)
            defects.append(
                Defect(
                    id=str(uuid.uuid4()),
                    type=label,
                    color_break=category in {"spine", "corner", "structural"},
                    pressability=pressability,
                    fix_method_category=self._fix_method(pressability, category),
                    safety_level="medium",
                    expected_grade_delta_min=delta,
                    expected_grade_delta_max=min(delta * 1.5, 20.0),
                    bbox=[0.0, 0.0, 1000.0, 1000.0],
                    confidence=score,
                )
            )
        return defects

    def _estimate_grades(self, defects: List[Defect]) -> tuple[str, str]:
        """Score-space estimate for single-image quick look (points)."""
        current = 100.0
        for defect in defects:
            current -= defect.expected_grade_delta_min
        current = max(0.5, min(97.9, current))
        potential = current
        improvement = sum(
            3.0 for defect in defects if defect.pressability in {"high", "medium"}
        )
        potential = min(97.9, potential + improvement)
        return f"{float(score_to_grade(current)[0]):.1f}", f"{float(score_to_grade(potential)[0]):.1f}"

    def run(self, image_path: str, role: str) -> AnalysisResult:
        tensor = self._load_tensor(image_path)
        with torch.no_grad():
            logits = self.model(tensor)
            probabilities = torch.sigmoid(logits).squeeze(0).cpu().numpy()
        defects = self._probabilities_to_defects(probabilities, role)
        current_grade, potential_grade = self._estimate_grades(defects)
        return AnalysisResult(
            current_grade=current_grade,
            potential_grade=potential_grade,
            defects=defects,
            page_quality=None,
            roi={},
            mode="baseline_classifier",
            model_version=self.model_version,
        )


def get_baseline_classifier_runner() -> Optional["BaselineClassifierRunner"]:
    global _BASELINE_CLASSIFIER_RUNNER, _BASELINE_CLASSIFIER_DISABLED

    # Torch is required for baseline classifier
    if not TORCH_AVAILABLE:
        return None

    if _BASELINE_CLASSIFIER_RUNNER is not None:
        return _BASELINE_CLASSIFIER_RUNNER
    if _BASELINE_CLASSIFIER_DISABLED:
        return None
    try:
        _BASELINE_CLASSIFIER_RUNNER = BaselineClassifierRunner()
    except FileNotFoundError:
        _BASELINE_CLASSIFIER_DISABLED = True
        return None
    except Exception as exc:  # noqa: BLE001
        print(f"[baseline_classifier] initialization failed: {exc}")
        _BASELINE_CLASSIFIER_DISABLED = True
        return None
    return _BASELINE_CLASSIFIER_RUNNER


async def quick_grade_inference(
    image_path: str, role: str = "front_cover", comic_id: str = "unknown"
) -> AnalysisResult:
    """
    Perform inference on a single image.
    Delegates to VisionEnsemble for robust analysis (including Tiling).
    """
    # Avoid circular import — use singleton (avoids reloading YOLO per request)
    from app.services.vision_ensemble import get_ensemble

    ensemble = get_ensemble()

    try:
        # VisionEnsemble handles Tiling, Prompts, and Aggregation internally
        result = await ensemble.run(image_path, role=role, comic_id=comic_id)
        return result
    except Exception as e:
        print(f"Ensemble failed in quick_grade_inference: {e}")
        # Safe fallback
        return AnalysisResult(
            current_grade="0.5",
            potential_grade="0.5",
            defects=[],
            mode="error",
            model_version="error",
        )


# ---------------------------------------------------------------------------
# compute_full_grade: thin adapter over the canonical engine.
#
# Converts per-view Defect lists into SAHIDetections, applies VIEW MULTIPLIERS
# (rules.roles weights) to evidence severity BEFORE dimension aggregation —
# they previously applied only on the retired Engine-1 path; they now apply
# uniformly (deliberate behaviour change, see wo20260821A step 10).
# ---------------------------------------------------------------------------

# Point-delta thresholds for inferring rust severity (x10.5 of the legacy
# 0.5 / 1.0 grade-point cutoffs).
_RUST_MODERATE_ABOVE_POINTS = 5.25
_RUST_HEAVY_ABOVE_POINTS = 10.5

# Points-per-severity-unit used to convert point deltas back to the mapper's
# 1-10 severity scale (the inverse of dimension weight x normalization).
_POINTS_PER_SEVERITY_UNIT = 10.5


def _profile_from_request(
    request: FullGradeRequest, rules: dict
) -> Any:  # ConditionProfile
    """Build a ConditionProfile directly from per-view defects.

    Each defect lands EXACTLY its intended point total into the profile:
      points = d.expected_grade_delta_min * view_weight   (rules.roles)
    The canonical engine later multiplies each dimension contribution by the
    CONFIG dimension weights (aggregation.dimension_weights). To survive that
    re-weighting, severity_normalized is scaled by the defect's own
    config-weight footprint:

      footprint = sum(config_dim_weight[dim.name] * dim.weight for dim in mapping)
      severity_normalized = points / footprint        (clamped to [0, 1])

    so total attributed points == expected points regardless of how many
    dimensions the defect maps across. Clamp shortfall is accepted silently
    only above the clamp ceiling (a single defect cannot deduct more than its
    normalized ceiling allows).
    """
    from app.core.condition_profile import ConditionProfile

    role_map = {
        "front_cover": request.front,
        "back_cover": request.back,
        "interior_page": request.interior,
        "staples_centerfold": request.staples,
    }

    config_weights = rules["aggregation"].get("dimension_weights", {})
    profile = ConditionProfile()
    mapper = get_defect_mapper()

    for role, result in role_map.items():
        if not result or not result.defects:
            continue
        view_weight = float(rules["roles"].get(role, {}).get("weight", 1.0))
        for d in result.defects:
            if d.type not in rules["defects"]:
                continue
            mapping = mapper.get_mapping(d.type)
            if not mapping or not mapping.dimensions:
                continue
            points = float(d.expected_grade_delta_min) * view_weight
            footprint = sum(
                float(config_weights.get(dim.name, 1.0)) * float(dim.weight)
                for dim in mapping.dimensions
            )
            if footprint <= 0:
                continue
            severity_normalized = min(1.0, max(0.0, points / footprint))
            # Resolve the severity band from the UNWEIGHTED delta so the
            # engine's pricing (band_price x view_multiplier) applies view
            # weight exactly ONCE. Comparing against weighted points here
            # would double-discount non-front roles (Kimi review, Major-3).
            band_id = _best_band_for_points(
                rules, d.type, float(d.expected_grade_delta_min)
            )
            for dim in mapping.dimensions:
                try:
                    dimension = profile.get_dimension(dim.name)
                except ValueError:
                    continue
                dimension.add_contribution(
                    detection_id=d.id or str(uuid.uuid4()),
                    defect_type=d.type,
                    weight=dim.weight,
                    severity_normalized=severity_normalized,
                    severity_label="unspecified",
                )
                detail = dimension.contribution_details[-1]
                if band_id is not None:
                    detail["severity_band"] = band_id
                    if view_weight != 1.0:
                        detail["view_multiplier"] = view_weight

    return profile


def _best_band_for_points(
    rules: dict, defect_type: str, points: float
) -> Optional[str]:
    """Band whose base_deduction lands closest to the intended points."""
    entry = rules.get("defects", {}).get(defect_type) or {}
    bands = entry.get("severity_bands") or []
    if not bands:
        return None

    def dist(b):
        return abs(float(b.get("base_deduction", 0.0)) - points)

    return str(min(bands, key=dist).get("id"))


def _apply_page_quality_cap(result, request: FullGradeRequest, rules: dict, caps: list):
    interior = request.interior
    pq = interior.page_quality if interior else None
    if not pq:
        return None
    cap_score = float(
        rules["page_quality"].get(pq, {}).get("score_cap", 100.0)
    )
    if result.current_score > cap_score:
        grade_str, label = score_to_grade(cap_score)
        result.current_score = cap_score
        result.current_grade_str = grade_str
        result.current_grade_label = label
        result.current_grade = float(grade_str)
        if result.potential_grade > result.current_grade:
            result.potential_score = min(result.potential_score, cap_score)
            p_str, p_lbl = score_to_grade(result.potential_score)
            result.potential_grade_str = p_str
            result.potential_grade_label = p_lbl
            result.potential_grade = float(p_str)
        caps.append(f"page_quality:{pq}")
        result.notes.append(f"Capped by page quality '{pq}' at {cap_score:.1f} pts")
    return pq


def _apply_staple_rust_cap(result, request: FullGradeRequest, rules: dict, caps: list):
    staples = request.staples
    if not staples or not staples.defects:
        return
    rust_defects = [d for d in staples.defects if d.type == "staple_rust"]
    if not rust_defects:
        return
    caps_cfg = rules["defects"].get("staple_rust", {}).get("score_caps") or {}
    if not caps_cfg:
        return
    min_cap = 100.0
    for d in rust_defects:
        if d.expected_grade_delta_min > _RUST_HEAVY_ABOVE_POINTS:
            severity = "heavy"
        elif d.expected_grade_delta_min > _RUST_MODERATE_ABOVE_POINTS:
            severity = "moderate"
        else:
            severity = "light"
        cap = float(caps_cfg.get(severity, 100.0))
        min_cap = min(min_cap, cap)
    if result.current_score > min_cap:
        grade_str, label = score_to_grade(min_cap)
        result.current_score = min_cap
        result.current_grade_str = grade_str
        result.current_grade_label = label
        result.current_grade = float(grade_str)
        if result.potential_grade > result.current_grade:
            result.potential_score = min(result.potential_score, min_cap)
            p_str, p_lbl = score_to_grade(result.potential_score)
            result.potential_grade_str = p_str
            result.potential_grade_label = p_lbl
            result.potential_grade = float(p_str)
        caps.append("staple_rust")


def compute_full_grade(request: FullGradeRequest) -> FullGradingSession:
    """
    Thin adapter over the canonical score-space engine
    (app.core.condition_grading.compute_grade_from_profile). Retained for API
    signature compatibility (routes_analyze, grading_service).
    """
    reload_rules()  # adapter is request-scoped; pick up config edits in dev
    rules = load_grading_rules()
    aggregate = aggregate_grading_request(request)

    profile = _profile_from_request(request, rules)

    result = compute_grade_from_profile(profile)

    caps_applied = list(result.caps_applied)
    pq = _apply_page_quality_cap(result, request, rules, caps_applied)
    _apply_staple_rust_cap(result, request, rules, caps_applied)
    result.caps_applied = caps_applied

    # Notes
    notes = []
    if request.front:
        notes.append(f"Front cover grade: {request.front.current_grade} (est)")
    if pq:
        notes.append(f"Page Quality: {pq}")
    notes.extend(result.notes)
    if caps_applied:
        notes.append(f"Caps applied: {', '.join(caps_applied)}")

    # Check for incomplete scan
    missing_roles = []
    if not request.back:
        missing_roles.append("back cover")
    if not request.interior:
        missing_roles.append("interior page")
    if not request.staples:
        missing_roles.append("staples/centerfold")

    if missing_roles:
        notes.append(
            f"Grading based on incomplete scan: missing {', '.join(missing_roles)}."
        )

    return FullGradingSession(
        session_id=str(uuid.uuid4()),
        front=request.front,
        back=request.back,
        interior=request.interior,
        staples=request.staples,
        final_grade=result.current_grade_str,
        final_potential_grade=result.potential_grade_str,
        page_quality=pq,
        notes=notes,
        deduction_breakdown={
            k: round(v, 2) for k, v in result.deduction_breakdown.items()
        },
        caps_applied=caps_applied,
        defect_count_total=aggregate.total,
        defect_count_by_view=aggregate.by_view,
        defect_count_by_type=aggregate.by_type,
        defect_count_by_severity=aggregate.by_severity,
        defect_count_by_pressability=aggregate.by_pressability,
        defect_risk_tags=sorted(set(result.risk_tags) | set(caps_applied)),
    )
