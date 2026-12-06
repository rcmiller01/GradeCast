"""Tests for quick-grade detection merge helpers."""

from app.models.analysis import Defect
from app.services.detection_merger import deduplicate_spatial_defects


def _defect(defect_type: str, bbox: list[float], confidence: float = 0.9) -> Defect:
    return Defect(
        id=f"{defect_type}_{bbox[0]}_{bbox[1]}",
        type=defect_type,
        bbox=bbox,
        confidence=confidence,
    )


def test_adjacent_small_spine_ticks_are_not_collapsed():
    defects = [
        _defect("spine_stress", [0, 0, 30, 30], 0.9),
        _defect("spine_stress", [26, 0, 56, 30], 0.8),
    ]

    merged, stats = deduplicate_spatial_defects(defects)

    assert len(merged) == 2
    assert stats["duplicates_removed"] == 0


def test_overlapping_small_spine_ticks_still_merge():
    defects = [
        _defect("spine_stress", [0, 0, 30, 30], 0.9),
        _defect("spine_stress", [10, 0, 40, 30], 0.8),
    ]

    merged, stats = deduplicate_spatial_defects(defects)

    assert len(merged) == 1
    assert stats["duplicates_removed"] == 1
