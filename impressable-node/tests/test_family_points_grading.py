from copy import deepcopy

import pytest

from app.core.family_points_grading import (
    FamilyPointDefect,
    FamilyPointsConfigError,
    compute_family_points_grade,
    load_family_points_config,
    points_to_grade,
    validate_family_points_config,
)


def defect(
    defect_id: str,
    family: str = "tear_chip",
    severity: str = "minor",
    **kwargs: object,
) -> FamilyPointDefect:
    return FamilyPointDefect(defect_id, family, severity, **kwargs)


def test_perfect_book_has_100_condition_score_and_10_grade() -> None:
    result = compute_family_points_grade([])
    assert result.grade == 10.0
    assert result.condition_penalty == 0.0
    assert result.condition_score == 100.0


def test_every_family_point_table_is_severity_monotone() -> None:
    config = load_family_points_config()
    for family, table in config["family_severity_points"].items():
        grades = [
            compute_family_points_grade([defect("one", family, severity)], config).grade
            for severity in ("negligible", "minor", "moderate", "major", "severe")
        ]
        penalties = [
            compute_family_points_grade([defect("one", family, severity)], config).condition_penalty
            for severity in ("negligible", "minor", "moderate", "major", "severe")
        ]
        assert penalties == sorted(penalties), family
        assert grades == sorted(grades, reverse=True), family


def test_family_changes_points_for_same_severity() -> None:
    corner = compute_family_points_grade([defect("corner", "corner_wear", "moderate")])
    water = compute_family_points_grade([defect("water", "water_damage", "moderate")])
    assert corner.condition_penalty == 6.0
    assert water.condition_penalty == 10.0
    assert water.grade < corner.grade


def test_continuous_defect_members_are_deducted_once_at_worst_severity() -> None:
    result = compute_family_points_grade(
        [
            defect("a", severity="minor", continuous_defect_id="continuous-1"),
            defect("b", severity="major", continuous_defect_id="continuous-1"),
        ]
    )
    assert len(result.contributions) == 1
    assert result.contributions[0].member_ids == ("a", "b")
    assert result.contributions[0].severity == "major"
    assert result.condition_penalty == 14.7


def test_recurrence_diminishes_but_does_not_erase_separate_defects() -> None:
    result = compute_family_points_grade(
        [defect("a"), defect("b"), defect("c"), defect("d"), defect("e")]
    )
    assert [item.recurrence_multiplier for item in result.contributions] == [
        1.0,
        0.45,
        0.35,
        0.25,
        0.15,
    ]
    assert result.condition_penalty == pytest.approx(4.62)


def test_optional_family_recurrence_profile_changes_only_assigned_family() -> None:
    config = deepcopy(load_family_points_config())
    config["recurrence_profiles"] = {
        "accumulating": {"multipliers": [1.0, 0.8], "tail_multiplier": 0.6}
    }
    config["family_recurrence_profiles"] = {"water_damage": "accumulating"}
    water = compute_family_points_grade(
        [defect("w1", "water_damage"), defect("w2", "water_damage")], config
    )
    tears = compute_family_points_grade(
        [defect("t1", "tear_chip"), defect("t2", "tear_chip")], config
    )
    assert [item.recurrence_multiplier for item in water.contributions] == [1.0, 0.8]
    assert [item.recurrence_multiplier for item in tears.contributions] == [1.0, 0.45]


def test_extent_profile_weights_only_explicit_long_continuous_regions() -> None:
    config = deepcopy(load_family_points_config())
    config["extent_profiles"] = {
        "long_region": {
            "bands": [
                {"min_fraction": 0.25, "multiplier": 1.25},
                {"min_fraction": 0.50, "multiplier": 1.50},
                {"min_fraction": 0.75, "multiplier": 2.00},
            ]
        }
    }
    config["family_extent_profiles"] = {"spine_issue": "long_region"}
    short = compute_family_points_grade(
        [defect("short", "spine_issue", "minor", extent_fraction=0.10)], config
    )
    long = compute_family_points_grade(
        [defect("long", "spine_issue", "minor", extent_fraction=0.80)], config
    )
    unrelated = compute_family_points_grade(
        [defect("corner", "corner_wear", "minor", extent_fraction=0.80)], config
    )
    assert short.contributions[0].extent_multiplier == 1.0
    assert long.contributions[0].extent_multiplier == 2.0
    assert unrelated.contributions[0].extent_multiplier == 1.0
    assert long.condition_penalty == pytest.approx(short.condition_penalty * 2.0)


def test_explicit_spine_color_break_semantics_do_not_guess_unknown() -> None:
    unknown = compute_family_points_grade(
        [defect("unknown", "spine_issue", "moderate", spine_tick=True, color_break=None)]
    )
    no_break = compute_family_points_grade(
        [defect("no", "spine_issue", "moderate", spine_tick=True, color_break=False)]
    )
    breaks = compute_family_points_grade(
        [defect("yes", "spine_issue", "trace", spine_tick=True, color_break=True)]
    )
    not_a_tick = compute_family_points_grade(
        [defect("split", "spine_split", "major", spine_tick=False, color_break=False)]
    )
    assert unknown.contributions[0].severity == "moderate"
    assert no_break.contributions[0].severity == "negligible"
    assert breaks.contributions[0].severity == "minor"
    assert not_a_tick.contributions[0].severity == "major"


def test_invalid_extent_fails_closed() -> None:
    with pytest.raises(FamilyPointsConfigError, match="extent fraction"):
        compute_family_points_grade([defect("bad", extent_fraction=1.1)])


def test_confidence_never_changes_verified_defect_points() -> None:
    low = compute_family_points_grade([defect("a", confidence=0.01)])
    high = compute_family_points_grade([defect("a", confidence=0.99)])
    assert low.condition_penalty == high.condition_penalty
    assert low.grade == high.grade


@pytest.mark.parametrize(
    ("alias", "canonical"),
    [
        ("spine_stress", "spine_issue"),
        ("spine_split", "spine_issue"),
        ("staple_detached", "staple_issue"),
    ],
)
def test_legacy_family_aliases_fold_to_canonical(alias: str, canonical: str) -> None:
    result = compute_family_points_grade([defect("a", alias, "minor")])
    assert result.contributions[0].family == canonical


def test_cross_family_continuous_id_stays_separate() -> None:
    result = compute_family_points_grade(
        [
            defect("a", "spine_stress", "minor", continuous_defect_id="shared"),
            defect("b", "tear_chip", "minor", continuous_defect_id="shared"),
        ]
    )
    assert {item.family for item in result.contributions} == {"spine_issue", "tear_chip"}
    assert len(result.contributions) == 2


def test_color_fading_and_non_grade_eligible_evidence_are_excluded() -> None:
    result = compute_family_points_grade(
        [
            defect("fading", "color_fading", "severe"),
            defect("review", grade_eligible=False),
            defect("accepted"),
        ]
    )
    assert result.excluded_defect_ids == ("fading", "review")
    assert [item.defect_id for item in result.contributions] == ["accepted"]


def test_verified_physical_cap_is_separate_from_points() -> None:
    result = compute_family_points_grade(
        [
            defect(
                "detached",
                "detached_cover",
                "minor",
                physical_grade_cap=3.0,
                physical_grade_cap_reason="cover_physically_detached",
            )
        ]
    )
    assert result.uncapped_grade == 9.6
    assert result.grade == 3.0
    assert result.caps_applied == ("cover_physically_detached",)


def test_point_threshold_boundaries_are_explicit() -> None:
    config = load_family_points_config()
    assert points_to_grade(0.0, config) == 10.0
    assert points_to_grade(0.9, config) == 9.9
    assert points_to_grade(0.900001, config) == 9.8
    assert points_to_grade(90.0, config) == 1.0
    assert points_to_grade(90.000001, config) == 0.5


def test_invalid_non_monotone_family_table_fails_closed() -> None:
    config = deepcopy(load_family_points_config())
    config["family_severity_points"]["tear_chip"]["major"] = 1.0
    with pytest.raises(FamilyPointsConfigError, match="monotone"):
        validate_family_points_config(config)


def test_unknown_families_and_duplicate_ids_fail_closed() -> None:
    with pytest.raises(FamilyPointsConfigError, match="unknown grade family"):
        compute_family_points_grade([defect("a", "new_unknown_family")])
    with pytest.raises(FamilyPointsConfigError, match="duplicate defect id"):
        compute_family_points_grade([defect("a"), defect("a")])


def test_breakdown_reconciles_exactly_to_raw_penalty() -> None:
    result = compute_family_points_grade(
        [defect("a", "tear_chip", "moderate"), defect("b", "stain", "minor")]
    )
    assert sum(result.family_deductions.values()) == pytest.approx(result.raw_condition_penalty)
    assert sum(item.final_points for item in result.contributions) == pytest.approx(
        result.raw_condition_penalty
    )
