"""Synthetic regressions for the proposed repair; no real-data fixtures."""
import pytest
from app.core.condition_grading import compute_grade_from_profile, score_to_grade
from app.core.condition_profile import ConditionProfile
from app.models.premium import ViewSlot
from app.services.premium_pipeline import PremiumPipelineService, build_defect_evidence


def profile(kind='spine_tick', count=1):
    result = ConditionProfile()
    for i in range(count):
        result.edge_integrity.add_contribution(
            detection_id=f'synthetic-{i}', defect_type=kind, weight=.1,
            severity_normalized=.1, severity_label='micro', confidence=1.)
    return result


@pytest.mark.parametrize('kind', ['spine_tick', 'corner_blunting'])
def test_potential_cannot_reduce_a_current_score_above_recovery_ceiling(kind):
    result = compute_grade_from_profile(profile(kind))
    assert result.current_score > 97.9
    assert result.potential_score >= result.current_score
    assert (result.potential_grade_str, result.potential_grade_label) == score_to_grade(result.potential_score)


def test_configured_adjacent_grade_is_not_lost_to_float_display_suppression(monkeypatch):
    from app.core import condition_grading as grading
    import copy
    rules = copy.deepcopy(grading._load_rules())
    # Isolate the second defect independently from the default 9.8 ceiling:
    # the config supports higher recovery ceilings, which must use the ladder.
    rules['aggregation']['pressable_recovery']['max_score'] = 100.
    monkeypatch.setattr(grading, '_rules_cache', rules)
    result = grading.compute_grade_from_profile(profile())
    assert result.potential_score == 100.
    assert result.potential_grade_str == score_to_grade(result.potential_score)[0] == '10.0'


@pytest.mark.parametrize('page_quality', [None, 'brittle'])
@pytest.mark.parametrize('kind,severity', [('spine_stress','negligible'),('staple_issue','severe'),('spine_issue','severe')])
def test_pipeline_caps_preserve_potential_score_ladder(page_quality, kind, severity):
    ev = build_defect_evidence({'detection_id':'synthetic', 'bbox':[100.,100.,100.,10.],
        'class_name':kind, 'confidence':1., 'severity_label':severity}, ViewSlot.FRONT_FLAT, 1000, 1000)
    result = PremiumPipelineService()._compute_grades([ev], page_quality=page_quality, view_dims={'front_flat':(1000,1000)})
    assert result.potential_score >= result.current_score
    assert (result.potential_grade_str, result.potential_grade_label) == score_to_grade(result.potential_score)


def test_recovery_ceiling_still_bounds_improvement_from_below():
    result = compute_grade_from_profile(profile(count=10))
    assert result.current_score < 97.9
    assert result.current_score <= result.potential_score <= 97.9


def test_structural_cap_bounds_recovery_even_when_other_deductions_lower_current():
    p = ConditionProfile()
    p.structural_integrity.score = .8
    for i in range(60):
        p.edge_integrity.add_contribution(f'tick{i}', 'spine_tick', .01, .01, 'micro', 1.)
    for i in range(30):
        p.corner_integrity.add_contribution(f'corner{i}', 'corner_blunting', .01, .01, 'micro', 1.)
    r = compute_grade_from_profile(p)
    assert r.current_score == pytest.approx(7.6)
    assert 'structural_damage_severe' in r.caps_applied
    assert r.current_score <= r.potential_score <= 37.


def test_page_cap_clips_potential_even_within_the_same_displayed_grade():
    ev = build_defect_evidence({'detection_id':'same-band', 'bbox':[100.,100.,10.,10.],
        'class_name':'stain', 'confidence':1., 'severity_label':'negligible'}, ViewSlot.FRONT_FLAT, 1000, 1000)
    service = PremiumPipelineService()
    uncapped = service._compute_grades([ev], page_quality=None, view_dims={'front_flat':(1000,1000)})
    capped = service._compute_grades([ev], page_quality='cream', view_dims={'front_flat':(1000,1000)})
    assert uncapped.current_grade_str == capped.current_grade_str == '9.4'
    assert uncapped.potential_score > 93.7
    assert capped.current_score == capped.potential_score == 93.7
