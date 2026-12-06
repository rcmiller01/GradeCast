"""Tests for app.core.taxonomy — Phase 0.5.3 canonical taxonomy module."""
from __future__ import annotations

import pytest

from app.core.taxonomy import (
    CANONICAL_CLASSES,
    LEGACY_ALIASES,
    QUICK_GRADE_SUBSET,
    Taxonomy,
    TaxonomyError,
)


# ---------------------------------------------------------------------------
# Canonical structure
# ---------------------------------------------------------------------------

def test_canonical_classes_has_14_entries():
    """The post-2026-05-08 fold yields exactly 14 trained classes."""
    assert len(CANONICAL_CLASSES) == 14


def test_canonical_classes_have_no_duplicates():
    assert len(set(CANONICAL_CLASSES)) == len(CANONICAL_CLASSES)


def test_quick_grade_subset_is_first_8_canonical():
    """vision_backends.py's 8-class YOLO emits exactly the first 8
    canonical classes. If quick-grade is ever retrained on a different
    subset, this test signals the change."""
    assert QUICK_GRADE_SUBSET == CANONICAL_CLASSES[:8]
    assert len(QUICK_GRADE_SUBSET) == 8


def test_quick_grade_subset_is_strict_subset():
    assert all(c in CANONICAL_CLASSES for c in QUICK_GRADE_SUBSET)


# ---------------------------------------------------------------------------
# id_for / name_for round-trip
# ---------------------------------------------------------------------------

def test_id_name_roundtrip_for_every_canonical():
    for i, name in enumerate(CANONICAL_CLASSES):
        assert Taxonomy.id_for(name) == i
        assert Taxonomy.name_for(i) == name


def test_id_for_known_classes():
    """Pin specific IDs as a regression guard — if anyone reorders
    CANONICAL_CLASSES, these break."""
    assert Taxonomy.id_for("spine_stress") == 0
    assert Taxonomy.id_for("corner_wear") == 1
    assert Taxonomy.id_for("crease_bend") == 2
    assert Taxonomy.id_for("tear_chip") == 3
    assert Taxonomy.id_for("writing_marking") == 7
    assert Taxonomy.id_for("tape") == 8
    assert Taxonomy.id_for("detached_cover") == 9
    assert Taxonomy.id_for("staple_issue") == 13


def test_id_for_unknown_raises():
    with pytest.raises(TaxonomyError, match="Unknown canonical class name"):
        Taxonomy.id_for("spine_split")  # legacy — must go through from_legacy

    with pytest.raises(TaxonomyError):
        Taxonomy.id_for("nonexistent_defect")


def test_name_for_out_of_range_raises():
    with pytest.raises(TaxonomyError, match="out of range"):
        Taxonomy.name_for(14)
    with pytest.raises(TaxonomyError):
        Taxonomy.name_for(-1)


def test_is_canonical():
    assert Taxonomy.is_canonical("spine_stress") is True
    assert Taxonomy.is_canonical("spine_split") is False  # legacy alias, not canonical
    assert Taxonomy.is_canonical("totally_made_up") is False


def test_in_quick_grade_subset():
    assert Taxonomy.in_quick_grade_subset("spine_stress") is True
    assert Taxonomy.in_quick_grade_subset("writing_marking") is True
    assert Taxonomy.in_quick_grade_subset("tape") is False
    assert Taxonomy.in_quick_grade_subset("detached_cover") is False


# ---------------------------------------------------------------------------
# from_legacy: documented narrow scope
# ---------------------------------------------------------------------------

def test_from_legacy_documented_aliases():
    """The two documented folds — and ONLY these two — resolve."""
    assert Taxonomy.from_legacy("spine_split") == "spine_stress"
    assert Taxonomy.from_legacy("staple_detached") == "staple_issue"


def test_from_legacy_canonical_passthrough():
    """Inputs that are already canonical pass through unchanged."""
    for name in CANONICAL_CLASSES:
        assert Taxonomy.from_legacy(name) == name


def test_from_legacy_rejects_unknown_strings():
    """from_legacy is narrow by design: unknown strings raise, not fuzzy-match.

    This is the guardrail that prevents this function from becoming a
    grab-bag synonym resolver."""
    with pytest.raises(TaxonomyError, match="Unknown class name"):
        Taxonomy.from_legacy("crushed_spine")  # subtype, not class — use defect_normalization

    with pytest.raises(TaxonomyError):
        Taxonomy.from_legacy("spinestress")  # typo, not a documented alias

    with pytest.raises(TaxonomyError):
        Taxonomy.from_legacy("Spine_Stress")  # case-sensitive

    with pytest.raises(TaxonomyError):
        Taxonomy.from_legacy("nonexistent")


def test_from_legacy_rejects_non_string_non_int():
    with pytest.raises(TaxonomyError):
        Taxonomy.from_legacy(None)  # type: ignore[arg-type]
    with pytest.raises(TaxonomyError):
        Taxonomy.from_legacy(["spine_stress"])  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Legacy 16-class ID translation
# ---------------------------------------------------------------------------

def test_from_legacy_id_canonical_ids_unchanged():
    """Legacy IDs 0-8 are the same names as canonical IDs 0-8."""
    for i in range(9):
        assert Taxonomy.from_legacy(i) == CANONICAL_CLASSES[i]


def test_from_legacy_id_fold_to_spine_stress():
    """Legacy ID 9 was spine_split → canonical spine_stress."""
    assert Taxonomy.from_legacy(9) == "spine_stress"


def test_from_legacy_id_fold_to_staple_issue():
    """Legacy ID 10 was staple_detached → canonical staple_issue."""
    assert Taxonomy.from_legacy(10) == "staple_issue"


def test_from_legacy_id_post_fold_shifts():
    """Legacy IDs 11-15 (detached_cover, missing_piece, water_damage,
    color_fading, staple_issue) shift to canonical IDs 9-13."""
    assert Taxonomy.from_legacy(11) == "detached_cover"
    assert Taxonomy.from_legacy(12) == "missing_piece"
    assert Taxonomy.from_legacy(13) == "water_damage"
    assert Taxonomy.from_legacy(14) == "color_fading"
    assert Taxonomy.from_legacy(15) == "staple_issue"


def test_legacy_id_to_canonical_id_translation():
    """Convenience accessor: legacy 16-class ID → canonical 14-class ID."""
    # Unchanged: 0-8
    for i in range(9):
        assert Taxonomy.legacy_id_to_canonical_id(i) == i
    # Folded: 9, 10
    assert Taxonomy.legacy_id_to_canonical_id(9) == 0   # spine_split → spine_stress
    assert Taxonomy.legacy_id_to_canonical_id(10) == 13  # staple_detached → staple_issue
    # Shifted down by 2 after the fold
    assert Taxonomy.legacy_id_to_canonical_id(11) == 9   # detached_cover
    assert Taxonomy.legacy_id_to_canonical_id(12) == 10  # missing_piece
    assert Taxonomy.legacy_id_to_canonical_id(13) == 11  # water_damage
    assert Taxonomy.legacy_id_to_canonical_id(14) == 12  # color_fading
    assert Taxonomy.legacy_id_to_canonical_id(15) == 13  # staple_issue


def test_from_legacy_id_out_of_range_raises():
    with pytest.raises(TaxonomyError, match="out of range"):
        Taxonomy.from_legacy(16)
    with pytest.raises(TaxonomyError):
        Taxonomy.from_legacy(-1)
    with pytest.raises(TaxonomyError):
        Taxonomy.from_legacy(100)


# ---------------------------------------------------------------------------
# Utility methods
# ---------------------------------------------------------------------------

def test_all_canonical_ids():
    assert Taxonomy.all_canonical_ids() == list(range(14))


def test_quick_grade_ids():
    assert Taxonomy.quick_grade_ids() == list(range(8))


# ---------------------------------------------------------------------------
# Documented narrow-scope contract (regression guard against scope creep)
# ---------------------------------------------------------------------------

def test_legacy_aliases_stay_narrow_and_documented():
    """If anyone adds entries to LEGACY_ALIASES, this test forces an
    explicit conversation. The guardrail that keeps `from_legacy` from
    becoming a grab-bag is that this map is *small* and *justified*."""
    assert LEGACY_ALIASES == {
        "spine_split": "spine_stress",
        "spine_issue": "spine_stress",
        "staple_detached": "staple_issue",
    }, (
        "LEGACY_ALIASES grew beyond the documented folds/display aliases. "
        "New entries need explicit justification — see Taxonomy.from_legacy "
        "docstring for the narrow-scope contract."
    )
