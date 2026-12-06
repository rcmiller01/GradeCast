"""Combined boxes carry a merge note into the grade's per-defect lines (owner ask 2026-10-19)."""
import pytest

from app.core.workspace_read_model import GradeCalculator
from app.models.premium import ViewSlot
from app.services.premium_pipeline import LOCKED_COMBINE_POLICY, PremiumPipelineService, build_defect_evidence


def evidence():
    rows = []
    for name, box in [("merged", [100., 100., 120., 100.]), ("single", [600., 600., 100., 100.])]:
        rows.append(build_defect_evidence({
            "detection_id": name, "bbox": box, "class_name": "crease_bend",
            "confidence": 1., "severity_label": "moderate",
        }, ViewSlot.FRONT_FLAT, 1000, 1000))
    rows[0].merged_member_ids = ["a", "b"]
    rows[0].merged_member_boxes = [[100., 100., 60., 100.], [140., 100., 60., 100.], [160., 100., 60., 100.]]
    rows[0].merge_policy = LOCKED_COMBINE_POLICY
    return rows


def lines(result):
    out = {}
    for line in result.to_dict()["per_defect_attribution"]:
        if line["points"] > 0:
            out[line["detection_id"]] = line
    return out


@pytest.mark.parametrize("consumer", ["premium", "workspace"])
def test_a_combined_box_is_marked_on_its_grade_line(consumer):
    dims = {"front_flat": (1000, 1000)}
    if consumer == "premium":
        result = PremiumPipelineService()._compute_grades(evidence(), page_quality=None, view_dims=dims)
    else:
        calculator = GradeCalculator()
        calculator._view_image_dims = dims
        captured = {}
        original = calculator._apply_caps_to_result

        def capture(result, page_quality, accepted=None):
            original(result, page_quality, accepted=accepted)
            captured["result"] = result

        calculator._apply_caps_to_result = capture
        calculator.compute(evidence(), page_quality=None)
        result = captured["result"]
    by_id = lines(result)
    assert by_id["def_merged"]["merged_members"] == 2
    assert by_id["def_merged"]["merge_policy"] == LOCKED_COMBINE_POLICY
    assert "merged_members" not in by_id["def_single"]
