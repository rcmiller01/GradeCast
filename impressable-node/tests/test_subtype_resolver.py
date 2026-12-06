"""Tests for app.core.subtype_resolver."""
from __future__ import annotations

import pytest

from app.core.subtype_resolver import resolve_subtype, SubtypeResolution


# ---------------------------------------------------------------------------
# Structural overrides — depth_assessment / pressing_difficulty
# ---------------------------------------------------------------------------

def test_structural_spine_resolves_to_crushed_spine():
    r = resolve_subtype(
        "spine_stress",
        vlm_description="moderate stress lines along spine",
        depth_assessment="structural",
    )
    assert r is not None
    assert r.subtype == "crushed_spine"
    assert r.pressable is False
    assert r.confidence == "override"
    assert r.severity == 5


def test_pressing_impossible_overrides_for_staple():
    r = resolve_subtype(
        "staple_issue",
        vlm_description="staple looks fine",
        pressing_difficulty="impossible",
    )
    assert r is not None
    assert r.subtype == "staple_detached"
    assert r.pressable is False
    assert r.confidence == "override"


def test_structural_overrides_keyword_match():
    """Even if keywords match a different subtype, structural wins."""
    r = resolve_subtype(
        "spine_stress",
        vlm_description="small spine tick mark, ~5mm",  # would match spine_tick
        depth_assessment="structural",
    )
    assert r.subtype == "crushed_spine"
    assert r.confidence == "override"


# ---------------------------------------------------------------------------
# Keyword-driven resolution
# ---------------------------------------------------------------------------

def test_spine_tick_via_keyword():
    r = resolve_subtype(
        "spine_stress",
        vlm_description="small stress mark on spine, hairline tick about 4mm",
    )
    assert r.subtype == "spine_tick"
    assert r.pressable is False
    assert r.confidence in ("high", "medium")


def test_spine_roll_via_keyword():
    r = resolve_subtype(
        "spine_stress",
        vlm_description="significant spine roll, cover curving away from spine",
    )
    assert r.subtype == "spine_roll"
    assert r.pressable is True
    assert r.confidence in ("high", "medium")


def test_water_damage_warping_pressable():
    r = resolve_subtype(
        "water_damage",
        vlm_description="cover bent and warped from moisture",
    )
    assert r.subtype == "warping"
    assert r.pressable is True


def test_water_damage_cockling_not_pressable():
    r = resolve_subtype(
        "water_damage",
        vlm_description="puckering and wrinkling on lower edge of pages",
    )
    assert r.subtype == "cockling"
    assert r.pressable is False


def test_oil_stain_specific_keyword():
    r = resolve_subtype(
        "stain",
        vlm_description="greasy oil mark on lower right cover",
    )
    assert r.subtype == "oil_stain"


def test_mold_overrides_water_stain_keyword():
    """A description mentioning both should pick the higher-severity match."""
    r = resolve_subtype(
        "stain",
        vlm_description="dark fungal growth, looks like water damage caused mildew",
    )
    # mold (severity 5) and water_stain (severity 4) both match; mold should win
    assert r.subtype == "mold"


def test_subscription_crease():
    r = resolve_subtype(
        "crease_bend",
        vlm_description="horizontal mailing fold across midpoint",
    )
    assert r.subtype == "subscription_crease"
    assert r.pressable is True


def test_corner_crease():
    r = resolve_subtype(
        "crease_bend",
        vlm_description="visible corner crease in lower-right, color-breaking",
    )
    assert r.subtype == "corner_crease"
    assert r.pressable is True


def test_writing_marking_subtype_writing():
    r = resolve_subtype(
        "writing_marking",
        vlm_description="pen scribble in upper left of cover",
    )
    assert r.subtype == "writing"


def test_writing_marking_subtype_stamp():
    r = resolve_subtype(
        "writing_marking",
        vlm_description="ink stamp on bottom margin",
    )
    assert r.subtype == "stamp"


def test_tear_chip_resolves_tear():
    r = resolve_subtype(
        "tear_chip",
        vlm_description="3cm tear extending from top edge into cover art",
    )
    assert r.subtype == "tear"


def test_tear_chip_resolves_edge_chip():
    r = resolve_subtype(
        "tear_chip",
        vlm_description="small chip nibbled from corner, ~2mm",
    )
    assert r.subtype == "edge_chip"


def test_missing_piece_punch_hole():
    r = resolve_subtype(
        "missing_piece",
        vlm_description="round punch hole near spine",
    )
    assert r.subtype == "punch_hole"


def test_missing_piece_wormhole():
    r = resolve_subtype(
        "missing_piece",
        vlm_description="multiple insect bore wormholes through pages",
    )
    assert r.subtype == "wormhole"


# ---------------------------------------------------------------------------
# Single-subtype classes (resolver is a passthrough)
# ---------------------------------------------------------------------------

def test_color_fading_passthrough():
    r = resolve_subtype("color_fading", vlm_description="color faded from sun exposure")
    assert r.subtype == "fading"
    assert r.confidence in ("high", "medium", "fallback")


def test_corner_wear_passthrough():
    r = resolve_subtype("corner_wear", vlm_description="bottom corners rounded")
    assert r.subtype == "corner_blunting"


def test_foxing_passthrough():
    r = resolve_subtype("foxing", vlm_description="brown age spots scattered across cover")
    assert r.subtype == "foxing"


# ---------------------------------------------------------------------------
# Fallbacks
# ---------------------------------------------------------------------------

def test_fallback_when_no_keywords_match():
    r = resolve_subtype("spine_stress", vlm_description="something visible at the spine")
    assert r is not None
    assert r.confidence == "fallback"
    # Fallback should be the lowest-severity subtype (commonly the default case)
    assert r.severity <= 3


def test_unknown_yolo_class_returns_none():
    r = resolve_subtype("nonexistent_class", vlm_description="anything")
    assert r is None


def test_empty_description_falls_back():
    r = resolve_subtype("crease_bend", vlm_description=None, gemma_description=None)
    assert r is not None
    assert r.confidence == "fallback"


# ---------------------------------------------------------------------------
# Pressability surface
# ---------------------------------------------------------------------------

def test_pressability_varies_within_spine_stress():
    """The whole point of the resolver: different subtypes -> different pressability."""
    pressable = resolve_subtype("spine_stress", vlm_description="spine roll")
    not_pressable = resolve_subtype("spine_stress", vlm_description="small spine tick mark")
    structural = resolve_subtype("spine_stress", depth_assessment="structural")

    assert pressable.pressable is True
    assert not_pressable.pressable is False
    assert structural.pressable is False


def test_resolution_is_serializable():
    r = resolve_subtype("spine_stress", depth_assessment="structural")
    # Should round-trip through dataclass.asdict or similar without exotic types
    from dataclasses import asdict
    d = asdict(r)
    assert d["subtype"] == "crushed_spine"
    assert d["pressable"] is False
    assert isinstance(d["matched_keywords"], list)
