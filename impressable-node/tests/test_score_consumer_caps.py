"""Accepted-evidence regressions; generated boxes only, no data/inference."""
import warnings

import pytest

from app.core.condition_grading import score_to_grade
from app.core.workspace_read_model import GradeCalculator
from app.models.premium import ViewSlot
from app.services.premium_pipeline import PremiumPipelineService, build_defect_evidence


def accepted_evidence(mode):
    rows = []
    for kind, count in [('spine_stress', 3), ('corner_wear', 5)]:
        for i in range(count):
            rows.append(build_defect_evidence({
                'detection_id': f'{kind}{i}', 'bbox': [100., 100., 100., 100.],
                'class_name': kind, 'confidence': 1., 'severity_label': 'negligible',
            }, ViewSlot.FRONT_FLAT, 1000, 1000))
    if mode == 'rust':
        rows.append(build_defect_evidence({
            'detection_id': 'rust', 'bbox': [100., 100., 100., 10.],
            'class_name': 'staple_issue', 'confidence': 1., 'severity_label': 'severe',
        }, ViewSlot.FRONT_FLAT, 1000, 1000))
    return rows


class CapturingCalculator(GradeCalculator):
    def _apply_caps_to_result(self, result, page_quality, accepted=None):
        super()._apply_caps_to_result(result, page_quality, accepted=accepted)
        self.raw_result = result


def compute(consumer, mode):
    evidence = accepted_evidence(mode)
    page_quality = 'brittle' if mode == 'page' else None
    dims = {'front_flat': (1000, 1000)}
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        # Only grading warnings matter here. A ResourceWarning for an event loop that some earlier test
        # leaked can be emitted by whichever test happens to trigger garbage collection (seen in CI).
        warnings.simplefilter('ignore', ResourceWarning)
        if consumer == 'premium':
            result = PremiumPipelineService()._compute_grades(
                evidence, page_quality=page_quality, view_dims=dims)
        else:
            calculator = CapturingCalculator()
            calculator._view_image_dims = dims
            report = calculator.compute(evidence, page_quality=page_quality)
            result = calculator.raw_result
            assert report.current_score == result.current_score
            assert report.potential_grade == result.potential_grade_str
    assert not caught, [str(item.message) for item in caught]
    return result


@pytest.mark.parametrize('consumer,mode,expected_current', [
    ('premium', 'page', 53.8), ('workspace', 'page', 53.8),
    ('premium', 'rust', 43.3), ('workspace', 'rust', 38.05),
])
def test_cap_clips_potential_when_current_already_below_cap(consumer, mode, expected_current):
    result = compute(consumer, mode)
    cap = 58. if mode == 'page' else 47.5
    # Preserve each existing adapter policy; only potential recovery is capped.
    assert result.current_score == pytest.approx(expected_current)
    assert result.current_score < cap
    assert result.current_score <= result.potential_score <= cap
    assert result.potential_score == pytest.approx(cap)
    assert (result.potential_grade_str, result.potential_grade_label) == score_to_grade(cap)
    assert ('page_quality:brittle' if mode == 'page' else 'staple_rust') in result.caps_applied
