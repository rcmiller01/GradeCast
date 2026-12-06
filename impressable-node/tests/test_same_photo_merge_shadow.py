"""Shadow of the same-photo merge rules (the same-photo box merging plan, 14 Nov 2026).

Robert, 14 Nov 2026: "Yes, shadow first". Rule 1 folds a spine box into the longer spine run it sits
in; rule 2 suggests (never merges) a box of another kind that sits inside a spine run. Both are
recorded only: no box is hidden, merged, regrown or regraded.
"""

from app.models.premium import DefectEvidence, SeverityLevel, ViewSlot
from app.services.same_photo_merge_shadow import (
    SAME_PHOTO_MERGE_SHADOW_POLICY,
    same_photo_merge_shadow,
)

SIZE = {ViewSlot.FRONT_FLAT: (900, 1200), ViewSlot.BACK_FLAT: (900, 1200)}
RUN = [20.0, 100.0, 60.0, 800.0]          # x, y, w, h: tall strip along the spine


def _defect(defect_id, kind, bbox, view=ViewSlot.FRONT_FLAT, **extra):
    x, y, w, h = bbox
    return DefectEvidence(
        id=defect_id,
        defect_type=kind,
        class_id=0,
        view=view,
        bbox=list(bbox),
        confidence=0.8,
        severity=SeverityLevel.MINOR,
        normalized_center=[(x + w / 2) / 900.0, (y + h / 2) / 1200.0],
        **extra,
    )


def _snapshot(defects):
    return [d.model_dump(mode="json") for d in defects]


def test_tick_inside_a_spine_run_is_recorded_as_a_fold_and_nothing_changes():
    defects = [
        _defect("run", "spine_issue", RUN),
        _defect("tick", "spine_issue", [30.0, 300.0, 30.0, 40.0]),
    ]
    before = _snapshot(defects)
    shadow = same_photo_merge_shadow(defects, view_sizes=SIZE)
    assert shadow["policy"] == SAME_PHOTO_MERGE_SHADOW_POLICY
    assert shadow["mode"] == "shadow"
    assert shadow["spine_fold_count"] == 1
    fold = shadow["spine_folds"][0]
    assert fold["view"] == "front_flat"
    assert fold["folded_id"] == "tick"
    assert fold["into_id"] == "run"
    assert fold["inside_share"] == 1.0
    assert shadow["same_as_suggestions"] == []
    assert _snapshot(defects) == before


def test_legacy_spine_stress_folds_like_spine_issue():
    defects = [
        _defect("run", "spine_stress", RUN),
        _defect("tick", "spine_issue", [30.0, 300.0, 30.0, 40.0]),
    ]
    assert same_photo_merge_shadow(defects, view_sizes=SIZE)["spine_fold_count"] == 1


def test_tear_inside_a_spine_run_is_a_suggestion_never_a_fold():
    defects = [
        _defect("run", "spine_issue", RUN),
        _defect("tear", "tear_chip", [25.0, 500.0, 30.0, 30.0]),
    ]
    before = _snapshot(defects)
    shadow = same_photo_merge_shadow(defects, view_sizes=SIZE)
    assert shadow["spine_folds"] == []
    assert shadow["same_as_suggestion_count"] == 1
    suggestion = shadow["same_as_suggestions"][0]
    assert suggestion == {
        "view": "front_flat",
        "defect_id": "tear",
        "defect_type": "tear_chip",
        "suggested_same_as_id": "run",
        "inside_share": 1.0,
    }
    assert _snapshot(defects) == before


def test_two_nested_tears_stay_two():
    defects = [
        _defect("big", "tear_chip", [100.0, 100.0, 100.0, 100.0]),
        _defect("small", "tear_chip", [120.0, 120.0, 30.0, 30.0]),
    ]
    shadow = same_photo_merge_shadow(defects, view_sizes=SIZE)
    assert shadow["spine_folds"] == [] and shadow["same_as_suggestions"] == []


def test_partly_inside_or_other_photo_or_short_box_is_left_alone():
    defects = [
        _defect("run", "spine_issue", RUN),
        # only half of it inside the run
        _defect("half", "spine_issue", [60.0, 300.0, 40.0, 40.0]),
        # same place, other photo
        _defect("back", "spine_issue", [30.0, 300.0, 30.0, 40.0], view=ViewSlot.BACK_FLAT),
        # a tick inside another tick is not a run
        _defect("tick_a", "spine_issue", [500.0, 500.0, 80.0, 80.0]),
        _defect("tick_b", "spine_issue", [510.0, 510.0, 20.0, 20.0]),
    ]
    shadow = same_photo_merge_shadow(defects, view_sizes=SIZE)
    assert shadow["spine_folds"] == [] and shadow["same_as_suggestions"] == []


def test_folds_resolve_to_the_outermost_run_so_nothing_chains():
    defects = [
        _defect("long", "spine_issue", [20.0, 50.0, 60.0, 1000.0]),
        _defect("short", "spine_issue", [25.0, 200.0, 40.0, 400.0]),
        _defect("tick", "spine_issue", [30.0, 300.0, 30.0, 40.0]),
        _defect("tear", "tear_chip", [30.0, 450.0, 20.0, 20.0]),
    ]
    shadow = same_photo_merge_shadow(defects, view_sizes=SIZE)
    folds = {f["folded_id"]: f["into_id"] for f in shadow["spine_folds"]}
    assert folds == {"short": "long", "tick": "long"}
    assert [s["suggested_same_as_id"] for s in shadow["same_as_suggestions"]] == ["long"]


def test_boxes_already_marked_duplicate_are_not_counted():
    defects = [
        _defect("run", "spine_issue", RUN),
        _defect("tick", "spine_issue", [30.0, 300.0, 30.0, 40.0], is_duplicate=True),
        _defect("tear", "tear_chip", [25.0, 500.0, 30.0, 30.0], is_duplicate=True),
    ]
    shadow = same_photo_merge_shadow(defects, view_sizes=SIZE)
    assert shadow["spine_folds"] == [] and shadow["same_as_suggestions"] == []


def test_a_run_that_is_itself_a_duplicate_is_not_a_target():
    defects = [
        _defect("run", "spine_issue", RUN, is_duplicate=True),
        _defect("tick", "spine_issue", [30.0, 300.0, 30.0, 40.0]),
    ]
    assert same_photo_merge_shadow(defects, view_sizes=SIZE)["spine_fold_count"] == 0


import pytest  # noqa: E402


@pytest.mark.asyncio
async def test_a_failing_shadow_never_fails_the_grade(tmp_path, monkeypatch):
    """The shadow only records; if it raises, the book still grades and the error is recorded."""
    from unittest.mock import AsyncMock, patch

    from PIL import Image

    import app.services.harness_pipeline as hp
    from app.harness.lanes import ViewLaneOutcome

    def broken(*_args, **_kwargs):
        raise ValueError("odd bbox")

    monkeypatch.setattr(hp, "same_photo_merge_shadow", broken)
    service = hp.HarnessPipelineService()
    slot = ViewSlot.FRONT_FLAT
    image_path = tmp_path / "front_flat.jpg"
    Image.new("RGB", (1200, 1800), (128, 128, 128)).save(image_path, "JPEG")
    comic_id = "merge-shadow-failure"
    session = service.get_or_create_session(comic_id)
    session["views"][slot.value] = {
        "path": str(image_path), "width": 1200, "height": 1800,
        "filename": "front_flat.jpg", "errors": [],
    }

    async def fake_detect_view(image, slot):
        crop = service._crop_service.extract(image, [50.0, 50.0, 60.0, 60.0], slot)
        return [{
            "detection_id": "d-1", "class_name": "stain", "class_id": 4,
            "bbox": [50.0, 50.0, 60.0, 60.0], "confidence": 0.72, "source": "yolo",
            "view": slot.value, "crop_key": crop.key,
        }], []

    async def fake_analyze_view(detections, **_kwargs):
        accepted = [dict(d, consensus_sources=["yolo", "vlm"], consensus_count=2) for d in detections]
        return ViewLaneOutcome(accepted_detections=accepted)

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(service, "_run_dino_reference_proposals", new_callable=AsyncMock, return_value=[]), \
        patch.object(service, "_run_clean_cover_diff", new_callable=AsyncMock, return_value=[]), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    assert result.telemetry_snapshot["same_photo_merge_shadow"] == {
        "policy": SAME_PHOTO_MERGE_SHADOW_POLICY,
        "mode": "shadow",
        "error": "ValueError: odd bbox",
    }
    assert result.defects
