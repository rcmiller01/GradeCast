from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Optional, Sequence, Tuple

from app.core.bbox import BBox, bbox_from_normalized, bbox_to_normalized

PRICE_TABLE_PATH = Path(__file__).parent / "data" / "grade_prices.json"


class RoiRegion(str, Enum):
    FULL = "full"
    TL = "tl"
    TR = "tr"
    BL = "bl"
    BR = "br"


def get_roi_slice(region: RoiRegion, overlap: float = 0.0) -> BBox:
    """
    Get the normalized coordinates (0-1) for a specific ROI region.

    Args:
        region: The ROI region to get coordinates for.
        overlap: Amount of overlap between quadrants (0.0 to 0.5).
                 Useful to ensure defects on the boundary aren't missed.

    Returns:
        BBox as (x1, y1, x2, y2) in normalized coordinates.
    """
    # Base half-size is 0.5. With overlap, we extend slightly.
    # Center point is 0.5.
    # TL: 0,0 to 0.5+ov, 0.5+ov
    # TR: 0.5-ov, 0 to 1, 0.5+ov

    if region == RoiRegion.FULL:
        return (0.0, 0.0, 1.0, 1.0)

    mid = 0.5

    if region == RoiRegion.TL:
        return (0.0, 0.0, mid + overlap, mid + overlap)

    if region == RoiRegion.TR:
        return (mid - overlap, 0.0, 1.0, mid + overlap)

    if region == RoiRegion.BL:
        return (0.0, mid - overlap, mid + overlap, 1.0)

    if region == RoiRegion.BR:
        return (mid - overlap, mid - overlap, 1.0, 1.0)

    # Default fallback (should not reach here with valid Enum)
    return (0.0, 0.0, 1.0, 1.0)


def translate_roi_bbox_to_canvas(
    roi_bbox: Sequence[float],
    region: RoiRegion,
    roi_slice: BBox | None = None,
    overlap: float = 0.0,
) -> BBox:
    """
    Translates a bbox found INSIDE an ROI crop back to the full canvas normalized coordinates.

    Args:
        roi_bbox: The bbox (x1,y1,x2,y2) normalized within the ROI crop (0-1).
        region: The region that was cropped.
        roi_slice: Optional optimization if you already computed get_roi_slice.
        overlap: Used if roi_slice is not provided.

    Returns:
        BBox in full canvas normalized coordinates (0-1).
    """
    if region == RoiRegion.FULL:
        return (roi_bbox[0], roi_bbox[1], roi_bbox[2], roi_bbox[3])

    if roi_slice is None:
        roi_slice = get_roi_slice(region, overlap)

    rx1, ry1, rx2, ry2 = roi_slice
    roi_w = rx2 - rx1
    roi_h = ry2 - ry1

    # Map: canvas_x = roi_x1 + (bbox_x * roi_w)
    x1 = rx1 + (roi_bbox[0] * roi_w)
    y1 = ry1 + (roi_bbox[1] * roi_h)
    x2 = rx1 + (roi_bbox[2] * roi_w)
    y2 = ry1 + (roi_bbox[3] * roi_h)

    return (x1, y1, x2, y2)


@dataclass
class RoiRecommendation:
    """ROI (Return on Investment) calculation for pressing/grading comics."""

    current_value: float
    potential_value: float
    press_cost: float
    grading_fee: float
    total_cost: float
    net_profit: float
    roi_percentage: float
    recommended: bool
    reasoning: str


def compute_roi_and_recommendation(
    current_grade: str,
    potential_grade: str,
    press_cost: float,
    grading_fee: float,
    min_roi_threshold: float,
    current_value_override: Optional[float] = None,
    potential_value_override: Optional[float] = None,
) -> RoiRecommendation:
    """
    Compute ROI and recommendation for pressing/grading a comic.

    Args:
        current_grade: Current CGC grade (e.g., "9.4")
        potential_grade: Potential grade after pressing (e.g., "9.6")
        press_cost: Cost of pressing service
        grading_fee: Cost of CGC grading
        min_roi_threshold: Minimum ROI percentage to recommend pressing
        current_value_override: Live FMV at current grade (bypasses lookup)
        potential_value_override: Live FMV at potential grade (bypasses lookup)

    Returns:
        RoiRecommendation with calculated values and recommendation
    """
    # Use live overrides when available; no fake static curves in production
    if current_value_override is not None and current_value_override > 0:
        current_value = current_value_override
    else:
        current_value = 0.0  # Unknown — frontend shows "Unknown"

    if potential_value_override is not None and potential_value_override > 0:
        potential_value = potential_value_override
    else:
        potential_value = 0.0  # Unknown — frontend shows "Unknown"

    total_cost = press_cost + grading_fee
    net_profit = potential_value - current_value - total_cost

    # Avoid division by zero
    if total_cost > 0:
        roi_percentage = (net_profit / total_cost) * 100
    else:
        roi_percentage = 0.0

    recommended = roi_percentage >= min_roi_threshold

    if recommended:
        reasoning = f"ROI of {roi_percentage:.1f}% exceeds minimum threshold of {min_roi_threshold:.1f}%"
    else:
        reasoning = f"ROI of {roi_percentage:.1f}% below minimum threshold of {min_roi_threshold:.1f}%"

    return RoiRecommendation(
        current_value=current_value,
        potential_value=potential_value,
        press_cost=press_cost,
        grading_fee=grading_fee,
        total_cost=total_cost,
        net_profit=net_profit,
        roi_percentage=roi_percentage,
        recommended=recommended,
        reasoning=reasoning,
    )
