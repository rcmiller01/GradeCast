"""
Unit tests for mask quality scoring (bouncer decision logic).

Run: pytest tests/test_mask_quality.py -v
"""

import json
import sys
from pathlib import Path

import numpy as np
import pytest

# Add project root to path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from app.services.mask_quality import (
    MaskQualityResult,
    compute_mask_quality,
    decode_rle_to_mask,
)


def _make_rle(mask: np.ndarray) -> str:
    """Encode binary mask to COCO uncompressed RLE JSON string.

    Proper COCO RLE: counts alternate bg, fg, bg, fg, ... starting with bg.
    """
    h, w = mask.shape
    flat = mask.astype(np.uint8).flatten(order="F")  # Column-major
    diff = np.diff(flat, prepend=0, append=0)
    starts = np.where(diff != 0)[0]
    # Include boundaries [0, ...starts..., len(flat)] to get ALL runs
    starts_with_bounds = np.concatenate([[0], starts, [len(flat)]])
    counts = np.diff(starts_with_bounds).tolist()
    return json.dumps({"size": [h, w], "counts": counts})


class TestRLEDecode:
    """Tests for RLE encoding/decoding roundtrip."""

    def test_roundtrip_simple(self):
        mask = np.zeros((50, 50), dtype=np.uint8)
        mask[10:30, 10:30] = 1
        rle = _make_rle(mask)
        decoded = decode_rle_to_mask(rle, 50, 50)
        assert decoded is not None
        np.testing.assert_array_equal(mask, decoded)

    def test_roundtrip_scattered(self):
        mask = np.zeros((40, 40), dtype=np.uint8)
        mask[5:10, 5:10] = 1
        mask[25:35, 20:30] = 1
        rle = _make_rle(mask)
        decoded = decode_rle_to_mask(rle, 40, 40)
        assert decoded is not None
        np.testing.assert_array_equal(mask, decoded)

    def test_invalid_rle_returns_none(self):
        result = decode_rle_to_mask("not json", 10, 10)
        assert result is None

    def test_empty_json_returns_none(self):
        result = decode_rle_to_mask("{}", 10, 10)
        assert result is None


class TestMaskQuality:
    """Tests for compute_mask_quality()."""

    def test_none_mask_fails(self):
        result = compute_mask_quality(None, 100, 100)
        assert result.composite_score == 0.0
        assert not result.passes_threshold

    def test_empty_mask_fails(self):
        mask = np.zeros((100, 100), dtype=np.uint8)
        rle = _make_rle(mask)
        result = compute_mask_quality(rle, 100, 100)
        assert result.composite_score == 0.0
        assert not result.passes_threshold

    def test_good_centered_mask_passes(self):
        """A solid centered blob should score well."""
        mask = np.zeros((100, 100), dtype=np.uint8)
        mask[30:70, 30:70] = 1  # 40x40 centered block = 16% area
        rle = _make_rle(mask)
        result = compute_mask_quality(rle, 100, 100)
        assert result.composite_score > 0.5
        assert result.passes_threshold
        assert result.num_components == 1
        assert result.edge_touch_count == 0
        assert result.fill_ratio == 1.0  # Perfect rectangle

    def test_fragmented_mask_scores_low_contiguity(self):
        """Multiple disconnected regions should lower contiguity."""
        mask = np.zeros((100, 100), dtype=np.uint8)
        mask[10:20, 10:20] = 1
        mask[50:60, 50:60] = 1
        mask[80:90, 80:90] = 1
        rle = _make_rle(mask)
        result = compute_mask_quality(rle, 100, 100)
        assert result.num_components >= 3
        assert result.contiguity_score < 0.7

    def test_edge_touching_mask_penalized(self):
        """Mask touching crop border should get edge penalty."""
        mask = np.zeros((100, 100), dtype=np.uint8)
        mask[0:30, 30:70] = 1  # Touches top edge
        rle = _make_rle(mask)
        result = compute_mask_quality(rle, 100, 100)
        assert result.edge_touch_count >= 1
        assert result.edge_score < 1.0

    def test_all_edges_touched(self):
        """Mask touching all 4 edges gets max penalty."""
        mask = np.zeros((100, 100), dtype=np.uint8)
        mask[0, 50] = 1    # top
        mask[99, 50] = 1   # bottom
        mask[50, 0] = 1    # left
        mask[50, 99] = 1   # right
        mask[40:60, 40:60] = 1  # center mass
        rle = _make_rle(mask)
        result = compute_mask_quality(rle, 100, 100)
        assert result.edge_touch_count == 4
        assert result.edge_score == 0.0  # Max penalty

    def test_tiny_mask_fails(self):
        """Very small mask should fail area check."""
        mask = np.zeros((200, 200), dtype=np.uint8)
        mask[99:101, 99:101] = 1  # 2x2 pixels = 0.01% of 200x200
        rle = _make_rle(mask)
        result = compute_mask_quality(rle, 200, 200)
        assert result.area_score == 0.0

    def test_huge_mask_penalized(self):
        """Mask covering >50% of crop should be slightly penalized."""
        mask = np.zeros((100, 100), dtype=np.uint8)
        mask[:] = 1  # 100% coverage
        rle = _make_rle(mask)
        result = compute_mask_quality(rle, 100, 100)
        assert result.area_pct == 100.0
        assert result.area_score < 1.0  # Penalized for being too large

    def test_custom_threshold(self):
        """Custom threshold should be respected."""
        # Use an imperfect mask (touches one edge) so score < 1.0
        mask = np.zeros((100, 100), dtype=np.uint8)
        mask[0:40, 30:70] = 1  # Touches top edge
        rle = _make_rle(mask)

        # Default threshold — should pass
        result_default = compute_mask_quality(rle, 100, 100)
        assert result_default.passes_threshold
        assert result_default.composite_score < 1.0  # Not perfect

        # Very high threshold — should fail
        result_strict = compute_mask_quality(rle, 100, 100, threshold=0.99)
        assert not result_strict.passes_threshold

    def test_result_fields_are_populated(self):
        """All fields in MaskQualityResult should be populated."""
        mask = np.zeros((80, 80), dtype=np.uint8)
        mask[20:60, 20:60] = 1
        rle = _make_rle(mask)
        result = compute_mask_quality(rle, 80, 80)

        assert isinstance(result.composite_score, float)
        assert isinstance(result.area_pct, float)
        assert isinstance(result.area_score, float)
        assert isinstance(result.contiguity_score, float)
        assert isinstance(result.num_components, int)
        assert isinstance(result.fill_ratio, float)
        assert isinstance(result.fill_score, float)
        assert isinstance(result.edge_touch_count, int)
        assert isinstance(result.edge_score, float)
        assert isinstance(result.passes_threshold, bool)

    def test_scores_in_valid_range(self):
        """All scores should be in [0, 1]."""
        mask = np.zeros((100, 100), dtype=np.uint8)
        mask[25:75, 10:90] = 1
        rle = _make_rle(mask)
        result = compute_mask_quality(rle, 100, 100)

        assert 0.0 <= result.composite_score <= 1.0
        assert 0.0 <= result.area_score <= 1.0
        assert 0.0 <= result.contiguity_score <= 1.0
        assert 0.0 <= result.fill_score <= 1.0
        assert 0.0 <= result.edge_score <= 1.0
