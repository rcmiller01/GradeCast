"""Tests for geometric extent measurement + binary attribute banding
(severity plan steps 1-2, 2026-07-05)."""
from __future__ import annotations

import pytest

from app.core.extent_severity import (
    DEFAULT_COVER_HEIGHT_MM,
    ExtentMeasure,
    measure_extent,
)
from app.core.severity_attributes import (
    attributes_for,
    band_from_attributes,
    load_attribute_schema,
    render_attribute_questions,
)

COVER_W, COVER_H = 600, 900  # px; mm_per_px = 260/900


def test_spine_extent_measures_along_spine_axis_in_mm():
    # 20px wide, 180px tall spine split -> 180/900 = 20% of cover height,
    # 180 * (260/900) = 52 mm.
    m = measure_extent("spine_issue", [0, 100, 20, 180], COVER_W, COVER_H)
    assert m.kind == "spine_length"
    assert m.fraction == pytest.approx(0.2)
    assert m.length_mm == pytest.approx(52.0, abs=0.1)
    # grading_rules spine_issue bands: short<=10mm, partial<=~? , full.
    assert m.rules_band_id in {"partial", "full"}
    assert "mm" in m.prompt_text and "spine" in m.prompt_text


def test_tear_uses_long_axis_and_rules_cover_tear_bands():
    # 90px long horizontal tear: length fraction 90/900 = 10%.
    m = measure_extent("tear_chip", [10, 10, 90, 8], COVER_W, COVER_H)
    assert m.kind == "edge_length"
    assert m.length_mm == pytest.approx(26.0, abs=0.1)
    assert m.rules_band_id is not None  # cover_tear physical bands exist
    assert m.ordinal_band == 2


def test_area_family_uses_area_fraction_and_no_mm():
    # 60x90 stain on 600x900 = 1% of cover area -> band 2 under defaults.
    # wo20260821A round-3: area families now resolve a rules band by mapping
    # the geometric ordinal onto the family's severity_bands (stain band idx
    # 1 = 'noticeable'), so extent severity prices through the rules engine.
    m = measure_extent("stain", [50, 50, 60, 90], COVER_W, COVER_H)
    assert m.kind == "area_fraction"
    assert m.length_mm is None
    assert m.rules_band_id == "noticeable"
    assert m.fraction == pytest.approx(0.01)
    assert m.ordinal_band == 2
    assert "% of the cover area" in m.prompt_text


def test_extent_band_monotonic_in_size():
    small = measure_extent("water_damage", [0, 0, 30, 30], COVER_W, COVER_H)
    large = measure_extent("water_damage", [0, 0, 400, 500], COVER_W, COVER_H)
    assert small.ordinal_band < large.ordinal_band
    assert large.ordinal_band == 5


def test_unknown_family_falls_back_to_area_fraction():
    m = measure_extent("not_a_family", [0, 0, 60, 90], COVER_W, COVER_H)
    assert m.kind == "area_fraction"
    assert isinstance(m, ExtentMeasure)


def test_degenerate_bbox_is_safe():
    m = measure_extent("tear_chip", [0, 0, 0, 0], COVER_W, COVER_H)
    assert m.fraction == 0.0
    assert m.ordinal_band == 1


def test_attribute_schema_loads_and_has_families():
    schema = load_attribute_schema()
    assert "crease_bend" in schema
    assert any(a["name"] == "color_break" for a in schema["crease_bend"])


def test_band_from_attributes_shifts_and_clamps():
    # crease_bend: color_break +1, on_spine +1.
    assert band_from_attributes("crease_bend", 2, {"color_break": True}) == 3
    assert band_from_attributes(
        "crease_bend", 2, {"color_break": True, "on_spine": True}
    ) == 4
    assert band_from_attributes(
        "crease_bend", 5, {"color_break": True}
    ) == 5  # clamped
    assert band_from_attributes(
        "crease_bend", 1, {"color_break": False, "on_spine": False}
    ) == 1


def test_band_from_attributes_rejects_unknown_attribute():
    with pytest.raises(ValueError, match="unknown severity attributes"):
        band_from_attributes("crease_bend", 2, {"made_up": True})


def test_band_from_attributes_rejects_out_of_range_extent():
    with pytest.raises(ValueError, match="extent_band"):
        band_from_attributes("crease_bend", 0, {})


def test_render_attribute_questions_lists_each_binary_question():
    block = render_attribute_questions("tear_chip")
    assert '"penetrates_cover"' in block
    assert '"material_loss"' in block
    assert render_attribute_questions("unknown_family") == ""


def test_extent_plus_attributes_end_to_end():
    # A 52mm spine split (extent band from geometry) that breaks color and
    # penetrates to the interior lands at the top band deterministically.
    m = measure_extent("spine_issue", [0, 100, 20, 180], COVER_W, COVER_H)
    final = band_from_attributes(
        "spine_issue",
        m.ordinal_band,
        {"color_break": True, "through_to_interior": True},
    )
    assert final == min(5, m.ordinal_band + 2)
