"""
Score-space engine contract tests (wo20260821A Phase 3).

These encode the mobile Audit screen's trust guarantee:
  per_defect_attribution + cap_absorptions + count_penalties == total_deduction
  band_lookup(current_score) == current_grade_str
plus monotonicity, severity sensitivity, single ladder, and config validation.
"""

import json
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from app.core.condition_grading import (
    _legacy_rungs,
    _bands_from_rules,
    compute_grade_from_profile,
    score_bands,
    score_to_grade,
    validate_grading_rules,
)
from app.core.condition_profile import ConditionDimension, ConditionProfile


def make_profile(spec=None, details=None):
    p = ConditionProfile()
    for dim, score in (spec or {}).items():
        if dim.startswith("derived."):
            p.derived[dim[8:]] = ConditionDimension(score=score)
        else:
            getattr(p, dim).score = score
    return p


def add_detail(profile, dim_name, detection_id, defect_type, weight, severity, band=None, confidence=0.9):
    dim = profile.get_dimension(dim_name)
    dim.add_contribution(
        detection_id=detection_id,
        defect_type=defect_type,
        weight=weight,
        severity_normalized=severity,
        severity_label="unspecified",
        confidence=confidence,
    )
    # Thread a resolved band id into the contribution detail (engine reads
    # detail["severity_band"] when present).
    if band is not None:
        dim.contribution_details[-1]["severity_band"] = band


def total_attribution(result):
    # Full audit contract: displayed arithmetic reconciles BOTH ways.
    #   net  = lines + count_penalties                == total_deduction
    #   gross = net + cap_absorptions                 == gross_deduction
    # The score always uses net; absorption is disclosure of the pre-cap story.
    net = (
        sum(line.points for line in result.per_defect_attribution)
        + result.deduction_breakdown.get("count_penalties", 0.0)
    )
    gross = net + sum(a.absorbed_points for a in result.cap_absorptions)
    assert net == pytest.approx(result.total_deduction, abs=1e-4), (
        f"net {net} != total_deduction {result.total_deduction}"
    )
    assert gross == pytest.approx(result.gross_deduction, abs=1e-4), (
        f"gross {gross} != gross_deduction {result.gross_deduction}"
    )
    return net


class TestReconciliation:
    def test_attribution_sums_to_total(self):
        p = make_profile({"surface_integrity": 0.0})
        add_detail(p, "corner_integrity", "d1", "corner_crease", 0.5, 0.6)
        add_detail(p, "edge_integrity", "d2", "cover_fold", 0.4, 0.5)
        r = compute_grade_from_profile(p)
        assert total_attribution(r) == pytest.approx(r.total_deduction, abs=1e-6)

    def test_cap_absorption_reconciles(self):
        # Ten color-breaking corner creases (15.75 pts each priced) = 157.5
        # gross; the 31.5 category cap must bind and the absorbed remainder
        # must appear as an explicit line item.
        p = make_profile()
        for i in range(10):
            add_detail(
                p,
                "corner_integrity",
                f"d{i}",
                "corner_crease",
                0.9,
                1.0,
                band="color_breaking_large",
            )
        r = compute_grade_from_profile(p)
        assert any(
            a.category == "corner" and a.absorbed_points > 0
            for a in r.cap_absorptions
        )
        assert total_attribution(r) == pytest.approx(r.total_deduction, abs=1e-6)

    def test_random_profiles_reconcile(self):
        rng = random.Random(20260821)
        dim_names = [
            "surface_integrity",
            "edge_integrity",
            "corner_integrity",
            "structural_integrity",
            "surface_contamination",
            "manufacturing_anomalies",
            "derived.spine_integrity",
        ]
        defect_types = [
            "corner_crease",
            "cover_fold",
            "spine_tick",
            "stain",
            "foxing",
            "tape_glue",
            "staple_rust",
        ]
        for trial in range(30):
            p = make_profile()
            for i in range(rng.randint(0, 15)):
                add_detail(
                    p,
                    rng.choice(dim_names),
                    f"t{trial}-d{i}",
                    rng.choice(defect_types),
                    rng.uniform(0.1, 1.0),
                    rng.uniform(0.0, 1.0),
                )
            r = compute_grade_from_profile(p)
            assert total_attribution(r) == pytest.approx(
                r.total_deduction, abs=1e-4
            ), f"trial {trial} failed to reconcile"

    def test_band_lookup_matches_grade_str(self):
        p = make_profile()
        add_detail(p, "edge_integrity", "d1", "cover_fold", 0.3, 0.5)
        r = compute_grade_from_profile(p)
        grade, _ = score_to_grade(r.current_score)
        assert grade == r.current_grade_str


class TestMonotonicity:
    def test_adding_defect_never_raises_score(self):
        base = make_profile()
        add_detail(base, "corner_integrity", "d0", "corner_crease", 0.5, 0.5)
        r0 = compute_grade_from_profile(base)
        more = make_profile()
        add_detail(more, "corner_integrity", "d0", "corner_crease", 0.5, 0.5)
        add_detail(more, "edge_integrity", "d1", "cover_fold", 0.5, 0.5)
        r1 = compute_grade_from_profile(more)
        assert r1.current_score <= r0.current_score

    def test_band_coverage_complete_and_unique(self):
        bands = score_bands()
        scores = [b.min_score for b in bands]
        assert scores[0] == max(scores)  # sorted descending by construction
        assert min(scores) == 0.0
        # Every score in [0, 100] resolves to exactly one band
        for s in [0.0, 0.01, 16.0, 37.0, 47.5, 58.0, 68.5, 79.0, 89.5, 93.7, 97.9, 98.95, 99.99, 100.0]:
            grade, label = score_to_grade(s)
            assert grade
            assert label


class TestSeveritySensitivity:
    def test_spine_tick_bands_differ_materially(self):
        """The regression test for the old bands[0]-always bug: a heavy tick
        must cost materially more than a micro tick."""
        rules = json.load(
            open(Path(__file__).parents[1] / "app/config/grading_rules.json")
        )
        bands = rules["defects"]["spine_tick"]["severity_bands"]
        micro = next(b for b in bands if b["id"] == "micro")
        heavy = next(b for b in bands if b["id"] == "heavy")
        assert heavy["base_deduction"] >= 4.0 * micro["base_deduction"]

    def test_severity_threading_via_band(self):
        """Evidence carrying a resolved band id gets that band recorded in its
        attribution line."""
        p = make_profile()
        add_detail(p, "edge_integrity", "d1", "cover_fold", 0.3, 0.5, band="heavy")
        r = compute_grade_from_profile(p)
        line = next(l for l in r.per_defect_attribution if l.detection_id == "d1")
        assert line.severity_band == "heavy"

    def test_engine_prices_bands_differently(self):
        """The central severity regression (review fix): the ENGINE's actual
        deduction must differ between micro and heavy evidence with identical
        normalized severity — bands are priced, not just recorded."""
        rules = json.load(
            open(Path(__file__).parents[1] / "app/config/grading_rules.json")
        )
        micro_pts, heavy_pts = None, None
        for band in ("micro", "heavy"):
            p = make_profile()
            add_detail(p, "edge_integrity", "d1", "spine_tick", 0.5, 0.7, band=band)
            r = compute_grade_from_profile(p)
            line = next(l for l in r.per_defect_attribution if l.detection_id == "d1")
            assert line.severity_band == band
            if band == "micro":
                micro_pts = line.points
            else:
                heavy_pts = line.points
        assert micro_pts > 0
        # Config: micro 0.53 vs heavy 4.2 -> engine must reflect the ratio.
        cfg_micro = next(
            b["base_deduction"]
            for b in rules["defects"]["spine_tick"]["severity_bands"]
            if b["id"] == "micro"
        )
        cfg_heavy = next(
            b["base_deduction"]
            for b in rules["defects"]["spine_tick"]["severity_bands"]
            if b["id"] == "heavy"
        )
        assert heavy_pts == pytest.approx(cfg_heavy, rel=1e-6)
        assert micro_pts == pytest.approx(cfg_micro, rel=1e-6)

    def test_category_cap_actually_caps_score(self):
        """Review fix High-1 regression: absorbed amounts are disclosure only;
        ten heavy corner defects cannot push the score below the cap allows."""
        p = make_profile()
        for i in range(10):
            add_detail(p, "corner_integrity", f"d{i}", "corner_crease", 0.9, 1.0)
        r = compute_grade_from_profile(p)
        corner_total = sum(
            l.points for l in r.per_defect_attribution
            if l.defect_type == "corner_crease"
        )
        assert corner_total <= 31.5 + 1e-6
        assert sum(a.absorbed_points for a in r.cap_absorptions) >= 0
        # Score must equal base minus capped deduction exactly.
        assert r.current_score == pytest.approx(100.0 - r.total_deduction, abs=1e-6)


class TestSingleLadder:
    def test_engine_ladder_equals_score_bands(self):
        bands = {b.grade for b in score_bands()}
        rules = json.load(
            open(Path(__file__).parents[1] / "app/config/grading_rules.json")
        )
        table = {str(b["grade"]) for b in rules["score_bands"]}
        assert bands == table

    def test_legacy_rungs_derived_from_table(self):
        assert set(_legacy_rungs()) <= {float(g) for g in
            {b.grade for b in score_bands()}}


class TestConfigValidation:
    def _base_rules(self):
        return json.load(
            open(Path(__file__).parents[1] / "app/config/grading_rules.json")
        )

    def test_current_config_valid(self):
        validate_grading_rules(self._base_rules())

    def test_non_monotonic_bands_rejected(self):
        rules = self._base_rules()
        rules["score_bands"] = [
            {"min_score": 50.0, "grade": "5.0", "label": "A"},
            {"min_score": 50.0, "grade": "4.0", "label": "B"},
        ]
        with pytest.raises(ValueError):
            validate_grading_rules(rules)

    def test_missing_zero_band_rejected(self):
        rules = self._base_rules()
        rules["score_bands"] = [
            {"min_score": 10.0, "grade": "5.0", "label": "A"},
        ]
        with pytest.raises(ValueError):
            validate_grading_rules(rules)

    def test_out_of_range_deduction_rejected(self):
        rules = self._base_rules()
        rules["defects"]["spine_tick"]["severity_bands"][0]["base_deduction"] = 150.0
        with pytest.raises(ValueError):
            validate_grading_rules(rules)

    def test_grade_outside_scale_rejected(self):
        rules = self._base_rules()
        rules["score_bands"][0]["grade"] = "11.0"
        with pytest.raises(ValueError):
            validate_grading_rules(rules)


class TestPotentialGrade:
    def test_pressable_defects_restore_points(self):
        rules = json.load(
            open(Path(__file__).parents[1] / "app/config/grading_rules.json")
        )
        p = make_profile()
        # cover_fold is pressable:"sometimes" -> not True; use spine_tick (True)
        add_detail(p, "edge_integrity", "d1", "spine_tick", 0.5, 0.5)
        r = compute_grade_from_profile(p)
        pressable_pts = sum(
            l.points
            for l in r.per_defect_attribution
            if l.defect_type == "spine_tick"
        )
        # A recovery ceiling bounds improvement; it cannot reduce the
        # current score of a book already above that ceiling.
        expected_potential = max(r.current_score, min(
            r.current_score + pressable_pts,
            float(rules["aggregation"]["pressable_recovery"]["max_score"]),
        ))
        assert r.potential_score >= r.current_score
        assert r.potential_score == pytest.approx(expected_potential, abs=1e-6)

    def test_potential_never_exceeds_98_band_floor(self):
        p = make_profile()
        for i in range(5):
            add_detail(p, "edge_integrity", f"d{i}", "spine_tick", 0.5, 0.5)
        r = compute_grade_from_profile(p)
        assert float(r.potential_grade_str) <= 9.8
