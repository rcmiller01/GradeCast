"""
Heuristics Engine — Class-specific CV feature extraction for defect validation.

Sits between YOLO/M2F proposals and the quality gate in the premium pipeline.
Uses lightweight OpenCV feature extraction (no ML model) to validate whether
a proposed defect region actually looks like the claimed defect class.

Three-way decision routing:
  - ACCEPT: Strong heuristic match + valid mask → passes to grade computation
  - ESCALATE: Ambiguous features or weak mask → routes to VLM for confirmation
  - REJECT: Missing physical cues or degenerate mask → dropped

Design principles:
  - Each defect class has a dedicated analyzer with domain-specific features
  - class_match_score (0-1): Does the crop look like this defect class?
  - severity_signal (0-1): If valid, how severe is it?
  - These are intentionally separate — a clear crease can be minor or major
  - Feature flag controlled: ENABLE_HEURISTICS_STAGE env var

Usage:
    from app.services.heuristics_engine import heuristics_engine
    result = heuristics_engine.analyze(crop, "crease_bend", mask_rle, confidence)
    if result.decision == "reject":
        # Drop this detection
"""

import logging
import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image

logger = logging.getLogger(__name__)

# Try importing OpenCV — gracefully degrade if not available
try:
    import cv2
    CV2_AVAILABLE = True
except ImportError:
    CV2_AVAILABLE = False
    logger.warning("cv2 not available — heuristics engine will use fallback mode")


# ---------------------------------------------------------------------------
# Decision enum and result dataclass
# ---------------------------------------------------------------------------

class HeuristicDecision(str, Enum):
    """Three-way routing decision from heuristics analysis."""
    ACCEPT = "accept"
    ESCALATE = "escalate"
    REJECT = "reject"


@dataclass
class HeuristicResult:
    """Result of heuristic analysis on a single detection."""
    decision: HeuristicDecision
    class_match_score: float       # 0-1: Does this crop look like the claimed class?
    severity_signal: float         # 0-1: If valid, how severe?
    features: Dict[str, float]     # Raw extracted feature values
    reason: str                    # Human-readable explanation
    analyzer_name: str             # Which analyzer produced this

    @property
    def should_accept(self) -> bool:
        return self.decision == HeuristicDecision.ACCEPT

    @property
    def should_reject(self) -> bool:
        return self.decision == HeuristicDecision.REJECT


# ---------------------------------------------------------------------------
# Per-class thresholds
# ---------------------------------------------------------------------------

# Per-class accept/reject thresholds for class_match_score.
# accept_above: score >= this → ACCEPT
# reject_below: score <= this → REJECT
# between: → ESCALATE
CLASS_THRESHOLDS: Dict[str, Dict[str, float]] = {
    "crease_bend":     {"accept_above": 0.55, "reject_below": 0.20},
    "spine_stress":    {"accept_above": 0.50, "reject_below": 0.15},
    "tear_chip":       {"accept_above": 0.55, "reject_below": 0.25},
    "stain":           {"accept_above": 0.50, "reject_below": 0.20},
    "foxing":          {"accept_above": 0.60, "reject_below": 0.25},
    "writing_marking": {"accept_above": 0.55, "reject_below": 0.20},
    "surface_wear":    {"accept_above": 0.45, "reject_below": 0.15},
    "corner_wear":     {"accept_above": 0.50, "reject_below": 0.20},
    "tape":            {"accept_above": 0.50, "reject_below": 0.20},
    "spine_issue":     {"accept_above": 0.55, "reject_below": 0.20},
    "water_damage":    {"accept_above": 0.50, "reject_below": 0.20},
    "color_fading":    {"accept_above": 0.45, "reject_below": 0.15},
    "staple_issue":    {"accept_above": 0.45, "reject_below": 0.15},
    # Classes with minimal training data — permissive thresholds
    "staple_detached": {"accept_above": 0.40, "reject_below": 0.10},
    "detached_cover":  {"accept_above": 0.40, "reject_below": 0.10},
    "missing_piece":   {"accept_above": 0.40, "reject_below": 0.10},
}

# Default for unknown classes
DEFAULT_THRESHOLDS = {"accept_above": 0.45, "reject_below": 0.15}

# These families can impose hard grade ceilings or restoration/structural
# consequences. A heuristic match may help prioritize them, but it should never
# be the sole accept signal.
HEURISTIC_ACCEPT_REVIEW_ONLY_CLASSES = {
    "tape",
    "spine_issue",
    "staple_detached",
    "detached_cover",
    "missing_piece",
}


# ---------------------------------------------------------------------------
# Utility: mask decode
# ---------------------------------------------------------------------------

def _decode_mask_rle(mask_rle: Optional[str], h: int, w: int) -> Optional[np.ndarray]:
    """Decode COCO RLE mask string to binary numpy array."""
    if mask_rle is None:
        return None
    try:
        import pycocotools.mask as mask_util
        import json as _json
        rle_dict = _json.loads(mask_rle) if isinstance(mask_rle, str) else mask_rle
        mask = mask_util.decode(rle_dict)
        return mask.astype(np.uint8)
    except Exception:
        return None


def _pil_to_gray(crop: Image.Image) -> np.ndarray:
    """Convert PIL image to grayscale numpy array."""
    return np.array(crop.convert("L"))


def _pil_to_bgr(crop: Image.Image) -> np.ndarray:
    """Convert PIL image to BGR numpy array for OpenCV."""
    return cv2.cvtColor(np.array(crop.convert("RGB")), cv2.COLOR_RGB2BGR)


# ---------------------------------------------------------------------------
# Base analyzer
# ---------------------------------------------------------------------------

def _bbox_cx_cy(bbox_normalized_xyxy: Optional[List[float]]) -> Tuple[float, float]:
    """Return (cx, cy) in [0,1] from normalized xyxy, or (0.5, 0.5) if unknown."""
    if bbox_normalized_xyxy and len(bbox_normalized_xyxy) == 4:
        x1, y1, x2, y2 = bbox_normalized_xyxy
        return (x1 + x2) / 2.0, (y1 + y2) / 2.0
    return 0.5, 0.5


def _bbox_width(bbox_normalized_xyxy: Optional[List[float]]) -> float:
    """Return normalized box width, or 0.0 if unknown."""
    if bbox_normalized_xyxy and len(bbox_normalized_xyxy) == 4:
        return bbox_normalized_xyxy[2] - bbox_normalized_xyxy[0]
    return 0.0


class BaseAnalyzer:
    """Base class for defect-specific heuristic analyzers."""

    name: str = "base"

    def analyze(
        self,
        crop: Image.Image,
        mask: Optional[np.ndarray],
        yolo_confidence: float,
        bbox_normalized_xyxy: Optional[List[float]] = None,
    ) -> HeuristicResult:
        """Override in subclasses."""
        return HeuristicResult(
            decision=HeuristicDecision.ESCALATE,
            class_match_score=0.5,
            severity_signal=0.5,
            features={},
            reason="no analyzer implemented",
            analyzer_name=self.name,
        )

    def _apply_decision(
        self,
        class_match_score: float,
        severity_signal: float,
        features: Dict[str, float],
        reason: str,
        defect_class: str,
        mask_valid: bool,
    ) -> HeuristicResult:
        """Apply the standard three-way decision policy."""
        thresholds = CLASS_THRESHOLDS.get(defect_class, DEFAULT_THRESHOLDS)
        accept_above = thresholds["accept_above"]
        reject_below = thresholds["reject_below"]

        # v2 acceptance policy:
        # When mask is present: accept at standard threshold (higher confidence)
        # When no mask (passthrough mode): accept at elevated threshold (+0.10)
        # This allows the heuristics to function in YOLO-only pipelines
        # while still being stricter without spatial mask evidence.
        if mask_valid and class_match_score >= accept_above:
            decision = HeuristicDecision.ACCEPT
        elif not mask_valid and class_match_score >= accept_above + 0.10:
            decision = HeuristicDecision.ACCEPT
        elif class_match_score <= reject_below:
            decision = HeuristicDecision.REJECT
        else:
            decision = HeuristicDecision.ESCALATE

        return HeuristicResult(
            decision=decision,
            class_match_score=class_match_score,
            severity_signal=severity_signal,
            features=features,
            reason=reason,
            analyzer_name=self.name,
        )


# ---------------------------------------------------------------------------
# Crease / Bend analyzer
# ---------------------------------------------------------------------------

class CreaseBendAnalyzer(BaseAnalyzer):
    """
    Creases have linear edge structure with local contrast change.

    Key features:
    - edge_density: Canny edge density in mask region
    - linearity: Hough line coverage (creases are linear)
    - contrast_delta: Local contrast difference across crease line
    - location_score: Spatial prior — creases bias toward right (opening) edge.
        cx > 0.60 → high score; cx < 0.15 is valid only if box is wide (full-book fold).
    """

    name = "crease_bend"

    def analyze(
        self,
        crop: Image.Image,
        mask: Optional[np.ndarray],
        yolo_confidence: float,
        bbox_normalized_xyxy: Optional[List[float]] = None,
    ) -> HeuristicResult:
        if not CV2_AVAILABLE:
            return self._apply_decision(0.5, 0.5, {}, "cv2 unavailable", self.name, mask is not None)

        gray = _pil_to_gray(crop)
        h, w = gray.shape

        # Edge density in ROI
        edges = cv2.Canny(gray, 50, 150)

        if mask is not None and mask.shape == gray.shape:
            roi_edges = edges * mask
            roi_pixels = mask.sum()
        else:
            roi_edges = edges
            roi_pixels = h * w

        edge_count = roi_edges.sum() / 255.0
        edge_density = edge_count / max(roi_pixels, 1)

        # Linearity via Hough lines
        lines = cv2.HoughLinesP(
            roi_edges, 1, np.pi / 180, threshold=20,
            minLineLength=min(h, w) * 0.15, maxLineGap=10,
        )
        # OpenCV commonly returns (N, 1, 4), but some builds/wrappers provide
        # the equivalent flat (N, 4) shape. Normalize both before consuming
        # line coordinates so a scalar np.int32 is never unpacked as a contour.
        line_values = np.asarray(lines).reshape(-1) if lines is not None else np.array([])
        complete_line_values = line_values.size - (line_values.size % 4)
        line_segments = line_values[:complete_line_values].reshape(-1, 4)
        line_count = len(line_segments)
        # Normalize: 1-5 lines is expected for a crease
        linearity = min(line_count / 3.0, 1.0) if line_count > 0 else 0.0

        # Contrast delta: average gradient magnitude in ROI
        grad_x = cv2.Sobel(gray, cv2.CV_64F, 1, 0, ksize=3)
        grad_y = cv2.Sobel(gray, cv2.CV_64F, 0, 1, ksize=3)
        grad_mag = np.sqrt(grad_x**2 + grad_y**2)

        if mask is not None and mask.shape == gray.shape:
            contrast_vals = grad_mag[mask > 0]
        else:
            contrast_vals = grad_mag.ravel()

        contrast_delta = float(np.mean(contrast_vals)) / 255.0 if len(contrast_vals) > 0 else 0.0

        # Spatial prior: creases bias toward right (opening) edge of cover.
        # Full-book folds are valid at left/spine but only if the box is wide.
        cx, _ = _bbox_cx_cy(bbox_normalized_xyxy)
        box_w = _bbox_width(bbox_normalized_xyxy)
        if bbox_normalized_xyxy is None:
            location_score = 0.5  # unknown position — neutral
        elif cx > 0.60:
            location_score = 1.0  # right edge — expected zone
        elif cx < 0.15 and box_w > 0.50:
            location_score = 0.80  # spine-area wide box = full-book fold (rare, valid)
        elif cx < 0.15:
            location_score = 0.10  # spine-area narrow box = likely FP
        else:
            location_score = 0.50  # mid-cover — possible but uncommon

        # Composite class_match_score
        # Creases need edges (0.32w), linearity (0.28w), contrast (0.20w), location (0.20w)
        class_match_score = (
            0.32 * min(edge_density / 0.15, 1.0)
            + 0.28 * linearity
            + 0.20 * min(contrast_delta / 0.20, 1.0)
            + 0.20 * location_score
        )

        # Severity: based on line length and contrast
        longest_line = 0.0
        for x1, y1, x2, y2 in line_segments:
            length = math.sqrt((x2 - x1)**2 + (y2 - y1)**2)
            longest_line = max(longest_line, length)
        line_length_ratio = longest_line / max(h, w)
        severity_signal = 0.5 * min(line_length_ratio / 0.5, 1.0) + 0.5 * contrast_delta

        mask_valid = mask is not None and mask.sum() > 0
        features = {
            "edge_density": round(edge_density, 4),
            "linearity": round(linearity, 4),
            "contrast_delta": round(contrast_delta, 4),
            "line_count": line_count,
            "longest_line_ratio": round(line_length_ratio, 4),
            "location_score": round(location_score, 4),
            "bbox_cx": round(cx, 4),
        }

        reason = (
            f"edges={edge_density:.3f} lines={line_count} "
            f"contrast={contrast_delta:.3f} location={location_score:.2f}(cx={cx:.2f})"
        )
        return self._apply_decision(
            class_match_score, severity_signal, features, reason, self.name, mask_valid,
        )


# ---------------------------------------------------------------------------
# Spine Stress analyzer
# ---------------------------------------------------------------------------

class SpineStressAnalyzer(BaseAnalyzer):
    """
    Spine stress shows as vertical parallel lines along spine edge.

    Key features:
    - vertical_edge_energy: Strong vertical Sobel response
    - thin_line_score: Multiple parallel thin structures
    - spine_zone_confidence: Located near spine edge
    """

    name = "spine_stress"

    def analyze(
        self,
        crop: Image.Image,
        mask: Optional[np.ndarray],
        yolo_confidence: float,
        bbox_normalized_xyxy: Optional[List[float]] = None,
    ) -> HeuristicResult:
        if not CV2_AVAILABLE:
            return self._apply_decision(0.5, 0.5, {}, "cv2 unavailable", self.name, mask is not None)

        gray = _pil_to_gray(crop)
        h, w = gray.shape

        # Vertical edge energy (Sobel-X is stronger for vertical lines)
        sobel_x = cv2.Sobel(gray, cv2.CV_64F, 1, 0, ksize=3)
        sobel_y = cv2.Sobel(gray, cv2.CV_64F, 0, 1, ksize=3)

        if mask is not None and mask.shape == gray.shape:
            vx = np.abs(sobel_x)[mask > 0]
            vy = np.abs(sobel_y)[mask > 0]
        else:
            vx = np.abs(sobel_x).ravel()
            vy = np.abs(sobel_y).ravel()

        v_energy = float(np.mean(vx)) if len(vx) > 0 else 0.0
        h_energy = float(np.mean(vy)) if len(vy) > 0 else 0.0
        total_energy = v_energy + h_energy + 1e-8
        vertical_dominance = v_energy / total_energy

        # Thin line detection via morphological operations
        edges = cv2.Canny(gray, 30, 100)
        if mask is not None and mask.shape == gray.shape:
            edges = edges * mask

        # Vertical line kernel
        v_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(h // 8, 5)))
        v_lines = cv2.morphologyEx(edges, cv2.MORPH_OPEN, v_kernel)
        thin_line_score = float(v_lines.sum()) / (255.0 * max(edges.sum() / 255.0, 1.0))

        # Spatial prior: spine stress lives in left 15% of image (spine zone).
        # cx > 0.15 gradually reduces score; cx > 0.40 is very unlikely.
        cx, _ = _bbox_cx_cy(bbox_normalized_xyxy)
        if bbox_normalized_xyxy is None:
            spine_zone_score = 0.5  # unknown — neutral
        elif cx <= 0.15:
            spine_zone_score = 1.0
        elif cx <= 0.35:
            spine_zone_score = max(0.0, 1.0 - (cx - 0.15) / 0.20)
        else:
            spine_zone_score = 0.0  # not on spine

        # Spine stress has many fine parallel vertical lines
        class_match_score = (
            0.40 * min(vertical_dominance / 0.7, 1.0)  # vertical > horizontal
            + 0.25 * min(thin_line_score / 0.3, 1.0)   # thin vertical structures
            + 0.15 * min(v_energy / 30.0, 1.0)         # absolute edge strength
            + 0.20 * spine_zone_score                   # must be near spine
        )

        # Severity: more lines + higher energy = more severe
        severity_signal = min(v_energy / 50.0, 1.0)

        mask_valid = mask is not None and mask.sum() > 0
        features = {
            "vertical_dominance": round(vertical_dominance, 4),
            "v_energy": round(v_energy, 2),
            "h_energy": round(h_energy, 2),
            "thin_line_score": round(thin_line_score, 4),
            "spine_zone_score": round(spine_zone_score, 4),
            "bbox_cx": round(cx, 4),
        }

        reason = (
            f"v_dom={vertical_dominance:.3f} thin={thin_line_score:.3f} "
            f"v_energy={v_energy:.1f} spine_zone={spine_zone_score:.2f}(cx={cx:.2f})"
        )
        return self._apply_decision(
            class_match_score, severity_signal, features, reason, self.name, mask_valid,
        )


# ---------------------------------------------------------------------------
# Tear / Chip analyzer
# ---------------------------------------------------------------------------

class TearChipAnalyzer(BaseAnalyzer):
    """
    Tears and chips have jagged contours and high perimeter-to-area ratio.

    Key features:
    - contour_jaggedness: Standard deviation of curvature along contour
    - perimeter_area_ratio: P / sqrt(A) — tears are elongated/irregular
    - edge_sharpness: High gradient at boundary
    """

    name = "tear_chip"

    def analyze(
        self,
        crop: Image.Image,
        mask: Optional[np.ndarray],
        yolo_confidence: float,
        bbox_normalized_xyxy: Optional[List[float]] = None,
    ) -> HeuristicResult:
        if not CV2_AVAILABLE:
            return self._apply_decision(0.5, 0.5, {}, "cv2 unavailable", self.name, mask is not None)

        gray = _pil_to_gray(crop)
        h, w = gray.shape

        # If we have a mask, use its contour; otherwise use edge contours
        if mask is not None and mask.shape == gray.shape and mask.sum() > 0:
            contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        else:
            edges = cv2.Canny(gray, 50, 150)
            contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)

        if not contours:
            return self._apply_decision(0.1, 0.0, {}, "no contours found", self.name, False)

        # Use largest contour
        largest = max(contours, key=cv2.contourArea)
        area = cv2.contourArea(largest)
        perimeter = cv2.arcLength(largest, True)

        if area < 10:
            return self._apply_decision(0.1, 0.0, {"area": area}, "contour too small", self.name, False)

        # Perimeter-to-area ratio (normalized)
        pa_ratio = perimeter / math.sqrt(area + 1e-8)
        # Circle has PA ≈ 3.54, tears have PA > 6
        pa_score = min((pa_ratio - 3.5) / 6.0, 1.0) if pa_ratio > 3.5 else 0.0

        # Contour jaggedness: deviation from convex hull
        hull = cv2.convexHull(largest)
        hull_area = cv2.contourArea(hull)
        solidity = area / max(hull_area, 1.0)
        jaggedness = 1.0 - solidity  # Lower solidity = more jagged

        # Edge sharpness: gradient magnitude along contour
        grad = cv2.Canny(gray, 50, 150)
        mask_dilated = np.zeros_like(gray)
        cv2.drawContours(mask_dilated, [largest], -1, 255, 3)
        edge_pixels = grad[mask_dilated > 0]
        edge_sharpness = float(np.mean(edge_pixels)) / 255.0 if len(edge_pixels) > 0 else 0.0

        class_match_score = (
            0.35 * pa_score
            + 0.35 * min(jaggedness / 0.3, 1.0)  # tears are non-convex
            + 0.30 * edge_sharpness
        )

        # Severity: larger tears with more jaggedness are worse
        area_ratio = area / (h * w)
        severity_signal = 0.6 * min(area_ratio / 0.05, 1.0) + 0.4 * jaggedness

        mask_valid = mask is not None and mask.sum() > 0
        features = {
            "pa_ratio": round(pa_ratio, 4),
            "solidity": round(solidity, 4),
            "jaggedness": round(jaggedness, 4),
            "edge_sharpness": round(edge_sharpness, 4),
            "contour_area_ratio": round(area_ratio, 6),
        }

        reason = f"PA={pa_ratio:.2f} jagged={jaggedness:.3f} edge={edge_sharpness:.3f}"
        return self._apply_decision(
            class_match_score, severity_signal, features, reason, self.name, mask_valid,
        )


# ---------------------------------------------------------------------------
# Stain analyzer
# ---------------------------------------------------------------------------

class StainAnalyzer(BaseAnalyzer):
    """
    Stains show as color anomalies — localized color shift vs surrounding.

    Key features:
    - color_deviation: Delta-E between ROI and surrounding region
    - saturation_anomaly: Unusual saturation relative to local context
    - blob_compactness: Stains tend to be compact, blob-like shapes
    """

    name = "stain"

    def analyze(
        self,
        crop: Image.Image,
        mask: Optional[np.ndarray],
        yolo_confidence: float,
        bbox_normalized_xyxy: Optional[List[float]] = None,
    ) -> HeuristicResult:
        if not CV2_AVAILABLE:
            return self._apply_decision(0.5, 0.5, {}, "cv2 unavailable", self.name, mask is not None)

        bgr = _pil_to_bgr(crop)
        lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        h, w = bgr.shape[:2]

        if mask is not None and mask.shape[:2] == bgr.shape[:2] and mask.sum() > 0:
            roi_mask = mask > 0
            surround_mask = ~roi_mask
        else:
            # Use center region as ROI, edges as surround
            cy, cx = h // 2, w // 2
            rh, rw = max(h // 4, 5), max(w // 4, 5)
            roi_mask = np.zeros((h, w), dtype=bool)
            roi_mask[cy - rh:cy + rh, cx - rw:cx + rw] = True
            surround_mask = ~roi_mask

        if surround_mask.sum() < 10:
            surround_mask = np.ones((h, w), dtype=bool)

        # Color deviation in LAB space
        roi_lab = lab[roi_mask]
        surr_lab = lab[surround_mask]
        roi_mean = roi_lab.mean(axis=0)
        surr_mean = surr_lab.mean(axis=0)
        delta_e = float(np.sqrt(np.sum((roi_mean - surr_mean) ** 2)))
        color_deviation = min(delta_e / 30.0, 1.0)  # Delta-E ~10-30 for visible stains

        # Saturation anomaly
        roi_sat = hsv[roi_mask, 1].astype(float)
        surr_sat = hsv[surround_mask, 1].astype(float)
        sat_diff = abs(float(np.mean(roi_sat)) - float(np.mean(surr_sat)))
        saturation_anomaly = min(sat_diff / 40.0, 1.0)

        # Blob compactness: stains are compact (high solidity)
        blob_compactness = 0.5  # default
        if mask is not None and mask.sum() > 0:
            contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            if contours:
                largest = max(contours, key=cv2.contourArea)
                area = cv2.contourArea(largest)
                hull = cv2.convexHull(largest)
                hull_area = cv2.contourArea(hull)
                blob_compactness = area / max(hull_area, 1.0)

        class_match_score = (
            0.45 * color_deviation
            + 0.30 * saturation_anomaly
            + 0.25 * blob_compactness
        )

        # Severity: larger delta-E and larger area
        roi_area_pct = roi_mask.sum() / (h * w)
        severity_signal = 0.6 * color_deviation + 0.4 * min(roi_area_pct / 0.10, 1.0)

        mask_valid = mask is not None and mask.sum() > 0
        features = {
            "delta_e": round(delta_e, 2),
            "color_deviation": round(color_deviation, 4),
            "saturation_anomaly": round(saturation_anomaly, 4),
            "blob_compactness": round(blob_compactness, 4),
            "roi_area_pct": round(roi_area_pct, 6),
        }

        reason = f"dE={delta_e:.1f} sat={sat_diff:.1f} compact={blob_compactness:.3f}"
        return self._apply_decision(
            class_match_score, severity_signal, features, reason, self.name, mask_valid,
        )


# ---------------------------------------------------------------------------
# Foxing analyzer
# ---------------------------------------------------------------------------

class FoxingAnalyzer(BaseAnalyzer):
    """
    Foxing is small brown speckle clusters — distinctive color + spatial pattern.

    Key features:
    - brown_ratio: Proportion of pixels in brown hue range
    - speckle_count: Number of small blobs (foxing = many small spots)
    - size_uniformity: Foxing spots are roughly similar size
    """

    name = "foxing"

    def analyze(
        self,
        crop: Image.Image,
        mask: Optional[np.ndarray],
        yolo_confidence: float,
        bbox_normalized_xyxy: Optional[List[float]] = None,
    ) -> HeuristicResult:
        if not CV2_AVAILABLE:
            return self._apply_decision(0.5, 0.5, {}, "cv2 unavailable", self.name, mask is not None)

        bgr = _pil_to_bgr(crop)
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        h, w = bgr.shape[:2]

        # Brown color detection in HSV
        # Brown: H=10-25, S=50-200, V=50-200
        lower_brown = np.array([10, 50, 50])
        upper_brown = np.array([25, 200, 200])
        brown_mask = cv2.inRange(hsv, lower_brown, upper_brown)

        if mask is not None and mask.shape[:2] == bgr.shape[:2]:
            brown_mask = brown_mask & (mask * 255).astype(np.uint8)

        total_roi = mask.sum() if mask is not None and mask.sum() > 0 else h * w
        brown_ratio = float(brown_mask.sum() / 255.0) / max(total_roi, 1)

        # Speckle detection: find small connected components
        n_labels, labels, stats, _ = cv2.connectedComponentsWithStats(brown_mask)
        speckle_areas = []
        for i in range(1, n_labels):  # skip background
            area = stats[i, cv2.CC_STAT_AREA]
            if 5 < area < (h * w * 0.02):  # small but not noise
                speckle_areas.append(area)

        speckle_count = len(speckle_areas)
        # Foxing: 3+ speckles expected
        speckle_score = min(speckle_count / 5.0, 1.0) if speckle_count > 0 else 0.0

        # Size uniformity: low coefficient of variation
        size_uniformity = 0.0
        if len(speckle_areas) >= 2:
            arr = np.array(speckle_areas, dtype=float)
            cv_val = float(np.std(arr) / (np.mean(arr) + 1e-8))
            size_uniformity = max(1.0 - cv_val, 0.0)  # Low CV = high uniformity

        class_match_score = (
            0.40 * min(brown_ratio / 0.05, 1.0)  # expect ~5% brown pixels
            + 0.35 * speckle_score
            + 0.25 * size_uniformity
        )

        # Severity: more speckles covering more area = worse
        severity_signal = 0.5 * min(brown_ratio / 0.15, 1.0) + 0.5 * speckle_score

        mask_valid = mask is not None and mask.sum() > 0
        features = {
            "brown_ratio": round(brown_ratio, 4),
            "speckle_count": speckle_count,
            "speckle_score": round(speckle_score, 4),
            "size_uniformity": round(size_uniformity, 4),
        }

        reason = f"brown={brown_ratio:.3f} speckles={speckle_count} uniform={size_uniformity:.3f}"
        return self._apply_decision(
            class_match_score, severity_signal, features, reason, self.name, mask_valid,
        )


# ---------------------------------------------------------------------------
# Writing / Marking analyzer
# ---------------------------------------------------------------------------

class WritingMarkingAnalyzer(BaseAnalyzer):
    """
    Writing/markings are high-contrast ink strokes on paper background.

    Key features:
    - contrast_ratio: High local contrast (dark ink on light paper)
    - stroke_coherence: Connected stroke-like structures
    - color_uniformity: Ink strokes have uniform color
    """

    name = "writing_marking"

    def analyze(
        self,
        crop: Image.Image,
        mask: Optional[np.ndarray],
        yolo_confidence: float,
        bbox_normalized_xyxy: Optional[List[float]] = None,
    ) -> HeuristicResult:
        if not CV2_AVAILABLE:
            return self._apply_decision(0.5, 0.5, {}, "cv2 unavailable", self.name, mask is not None)

        gray = _pil_to_gray(crop)
        bgr = _pil_to_bgr(crop)
        h, w = gray.shape

        # Contrast ratio: Otsu threshold to separate ink from background
        _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)

        if mask is not None and mask.shape == gray.shape:
            binary = binary & (mask * 255).astype(np.uint8)
            roi_pixels = mask.sum()
        else:
            roi_pixels = h * w

        ink_ratio = float(binary.sum() / 255.0) / max(roi_pixels, 1)
        # Writing typically covers 5-40% of ROI
        contrast_score = 1.0 if 0.05 <= ink_ratio <= 0.40 else max(0, 1.0 - abs(ink_ratio - 0.2) / 0.3)

        # Stroke coherence: connected components should be few but significant
        n_labels, labels, stats, _ = cv2.connectedComponentsWithStats(binary)
        stroke_areas = [stats[i, cv2.CC_STAT_AREA] for i in range(1, n_labels) if stats[i, cv2.CC_STAT_AREA] > 20]
        # Writing: a few coherent strokes (2-20 components)
        stroke_coherence = 1.0 if 2 <= len(stroke_areas) <= 20 else max(0, 1.0 - abs(len(stroke_areas) - 10) / 30)

        # Color uniformity of ink pixels
        if binary.sum() > 0:
            ink_colors = bgr[binary > 0]
            color_std = float(np.mean(np.std(ink_colors, axis=0)))
            color_uniformity = max(1.0 - color_std / 50.0, 0.0)
        else:
            color_uniformity = 0.0

        class_match_score = (
            0.40 * contrast_score
            + 0.35 * stroke_coherence
            + 0.25 * color_uniformity
        )

        # Severity: larger coverage with high contrast = more visible
        severity_signal = 0.6 * min(ink_ratio / 0.20, 1.0) + 0.4 * contrast_score

        mask_valid = mask is not None and mask.sum() > 0
        features = {
            "ink_ratio": round(ink_ratio, 4),
            "contrast_score": round(contrast_score, 4),
            "stroke_count": len(stroke_areas),
            "stroke_coherence": round(stroke_coherence, 4),
            "color_uniformity": round(color_uniformity, 4),
        }

        reason = f"ink={ink_ratio:.3f} strokes={len(stroke_areas)} uniform={color_uniformity:.3f}"
        return self._apply_decision(
            class_match_score, severity_signal, features, reason, self.name, mask_valid,
        )


# ---------------------------------------------------------------------------
# Surface Wear analyzer
# ---------------------------------------------------------------------------

class SurfaceWearAnalyzer(BaseAnalyzer):
    """
    Surface wear: diffuse texture degradation without sharp boundaries.

    Key features:
    - texture_roughness: High-frequency texture energy (worn surfaces are rough)
    - low_contrast_ratio: Surface wear reduces local contrast
    - diffuse_edges: Edges are soft, not sharp (unlike tears/creases)
    """

    name = "surface_wear"

    def analyze(
        self,
        crop: Image.Image,
        mask: Optional[np.ndarray],
        yolo_confidence: float,
        bbox_normalized_xyxy: Optional[List[float]] = None,
    ) -> HeuristicResult:
        if not CV2_AVAILABLE:
            return self._apply_decision(0.5, 0.5, {}, "cv2 unavailable", self.name, mask is not None)

        gray = _pil_to_gray(crop)
        h, w = gray.shape

        # Texture roughness via Laplacian variance
        laplacian = cv2.Laplacian(gray, cv2.CV_64F)
        if mask is not None and mask.shape == gray.shape and mask.sum() > 0:
            lap_vals = laplacian[mask > 0]
        else:
            lap_vals = laplacian.ravel()

        texture_roughness = float(np.var(lap_vals)) if len(lap_vals) > 0 else 0.0
        roughness_score = min(texture_roughness / 500.0, 1.0)

        # Low contrast: surface wear reduces dynamic range
        if mask is not None and mask.shape == gray.shape and mask.sum() > 0:
            roi_vals = gray[mask > 0]
        else:
            roi_vals = gray.ravel()

        local_range = float(np.percentile(roi_vals, 95) - np.percentile(roi_vals, 5)) if len(roi_vals) > 10 else 128
        low_contrast = 1.0 - min(local_range / 200.0, 1.0)  # Less range = more wear

        # Diffuse edges: ratio of weak edges to strong edges
        edges_strong = cv2.Canny(gray, 100, 200)
        edges_weak = cv2.Canny(gray, 30, 80)
        if mask is not None and mask.shape == gray.shape:
            edges_strong = edges_strong * mask
            edges_weak = edges_weak * mask

        strong_count = edges_strong.sum() / 255.0
        weak_count = edges_weak.sum() / 255.0
        diffuse_ratio = (weak_count - strong_count) / max(weak_count, 1.0)
        diffuse_score = max(diffuse_ratio, 0.0)

        class_match_score = (
            0.35 * roughness_score
            + 0.35 * low_contrast
            + 0.30 * diffuse_score
        )

        # Severity: rougher texture + lower contrast = more worn
        severity_signal = 0.5 * roughness_score + 0.5 * low_contrast

        mask_valid = mask is not None and mask.sum() > 0
        features = {
            "texture_roughness": round(texture_roughness, 2),
            "roughness_score": round(roughness_score, 4),
            "local_range": round(local_range, 2),
            "low_contrast": round(low_contrast, 4),
            "diffuse_score": round(diffuse_score, 4),
        }

        reason = f"rough={texture_roughness:.1f} range={local_range:.0f} diffuse={diffuse_score:.3f}"
        return self._apply_decision(
            class_match_score, severity_signal, features, reason, self.name, mask_valid,
        )


# ---------------------------------------------------------------------------
# Corner Wear analyzer
# ---------------------------------------------------------------------------

class CornerWearAnalyzer(BaseAnalyzer):
    """
    Corner wear: blunting/rounding of originally sharp corners.

    Key features:
    - corner_response: Harris corner detector response (worn = weaker corners)
    - edge_curvature: Radius of curvature at corner (sharp vs blunt)
    - location_score: Proximity to any of the 4 image corners.
        Anchors (normalized): TL=(0.13,0.12) TR=(0.87,0.12) BL=(0.13,0.88) BR=(0.87,0.88)
        dist < 0.20 → 1.0, dist > 0.40 → 0.0
    """

    # Corner anchor positions in normalized [0,1] coords (cx, cy)
    _CORNER_ANCHORS: List[Tuple[float, float]] = [
        (0.13, 0.12),  # TL
        (0.87, 0.12),  # TR
        (0.13, 0.88),  # BL
        (0.87, 0.88),  # BR
    ]

    name = "corner_wear"

    def analyze(
        self,
        crop: Image.Image,
        mask: Optional[np.ndarray],
        yolo_confidence: float,
        bbox_normalized_xyxy: Optional[List[float]] = None,
    ) -> HeuristicResult:
        if not CV2_AVAILABLE:
            return self._apply_decision(0.5, 0.5, {}, "cv2 unavailable", self.name, mask is not None)

        gray = _pil_to_gray(crop)
        h, w = gray.shape

        # Harris corner response
        gray_f = np.float32(gray)
        harris = cv2.cornerHarris(gray_f, 2, 3, 0.04)

        if mask is not None and mask.shape == gray.shape and mask.sum() > 0:
            harris_vals = harris[mask > 0]
        else:
            harris_vals = harris.ravel()

        # Worn corners have LOWER corner response (blunted)
        max_harris = float(np.max(harris_vals)) if len(harris_vals) > 0 else 0.0
        mean_harris = float(np.mean(harris_vals)) if len(harris_vals) > 0 else 0.0
        # Moderate response = worn (too low = flat, too high = sharp)
        corner_response = min(max_harris / 0.01, 1.0) if max_harris > 0 else 0.5

        # Edge presence: worn corners still have edges, just rounder
        edges = cv2.Canny(gray, 50, 150)
        if mask is not None and mask.shape == gray.shape:
            edges = edges * mask

        edge_density = float(edges.sum() / 255.0) / max(h * w * 0.25, 1)
        edge_score = min(edge_density / 0.10, 1.0)

        # Texture: worn corners often show paper fiber texture
        laplacian = cv2.Laplacian(gray, cv2.CV_64F)
        if mask is not None and mask.shape == gray.shape and mask.sum() > 0:
            tex_var = float(np.var(laplacian[mask > 0]))
        else:
            tex_var = float(np.var(laplacian))
        texture_score = min(tex_var / 300.0, 1.0)

        # Spatial prior: corner_wear must be near one of the 4 image corners.
        cx, cy = _bbox_cx_cy(bbox_normalized_xyxy)
        if bbox_normalized_xyxy is None:
            location_score = 0.5  # unknown — neutral
        else:
            min_dist = min(
                math.sqrt((cx - ax) ** 2 + (cy - ay) ** 2)
                for ax, ay in self._CORNER_ANCHORS
            )
            if min_dist < 0.20:
                location_score = 1.0
            elif min_dist < 0.40:
                location_score = max(0.0, 1.0 - (min_dist - 0.20) / 0.20)
            else:
                location_score = 0.0  # too far from any corner

        class_match_score = (
            0.28 * corner_response
            + 0.28 * edge_score
            + 0.24 * texture_score
            + 0.20 * location_score
        )

        severity_signal = 0.5 * (1.0 - corner_response) + 0.5 * texture_score

        mask_valid = mask is not None and mask.sum() > 0
        features = {
            "max_harris": round(max_harris, 6),
            "corner_response": round(corner_response, 4),
            "edge_density": round(edge_density, 4),
            "texture_variance": round(tex_var, 2),
            "location_score": round(location_score, 4),
            "bbox_cx": round(cx, 4),
            "bbox_cy": round(cy, 4),
        }

        reason = (
            f"harris={max_harris:.5f} edges={edge_density:.3f} "
            f"texture={tex_var:.1f} location={location_score:.2f}(cx={cx:.2f},cy={cy:.2f})"
        )
        return self._apply_decision(
            class_match_score, severity_signal, features, reason, self.name, mask_valid,
        )


# ---------------------------------------------------------------------------
# Fallback analyzer (for classes without specialized heuristics)
# ---------------------------------------------------------------------------

class FallbackAnalyzer(BaseAnalyzer):
    """
    Generic analyzer for classes without specialized heuristics.
    Uses basic edge density and contrast as weak signals.
    Biases toward ESCALATE to avoid false rejections.
    """

    name = "fallback"

    def analyze(
        self,
        crop: Image.Image,
        mask: Optional[np.ndarray],
        yolo_confidence: float,
        bbox_normalized_xyxy: Optional[List[float]] = None,
    ) -> HeuristicResult:
        if not CV2_AVAILABLE:
            return self._apply_decision(0.5, 0.5, {}, "cv2 unavailable", self.name, mask is not None)

        gray = _pil_to_gray(crop)

        # Basic edge density
        edges = cv2.Canny(gray, 50, 150)
        if mask is not None and mask.shape == gray.shape:
            edges = edges * mask
            roi_pixels = mask.sum()
        else:
            roi_pixels = gray.shape[0] * gray.shape[1]

        edge_density = float(edges.sum() / 255.0) / max(roi_pixels, 1)

        # Basic contrast
        if mask is not None and mask.shape == gray.shape and mask.sum() > 0:
            roi_vals = gray[mask > 0]
        else:
            roi_vals = gray.ravel()

        contrast = float(np.std(roi_vals)) / 128.0 if len(roi_vals) > 0 else 0.0

        # Conservative scoring: bias toward 0.5 (escalate)
        class_match_score = 0.3 + 0.4 * min(edge_density / 0.10, 1.0) + 0.3 * min(contrast, 1.0)
        # Clamp to escalation range for safety
        class_match_score = max(0.25, min(0.65, class_match_score))

        severity_signal = 0.5

        mask_valid = mask is not None and mask.sum() > 0
        features = {
            "edge_density": round(edge_density, 4),
            "contrast": round(contrast, 4),
        }

        reason = f"fallback: edges={edge_density:.3f} contrast={contrast:.3f}"
        return self._apply_decision(
            class_match_score, severity_signal, features, reason, self.name, mask_valid,
        )


# ---------------------------------------------------------------------------
# Analyzer registry
# ---------------------------------------------------------------------------

ANALYZERS: Dict[str, BaseAnalyzer] = {
    "crease_bend": CreaseBendAnalyzer(),
    "spine_stress": SpineStressAnalyzer(),
    "tear_chip": TearChipAnalyzer(),
    "stain": StainAnalyzer(),
    "foxing": FoxingAnalyzer(),
    "writing_marking": WritingMarkingAnalyzer(),
    "surface_wear": SurfaceWearAnalyzer(),
    "corner_wear": CornerWearAnalyzer(),
}

_FALLBACK = FallbackAnalyzer()


# ---------------------------------------------------------------------------
# Main engine class
# ---------------------------------------------------------------------------

class HeuristicsEngine:
    """
    Class-specific CV feature extraction engine for defect validation.

    Analyzes ROI crops using domain-specific heuristics per defect class,
    producing a three-way routing decision (accept/escalate/reject) with
    separate class_match_score and severity_signal.
    """

    def __init__(self):
        self._analyzers = dict(ANALYZERS)
        self._call_count = 0
        self._decision_counts = {"accept": 0, "escalate": 0, "reject": 0}

    def analyze(
        self,
        crop: Image.Image,
        defect_class: str,
        mask_rle: Optional[str] = None,
        yolo_confidence: float = 0.5,
        bbox_normalized_xyxy: Optional[List[float]] = None,
    ) -> HeuristicResult:
        """
        Run class-specific heuristic analysis on a detection crop.

        Args:
            crop: PIL image of the ROI crop
            defect_class: Claimed defect class name
            mask_rle: Optional COCO RLE mask string
            yolo_confidence: YOLO detection confidence
            bbox_normalized_xyxy: Optional [x1,y1,x2,y2] in [0,1] coords of the
                detection box within the full image. Used for spatial prior checks
                (e.g. crease right-edge bias, corner proximity, spine zone).

        Returns:
            HeuristicResult with decision, scores, and features
        """
        self._call_count += 1
        crop_w, crop_h = crop.size

        # Decode mask
        mask = _decode_mask_rle(mask_rle, crop_h, crop_w)

        # Select analyzer
        analyzer = self._analyzers.get(defect_class, _FALLBACK)

        try:
            result = analyzer.analyze(crop, mask, yolo_confidence, bbox_normalized_xyxy)
        except Exception as e:
            logger.warning(
                "Heuristic analyzer %s failed: %s — defaulting to ESCALATE",
                analyzer.name, e,
            )
            result = HeuristicResult(
                decision=HeuristicDecision.ESCALATE,
                class_match_score=0.5,
                severity_signal=0.5,
                features={"error": str(e)},
                reason=f"analyzer error: {e}",
                analyzer_name=analyzer.name,
            )

        if (
            defect_class in HEURISTIC_ACCEPT_REVIEW_ONLY_CLASSES
            and result.decision == HeuristicDecision.ACCEPT
        ):
            result = HeuristicResult(
                decision=HeuristicDecision.ESCALATE,
                class_match_score=result.class_match_score,
                severity_signal=result.severity_signal,
                features=dict(result.features or {}),
                reason=(
                    "grade-cap class requires VLM or human confirmation; "
                    f"{result.reason}"
                ),
                analyzer_name=result.analyzer_name,
            )

        self._decision_counts[result.decision.value] += 1

        logger.debug(
            "HEURISTIC %s cls=%s decision=%s match=%.3f sev=%.3f [%s]",
            "crop", defect_class, result.decision.value,
            result.class_match_score, result.severity_signal, result.reason,
        )

        return result

    @property
    def stats(self) -> Dict[str, int]:
        """Return running decision counts for telemetry."""
        return {
            "total": self._call_count,
            **self._decision_counts,
        }

    def reset_stats(self):
        """Reset running counters."""
        self._call_count = 0
        self._decision_counts = {"accept": 0, "escalate": 0, "reject": 0}


# Module-level singleton
heuristics_engine = HeuristicsEngine()
