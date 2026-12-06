import pytest

from app.core.annotation_styles_loader import load_annotation_styles
from app.core.condition_grading import score_to_grade
from app.core.grading_rules_loader import load_grading_rules


def test_grading_rules_schema_validation():
    """
    Verify that the grading rules JSON can be loaded and conforms to the
    v2 (cg_points_v1) schema: all deductions in 0-100 POINTS, grades resolved
    exclusively through the ordered score_bands table.
    """
    rules = load_grading_rules()

    # Check top-level keys. The v1 "grades" ladder was deliberately deleted
    # (WO step 4); its replacement is the score_bands table.
    assert "metadata" in rules
    assert "score_bands" in rules
    assert "grades" not in rules
    assert "roles" in rules
    assert "page_quality" in rules
    assert "defects" in rules
    assert "defect_taxonomy" in rules
    assert "aggregation" in rules

    # Check metadata
    assert "version" in rules["metadata"]
    assert "source_urls" in rules["metadata"]
    # v2 identifies the score system explicitly.
    assert rules["metadata"].get("score_system") == "cg_points_v1"

    # Check score_bands (replaces the old grades ladder).
    bands = rules["score_bands"]
    assert isinstance(bands, list) and len(bands) > 0

    grades_in_table = {str(b["grade"]) for b in bands}
    # Ensure key grades exist in the band table.
    expected_grades = [
        "10.0",
        "9.8",
        "9.6",
        "9.4",
        "9.2",
        "9.0",
        "8.0",
        "7.0",
        "5.0",
        "3.0",
        "1.0",
        "0.5",
    ]
    for g in expected_grades:
        assert g in grades_in_table, f"Missing grade definition for {g}"

    # Structure of a band: label present, min_score numeric. The v1 fields
    # max_total_deduction / allowed_defect_profile were deleted in v2.
    g98 = next(b for b in bands if str(b["grade"]) == "9.8")
    assert "label" in g98
    assert isinstance(g98["min_score"], (int, float))

    # Band coverage invariant (mirrors the loader/engine validation):
    # sorted ascending, min_scores start at 0 (covers the whole 0-100 range)
    # and strictly increase (every score resolves to exactly one band).
    min_scores = sorted(float(b["min_score"]) for b in bands)
    assert min_scores[0] == 0.0, "score_bands must include min_score 0.0"
    for prev, curr in zip(min_scores, min_scores[1:]):
        assert curr > prev, f"score_bands min_score values must strictly increase ({prev} -> {curr})"

    # Check page_quality: v2 caps SCORES, not grades.
    expected_pq = ["white", "off_white", "cream", "tan", "brittle"]
    for pq in expected_pq:
        assert pq in rules["page_quality"], f"Missing page quality {pq}"
        assert "score_cap" in rules["page_quality"][pq]
        cap = float(rules["page_quality"][pq]["score_cap"])
        assert 0.0 <= cap <= 100.0

    # Check defects
    expected_defects = [
        "spine_tick",
        "spine_roll",
        "spine_issue",
        "corner_crease",
        "cover_fold",
        "corner_blunting",
        "color_loss",
        "foxing",
        "stain",
        "surface_dirt",
        "staple_rust",
        "staple_tear",
        "cover_tear",
        "page_tear",
        "detached_cover",
        "loose_page",
        "rust_migration",
        "tape_glue",
        "ink_touchup",
        "reinserted_page",
    ]
    for d in expected_defects:
        assert d in rules["defects"], f"Missing defect definition for {d}"
        defect = rules["defects"][d]
        assert "category" in defect
        assert "pressable" in defect
        assert "description" in defect

        # Check severity bands or score caps (v1 "grade_caps" became
        # score_caps in point space).
        if "severity_bands" in defect:
            assert isinstance(defect["severity_bands"], list)
            assert len(defect["severity_bands"]) > 0
            for band in defect["severity_bands"]:
                assert "id" in band
                assert "base_deduction" in band
                # v2: deductions are POINTS on the 0-100 score.
                deduction = float(band["base_deduction"])
                assert 0.0 <= deduction <= 100.0, (
                    f"{d}/{band['id']} base_deduction {deduction} outside [0, 100]"
                )
        elif "score_caps" in defect:
            assert isinstance(defect["score_caps"], dict)
        else:
            pytest.fail(f"Defect {d} must have severity_bands or score_caps")

    # Spot-check the mechanical x10.5 conversion of the v1 spine_tick ladder
    # (provisional values pending telemetry calibration).
    spine_tick_bands = {
        b["id"]: float(b["base_deduction"])
        for b in rules["defects"]["spine_tick"]["severity_bands"]
    }
    assert spine_tick_bands["micro"] == pytest.approx(0.53)
    assert spine_tick_bands["light"] == pytest.approx(1.05)
    assert spine_tick_bands["medium"] == pytest.approx(2.1)
    assert spine_tick_bands["heavy"] == pytest.approx(4.2)

    # Check aggregation. rounding_increment was deleted in v2 (never consumed;
    # closest-match snapping replaced by direct score_bands lookup).
    agg = rules["aggregation"]
    assert "base_score" in agg
    assert "category_caps" in agg
    assert "notes_templates" in agg
    assert "count_penalties" in agg
    cp = agg["count_penalties"]
    assert "total" in cp and isinstance(cp["total"], list)
    assert "non_pressable_ratio" in cp and isinstance(cp["non_pressable_ratio"], list)


def test_annotation_styles_align_with_taxonomy():
    rules = load_grading_rules()
    taxonomy_ids = set()
    for group in rules["defect_taxonomy"].values():
        for entry in group.get("defect_types", []):
            taxonomy_ids.add(entry["id"])

    styles = load_annotation_styles()
    assert taxonomy_ids == set(styles.keys())

    for defect_id, style in styles.items():
        assert style["label"], f"Missing label for {defect_id}"
        assert style["stroke"], f"Missing stroke for {defect_id}"
        assert style["fill"], f"Missing fill for {defect_id}"


def test_sample_calculation_logic():
    """
    Verify we can drive a calculation purely from the v2 rules data.

    Scenario: a candidate with 2 light spine ticks.

    v2 score space: deductions are POINTS subtracted from a base score of
    100. Two light ticks deduct 2 x 1.05 = 2.10 pts, leaving 97.90.

    Boundary semantics: band lookup assigns the HIGHEST band whose min_score
    the score reaches (score >= min_score), so a floor value itself is
    INCLUSIVE — 97.90 sits exactly on the 9.8 band's floor and resolves to
    9.8, not 9.6.
    """
    rules = load_grading_rules()

    spine_tick_rules = rules["defects"]["spine_tick"]
    light_band = next(
        b for b in spine_tick_rules["severity_bands"] if b["id"] == "light"
    )
    deduction_per_tick = light_band["base_deduction"]  # 1.05 pts (x10.5 of v1's 0.10)

    total_deduction = 2 * deduction_per_tick  # 2.10 pts
    final_score = rules["aggregation"]["base_score"] - total_deduction  # 97.90

    assert deduction_per_tick == pytest.approx(1.05)
    assert total_deduction == pytest.approx(2.10)

    # The data alone determines the outcome: 97.90 is exactly the 9.8 floor.
    band_98 = next(
        b for b in rules["score_bands"] if str(b["grade"]) == "9.8"
    )
    assert float(band_98["min_score"]) == pytest.approx(final_score)

    # And the single band lookup agrees: the score lands ON the 9.8 floor,
    # which is inclusive -> grade 9.8.
    grade_str, _label = score_to_grade(final_score)
    assert grade_str == "9.8"
