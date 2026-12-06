"""
Mask quality scoring for the bouncer gate.

Computes a composite quality score [0.0, 1.0] for an instance mask
produced by Mask2Former on an ROI crop. Used to filter low-quality
detections before sending to the VLM.

Metrics:
  - area_pct:     Mask area as fraction of crop area (too small = noise)
  - contiguity:   Inverse of connected component count (fragmented = bad)
  - fill_ratio:   Mask area / mask bounding box area (low = mask is sparse)
  - edge_quality: Penalty if mask touches crop boundary (truncated defect)
"""

import json
import logging
from dataclasses import dataclass
from typing import Optional

import numpy as np

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Weights (sum to 1.0)
# ---------------------------------------------------------------------------
W_AREA_PCT = 0.20
W_CONTIGUITY = 0.30
W_FILL_RATIO = 0.30
W_EDGE_QUALITY = 0.20

# Thresholds
MIN_AREA_PCT = 0.005        # Mask must cover at least 0.5% of crop
MAX_COMPONENTS = 5          # More than 5 connected components = bad
EDGE_TOUCH_PENALTY = 0.3    # Penalty per edge the mask touches
MIN_QUALITY_THRESHOLD = 0.35  # Default bouncer rejection threshold


@dataclass
class MaskQualityResult:
    """Detailed mask quality breakdown."""
    composite_score: float     # 0.0-1.0, the final bouncer decision score
    area_pct: float            # Mask area as % of crop
    area_score: float          # 0.0-1.0 normalized
    contiguity_score: float    # 0.0-1.0 (1.0 = single component)
    num_components: int        # Connected component count
    fill_ratio: float          # mask_area / bbox_area
    fill_score: float          # 0.0-1.0 normalized
    edge_touch_count: int      # Number of crop edges the mask touches
    edge_score: float          # 0.0-1.0 (1.0 = no edges touched)
    passes_threshold: bool     # composite_score >= threshold


def decode_rle_to_mask(
    mask_rle: str, expected_h: int, expected_w: int,
) -> Optional[np.ndarray]:
    """Decode COCO uncompressed RLE to binary mask array.

    Args:
        mask_rle: JSON string of {"size": [H, W], "counts": [...]}
        expected_h: Expected height (for validation)
        expected_w: Expected width (for validation)

    Returns:
        (H, W) uint8 array or None on failure
    """
    try:
        rle = json.loads(mask_rle) if isinstance(mask_rle, str) else mask_rle
        h, w = rle["size"]
        counts = rle["counts"]

        # Build flat mask from RLE
        flat = np.zeros(h * w, dtype=np.uint8)
        pos = 0
        val = 0  # RLE starts with background count
        for c in counts:
            flat[pos:pos + c] = val
            pos += c
            val = 1 - val

        return flat.reshape((h, w), order="F")  # Column-major for COCO
    except Exception as e:
        logger.debug("Failed to decode RLE: %s", e)
        return None


def _count_connected_components(mask: np.ndarray) -> int:
    """Count connected components in a binary mask."""
    try:
        from scipy.ndimage import label
        _, num = label(mask)
        return num
    except ImportError:
        # Fallback: rough estimate using row transitions
        transitions = 0
        for row in mask:
            diff = np.diff(row.astype(np.int8))
            transitions += np.sum(diff == 1)
        return max(1, transitions)


def compute_mask_quality(
    mask_rle: Optional[str],
    crop_h: int,
    crop_w: int,
    threshold: float = MIN_QUALITY_THRESHOLD,
) -> MaskQualityResult:
    """Compute composite mask quality score.

    Args:
        mask_rle: COCO RLE string (JSON). If None, returns zero-score result.
        crop_h: Height of the ROI crop
        crop_w: Width of the ROI crop
        threshold: Minimum composite score to pass bouncer

    Returns:
        MaskQualityResult with detailed breakdown
    """
    _zero = MaskQualityResult(
        composite_score=0.0,
        area_pct=0.0, area_score=0.0,
        contiguity_score=0.0, num_components=0,
        fill_ratio=0.0, fill_score=0.0,
        edge_touch_count=0, edge_score=0.0,
        passes_threshold=False,
    )

    if mask_rle is None:
        return _zero

    mask = decode_rle_to_mask(mask_rle, crop_h, crop_w)
    if mask is None or mask.sum() == 0:
        return _zero

    crop_area = crop_h * crop_w
    mask_area = float(mask.sum())

    # -- Metric 1: Area percentage --
    area_pct = mask_area / crop_area
    if area_pct < MIN_AREA_PCT:
        area_score = 0.0
    elif area_pct > 0.50:
        # Too large = likely background, penalize
        area_score = max(0.3, 1.0 - (area_pct - 0.50))
    else:
        area_score = min(1.0, (area_pct - MIN_AREA_PCT) / (0.05 - MIN_AREA_PCT))

    # -- Metric 2: Contiguity --
    num_components = _count_connected_components(mask)
    if num_components <= 1:
        contiguity_score = 1.0
    elif num_components <= MAX_COMPONENTS:
        contiguity_score = 1.0 - (num_components - 1) / MAX_COMPONENTS
    else:
        contiguity_score = 0.0

    # -- Metric 3: Fill ratio (mask area / bbox area) --
    ys, xs = np.where(mask)
    if len(ys) > 0:
        bbox_area = float((xs.max() - xs.min() + 1) * (ys.max() - ys.min() + 1))
        fill_ratio = mask_area / max(bbox_area, 1.0)
    else:
        fill_ratio = 0.0
    # Defects are not perfectly rectangular, 0.3-0.8 is normal
    fill_score = min(1.0, fill_ratio / 0.5)

    # -- Metric 4: Edge quality --
    edge_touch = 0
    if mask[0, :].any():
        edge_touch += 1   # top
    if mask[-1, :].any():
        edge_touch += 1   # bottom
    if mask[:, 0].any():
        edge_touch += 1   # left
    if mask[:, -1].any():
        edge_touch += 1   # right
    edge_score = max(0.0, 1.0 - edge_touch * EDGE_TOUCH_PENALTY)

    # -- Composite --
    composite = (
        W_AREA_PCT * area_score
        + W_CONTIGUITY * contiguity_score
        + W_FILL_RATIO * fill_score
        + W_EDGE_QUALITY * edge_score
    )

    return MaskQualityResult(
        composite_score=round(composite, 4),
        area_pct=round(area_pct * 100, 4),
        area_score=round(area_score, 4),
        contiguity_score=round(contiguity_score, 4),
        num_components=num_components,
        fill_ratio=round(fill_ratio, 4),
        fill_score=round(fill_score, 4),
        edge_touch_count=edge_touch,
        edge_score=round(edge_score, 4),
        passes_threshold=composite >= threshold,
    )
