from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image

from app.harness.lanes import ViewLaneOutcome
from app.models.premium import ViewSlot
from app.services.harness_pipeline import (
    HarnessPipelineService,
    _appearance_reference_resolution,
    _append_appearance_lane_telemetry,
    _build_appearance_lane_telemetry_record,
)


def _save_image(path: Path, size: tuple[int, int] = (1200, 1800)) -> None:
    Image.new("RGB", size, (128, 128, 128)).save(path, "JPEG")


def _proposal(
    detection_id: str,
    *,
    class_name: str = "spine_stress",
    confidence: float = 0.86,
    **extra,
) -> dict:
    proposal = {
        "detection_id": detection_id,
        "class_name": class_name,
        "class_id": 0,
        "bbox": [50.0, 50.0, 60.0, 60.0],
        "confidence": confidence,
        "detector_confidence": confidence,
        "source": "yolo",
        "view": ViewSlot.FRONT_ANGLED.value,
        "consensus_sources": ["yolo"],
        "consensus_count": 1,
    }
    proposal.update(extra)
    return proposal


@pytest.mark.parametrize("family", ["water_damage", "detached_cover"])
def test_vlm_reject_auto_prune_policy_is_family_and_corroboration_gated(family):
    service = HarnessPipelineService()
    exact_reject = _proposal(
        f"{family}-reject",
        class_name=family,
        vlm_judge_attempted=True,
        vlm_verdict="reject",
        vlm_rejected=True,
        proposal_sources=[f"rfdetr:{family}"],
        proposal_source_count=1,
    )

    assert service._vlm_reject_auto_prune_reason(exact_reject) == (
        "vlm_reject_family_gate_v1"
    )
    assert service._vlm_reject_auto_prune_reason(
        dict(
            exact_reject,
            proposal_sources=[f"rfdetr:{family}", "yolo_sahi"],
            proposal_source_count=2,
            independent_corroboration=True,
        )
    ) is None
    assert service._vlm_reject_auto_prune_reason(
        dict(exact_reject, class_name="tear_chip")
    ) is None
    assert service._vlm_reject_auto_prune_reason(
        dict(exact_reject, class_name="foxing")
    ) is None
    assert service._vlm_reject_auto_prune_reason(
        dict(exact_reject, vlm_verdict="review_rebox_reclass")
    ) is None


def test_harness_prefers_adaptive_detector_derivative_and_reports_its_scale(tmp_path):
    service = HarnessPipelineService()
    working_path = tmp_path / "front_flat.jpg"
    detector_path = tmp_path / "front_flat_detector.jpg"
    native_path = tmp_path / "front_flat_native.jpg"
    _save_image(working_path, size=(800, 1200))
    _save_image(detector_path, size=(1800, 2400))
    _save_image(native_path, size=(3000, 4000))
    view_data = {
        "path": str(working_path),
        "detector_path": str(detector_path),
        "native_path": str(native_path),
        "working_width": 800,
        "working_height": 1200,
        "native_width": 3000,
        "native_height": 4000,
        "detector_resolution_mode": "adaptive",
        "detector_source_width": 3000,
        "detector_source_height": 4000,
        "detector_scale": 0.6,
        "detector_target_long_side": 2400,
        "detector_max_pixels": 6_000_000,
        "estimated_sahi_slices": 30,
    }

    selected_path, used_native = service._view_path_for_run(
        view_data,
        is_audit_single=False,
    )
    assert selected_path == detector_path
    assert used_native is False
    with Image.open(selected_path) as image:
        snapshot = service._view_resolution_snapshot(
            view_data,
            image,
            used_native=used_native,
        )
    assert snapshot == {
        "detector_width": 1800,
        "detector_height": 2400,
        "native_width": 3000,
        "native_height": 4000,
        "working_width": 800,
        "working_height": 1200,
        "used_native": False,
        "resolution_mode": "adaptive",
        "detector_source_width": 3000,
        "detector_source_height": 4000,
        "detector_scale": 0.6,
        "detector_target_long_side": 2400,
        "detector_max_pixels": 6_000_000,
        "estimated_sahi_slices": 30,
    }


@pytest.mark.parametrize(
    ("lane", "status", "expected_outcome"),
    [
        ("dino_reference", "ok", "ran"),
        ("dino_reference", "disabled", "skipped"),
        ("dino_reference", "missing_reference", "skipped"),
        ("dino_reference", "alignment_low_quality", "skipped"),
        ("dino_reference", "model_error", "error"),
        ("clean_cover_diff", "ok", "ran"),
        ("clean_cover_diff", "missing_reference", "skipped"),
        ("clean_cover_diff", "dependency_error", "error"),
        ("clean_cover_diff", "stage_error", "error"),
    ],
)
def test_appearance_lane_telemetry_record_shapes(lane, status, expected_outcome):
    record = _build_appearance_lane_telemetry_record(
        lane=lane,
        view_name="front_flat",
        status_record={
            "status": status,
            "error_type": "RuntimeError",
            "message": "test failure",
        },
        reference_resolution={
            "source_tier": "explicit_session_path",
            "path": "/tmp/reference.jpg",
            "validation_state": "validated_local",
        },
        dino_enabled=True,
        proposal_count=2,
        duration_ms=12.3456,
    )

    assert record["schema_version"] == "appearance_lane_telemetry.v1"
    assert record["lane"] == lane
    assert record["view"] == "front_flat"
    assert record["outcome"] == expected_outcome
    assert record["proposal_count"] == 2
    assert record["duration_ms"] == 12.346
    assert record["dino_enabled"] is True
    assert record["reference_resolution"]["validation_state"] == "validated_local"
    assert record["skip_reason"] == (status if expected_outcome == "skipped" else None)
    assert record["error_type"] == (
        "RuntimeError" if expected_outcome == "error" else None
    )
    assert record["error_message"] == (
        "test failure" if expected_outcome == "error" else None
    )


def test_appearance_reference_resolution_records_local_validation(tmp_path):
    reference = tmp_path / "front-reference.jpg"
    _save_image(reference)

    resolution = _appearance_reference_resolution(
        {
            "clean_reference_paths": {"front_flat": str(reference)},
            "clean_reference_source_by_view": {"front_flat": "stored_local_copy"},
        },
        view_name="front_flat",
        reference_path=str(reference),
    )

    assert resolution == {
        "source_tier": "stored_local_copy",
        "path": str(reference),
        "validation_state": "validated_local",
    }


def test_appearance_lane_telemetry_write_failure_is_nonfatal():
    class BrokenSession(dict):
        def setdefault(self, *_args, **_kwargs):
            raise RuntimeError("telemetry store unavailable")

    records = []
    _append_appearance_lane_telemetry(
        records,
        BrokenSession(),
        {"schema_version": "appearance_lane_telemetry.v1"},
    )

    assert records == [{"schema_version": "appearance_lane_telemetry.v1"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("slot", [ViewSlot.FRONT_FLAT, ViewSlot.BACK_FLAT])
async def test_harness_flat_cover_uses_dino_and_clean_diff_reference_stages(tmp_path, slot):
    service = HarnessPipelineService()
    image_path = tmp_path / f"{slot.value}.jpg"
    _save_image(image_path)

    comic_id = f"reference-stage-smoke-{slot.value}"
    session = service.get_or_create_session(comic_id)
    session["views"][slot.value] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": f"{slot.value}.jpg",
        "errors": [],
    }

    async def fake_detect_view(image, slot):
        crop = service._crop_service.extract(image, [50.0, 50.0, 60.0, 60.0], slot)
        return [
            {
                "detection_id": "yolo-1",
                "class_name": "stain",
                "class_id": 4,
                "bbox": [50.0, 50.0, 60.0, 60.0],
                "confidence": 0.72,
                "source": "yolo",
                "view": slot.value,
                "crop_key": crop.key,
            }
        ], []

    seen_detections = []

    async def fake_analyze_view(detections, **_kwargs):
        seen_detections.extend(detections)
        accepted = []
        for detection in detections:
            enriched = dict(detection)
            enriched["consensus_sources"] = list(
                detection.get("consensus_sources") or [detection.get("source", "detector")]
            )
            enriched["consensus_count"] = len(enriched["consensus_sources"])
            accepted.append(enriched)
        return ViewLaneOutcome(accepted_detections=accepted)

    dino_detection = {
        "bbox": [300.0, 300.0, 100.0, 120.0],
        "confidence": 0.95,
        "class_id": -1,
        "class_name": "dino_reference_anomaly",
        "source": "dino_reference_delta",
        "proposal_only": True,
    }

    async def fake_dino_stage(**kwargs):
        from app.services.premium_pipeline import _record_dino_reference_tile_heat

        _record_dino_reference_tile_heat(
            kwargs["view_slot"],
            [
                {
                    "tile_index": 17,
                    "box": [0.04, 0.02, 0.10, 0.07],
                    "score": 0.77,
                    "percentile": 94.0,
                }
            ],
        )
        return [dino_detection]

    clean_diff_detection = {
        "bbox": [48.0, 48.0, 120.0, 120.0],
        "bbox_space": "image_xyxy",
        "label": "stain",
        "confidence": 0.80,
        "source": "clean_diff",
        "evidence": "clean cover diff region",
    }

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            side_effect=fake_dino_stage,
        ) as dino_mock, \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[clean_diff_detection],
        ) as diff_mock, \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    yolo_seen = next(d for d in seen_detections if d["source"] == "yolo")
    dino_seen = next(d for d in seen_detections if d["source"] == "dino_reference_delta")
    assert set(yolo_seen["consensus_sources"]) == {"yolo", "clean_diff"}
    assert yolo_seen["consensus_count"] == 2
    assert yolo_seen["clean_diff_evidence"] is True
    assert yolo_seen["matched_diff_class_name"] == "stain"
    assert yolo_seen["matched_diff_iou"] > 0
    assert yolo_seen["dino_heat_score"] == pytest.approx(0.77)
    assert yolo_seen["dino_heat_percentile"] == pytest.approx(94.0)
    assert yolo_seen["dino_heat_tile_index"] == 17
    assert yolo_seen["dino_heat_overlap_min"] > 0.9
    assert dino_seen["proposal_only"] is True
    assert dino_seen["crop_key"]

    assert result.telemetry_snapshot["dino_reference_proposals"] == 1
    assert result.telemetry_snapshot["clean_reference_diff_regions"] == 1
    # Shadow of the same-photo merge rules (Robert 14 Nov: "Yes, shadow first"): recorded on every result.
    shadow = result.telemetry_snapshot["same_photo_merge_shadow"]
    assert shadow["policy"] == "same_photo_merge_shadow.v1"
    assert shadow["mode"] == "shadow"
    assert {"spine_folds", "same_as_suggestions", "spine_fold_count", "same_as_suggestion_count"} <= shadow.keys()
    assert result.model_versions["clean_reference_provider_order"] == "local,s3,gocollect,coverbrowser"
    assert result.model_versions["family_knowledge_card_set"] == "comic_grader_family_cards_v1"
    assert any(defect.detection_source == "dino_reference_delta" for defect in result.defects)
    assert dino_mock.await_args.kwargs["view_slot"] == slot
    assert diff_mock.await_args.kwargs["view_slot"] == slot


@pytest.mark.asyncio
async def test_harness_bouncer_outcome_telemetry_separates_review_reasons(tmp_path):
    service = HarnessPipelineService()
    image_path = tmp_path / "front_angled.jpg"
    _save_image(image_path)

    comic_id = "bouncer-outcome-telemetry"
    session = service.get_or_create_session(comic_id)
    session["views"][ViewSlot.FRONT_ANGLED.value] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front_angled.jpg",
        "errors": [],
    }

    proposals = [
        _proposal("accepted", consensus_sources=["yolo", "vlm"], consensus_count=2),
        _proposal("vlm-rejected", vlm_rejected=True, vlm_description="not damage"),
        _proposal(
            "water-vlm-rejected",
            class_name="water_damage",
            vlm_judge_attempted=True,
            vlm_verdict="reject",
            vlm_rejected=True,
            vlm_description="printed color, not water damage",
        ),
        _proposal("vlm-uncertain", vlm_uncertain=True),
        _proposal("heuristic-rejected", heuristic_rejected=True),
        _proposal("proposal-only", proposal_only=True, source="dino_reference_delta"),
        _proposal("policy-marginal"),
    ]

    async def fake_detect_view(image, slot):
        return [dict(proposal, view=slot.value) for proposal in proposals], []

    async def fake_analyze_view(detections, **_kwargs):
        by_id = {proposal["detection_id"]: proposal for proposal in detections}
        accepted = dict(
            by_id["accepted"],
            vlm_judge_attempted=True,
            vlm_adjusted_confidence=0.91,
            vlm_shadow_memory_judge_verdict="reject",
            vlm_shadow_memory_judge_confidence=0.22,
            vlm_shadow_memory_judge_reason="Prior caution examples matched.",
            vlm_shadow_memory_judge_delta={
                "baseline_verdict": "confirm",
                "shadow_verdict": "reject",
                "verdict_agrees": False,
                "baseline_class": "surface_wear",
                "shadow_class": None,
            },
            vlm_shadow_memory_retrieved_example_counts={
                "success": 1,
                "caution": 2,
                "correction": 0,
            },
        )
        return ViewLaneOutcome(
            accepted_detections=[accepted],
            review_detections=[
                dict(by_id["vlm-rejected"]),
                dict(by_id["water-vlm-rejected"]),
                dict(by_id["vlm-uncertain"]),
                dict(by_id["heuristic-rejected"]),
                dict(by_id["proposal-only"]),
                dict(by_id["policy-marginal"]),
            ],
            shadow_memory_judge_calls=2,
            shadow_memory_judge_successes=1,
            shadow_memory_judge_failures=1,
            shadow_memory_judge_ms=321.4,
        )

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    outcomes = result.telemetry_snapshot["bouncer_outcomes"]
    assert outcomes["selected"] == 7
    assert outcomes["accepted_grade_eligible"] == 1
    assert outcomes["review_candidate_total"] == 6
    assert outcomes["review_selected"] == 5
    assert outcomes["review_not_selected"] == 1
    assert outcomes["review_vlm_rejected"] == 1
    assert outcomes["review_vlm_rejected_auto_pruned"] == 1
    assert outcomes["review_vlm_uncertain"] == 1
    assert outcomes["review_heuristic_rejected"] == 1
    assert outcomes["review_proposal_only_unverified"] == 1
    assert outcomes["review_policy_marginal"] == 1
    assert outcomes["m2f_quality_reject"] == 6
    assert result.telemetry_snapshot["vlm_reject_auto_prune"] == {
        "enabled": True,
        "policy_version": "vlm_reject_family_gate_v1",
        "families": ["crease_bend", "detached_cover", "water_damage"],
        "require_single_source": True,
        "pruned_count": 1,
        "by_class": {"water_damage": 1},
        "by_view": {"front_angled": 1},
        "records": [
            {
                "origin_detection_id": "water-vlm-rejected",
                "view": "front_angled",
                "class_name": "water_damage",
                "bbox": [50.0, 50.0, 60.0, 60.0],
                "detector_confidence": 0.86,
                "source": "yolo",
                "proposal_sources": [],
                "proposal_source_count": 1,
                "vlm_verdict": "reject",
                "vlm_description": "printed color, not water damage",
                "policy_reason": "vlm_reject_family_gate_v1",
            }
        ],
    }
    assert all(
        defect.origin_detection_id != "water-vlm-rejected"
        for defect in result.defects
    )
    assert result.telemetry_snapshot["shadow_memory_judge_calls"] == 2
    assert result.telemetry_snapshot["shadow_memory_judge_successes"] == 1
    assert result.telemetry_snapshot["shadow_memory_judge_failures"] == 1
    assert result.telemetry_snapshot["shadow_memory_judge_ms"] == 321.4
    shadow_pairs = result.telemetry_snapshot["shadow_memory_judge_pairs"]
    assert len(shadow_pairs) == 1
    assert shadow_pairs[0]["candidate_id"] == "accepted"
    assert shadow_pairs[0]["origin_detection_id"] == "accepted"
    assert shadow_pairs[0]["expected_defect_id"] == "def_accepted"
    assert shadow_pairs[0]["bbox"] == [50.0, 50.0, 60.0, 60.0]
    assert shadow_pairs[0]["source"] == "yolo"
    assert shadow_pairs[0]["vlm_shadow_memory_judge_verdict"] == "reject"
    assert shadow_pairs[0]["vlm_shadow_memory_judge_delta"]["verdict_agrees"] is False
    assert shadow_pairs[0]["vlm_shadow_memory_retrieved_example_counts"] == {
        "success": 1,
        "caution": 2,
        "correction": 0,
    }
    assert result.defects[0].id == "def_accepted"
    assert result.defects[0].origin_detection_id == "accepted"


@pytest.mark.asyncio
async def test_harness_transposes_legacy_exif_oriented_image_on_read(tmp_path):
    service = HarnessPipelineService()
    image_path = tmp_path / "front_angled_legacy_native.jpg"
    source = Image.new("RGB", (2400, 1600), (128, 128, 128))
    exif = source.getexif()
    exif[274] = 6
    source.save(image_path, "JPEG", exif=exif.tobytes())

    comic_id = "legacy-exif-read"
    session = service.get_or_create_session(comic_id)
    session["views"][ViewSlot.FRONT_ANGLED.value] = {
        "path": str(image_path),
        "width": 2400,
        "height": 1600,
        "filename": "front_angled_legacy_native.jpg",
        "errors": [],
    }

    seen_sizes = []

    async def fake_detect_view(image, slot):
        seen_sizes.append(image.size)
        return [_proposal("accepted", view=slot.value, consensus_sources=["yolo", "vlm"], consensus_count=2)], []

    async def fake_analyze_view(detections, **_kwargs):
        return ViewLaneOutcome(accepted_detections=[dict(detections[0])])

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    assert seen_sizes == [(1600, 2400)]
    assert result.views[0].image_width == 1600
    assert result.views[0].image_height == 2400


@pytest.mark.asyncio
async def test_verified_dino_proposal_is_grade_eligible_after_lane_confirmation(tmp_path):
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)

    comic_id = "verified-dino-proposal-grade-eligible"
    session = service.get_or_create_session(comic_id)
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front_flat.jpg",
        "errors": [],
    }

    accepted_detection = {
        "detection_id": "dino-verified-1",
        "class_name": "corner_wear",
        "class_id": 1,
        "bbox": [300.0, 300.0, 100.0, 120.0],
        "confidence": 0.88,
        "detector_confidence": 0.95,
        "source": "dino_reference_delta",
        "view": "front_flat",
        "crop_key": "dino-crop",
        "proposal_only": True,
        "proposal_verified": True,
        "proposal_verified_by": "vlm",
        "proposal_verified_class": "corner_wear",
        "consensus_sources": ["dino_reference_delta", "vlm"],
        "consensus_count": 2,
        "vlm_description": "VLM confirmed physical corner wear.",
        "vlm_severity": "minor",
    }

    async def fake_detect_view(image, slot):
        return [], []

    async def fake_analyze_view(detections, **_kwargs):
        assert detections[0]["proposal_only"] is True
        return ViewLaneOutcome(accepted_detections=[accepted_detection])

    dino_detection = {
        "bbox": [300.0, 300.0, 100.0, 120.0],
        "confidence": 0.95,
        "class_id": -1,
        "class_name": "dino_reference_anomaly",
        "source": "dino_reference_delta",
        "proposal_only": True,
    }

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[dino_detection],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    dino_defects = [
        defect
        for defect in result.defects
        if defect.detection_source == "dino_reference_delta"
    ]
    assert len(dino_defects) == 1
    assert dino_defects[0].defect_type == "corner_wear"
    assert dino_defects[0].consensus_sources == ["dino_reference_delta", "vlm"]
    assert dino_defects[0].consensus_count == 2


def test_clean_diff_match_is_family_aware_and_not_grade_consensus():
    service = HarnessPipelineService()
    image = Image.new("RGB", (1200, 1800), (128, 128, 128))
    detections = [
        {
            "detection_id": "corner-1",
            "class_name": "corner_wear",
            "class_id": 1,
            "bbox": [48.0, 48.0, 120.0, 120.0],
            "confidence": 0.82,
            "source": "yolo",
            "view": "front_flat",
            "consensus_sources": ["yolo"],
            "consensus_count": 1,
        }
    ]
    diff_detections = [
        {
            "bbox": [48.0, 48.0, 168.0, 168.0],
            "bbox_space": "image_xyxy",
            "bbox_source_format": "xyxy",
            "label": "stain",
            "confidence": 0.90,
            "source": "clean_diff",
            "evidence": "lighting delta near corner",
        }
    ]

    merged = service._merge_clean_diff_detections(
        detections,
        diff_detections,
        image,
        ViewSlot.FRONT_FLAT,
    )

    assert len(merged) == 1
    assert set(merged[0]["consensus_sources"]) == {"yolo", "clean_diff"}
    assert merged[0]["consensus_count"] == 2
    assert merged[0]["clean_diff_evidence"] is True
    assert merged[0]["clean_diff_cross_family_match"] is True
    assert merged[0]["matched_diff_class_name"] == "stain"


def test_clean_diff_does_not_merge_into_proposal_only_dino_box():
    service = HarnessPipelineService()
    image = Image.new("RGB", (1200, 1800), (128, 128, 128))
    detections = [
        {
            "detection_id": "dino-1",
            "class_name": "stain",
            "class_id": 4,
            "bbox": [48.0, 48.0, 120.0, 120.0],
            "confidence": 0.35,
            "source": "dino_reference_delta",
            "view": "front_flat",
            "proposal_only": True,
            "consensus_sources": ["dino_reference_delta"],
            "consensus_count": 1,
        }
    ]
    diff_detections = [
        {
            "bbox": [48.0, 48.0, 168.0, 168.0],
            "bbox_space": "image_xyxy",
            "bbox_source_format": "xyxy",
            "label": "stain",
            "confidence": 0.80,
            "source": "clean_diff",
            "evidence": "clean cover diff region",
        }
    ]

    merged = service._merge_clean_diff_detections(
        detections,
        diff_detections,
        image,
        ViewSlot.FRONT_FLAT,
    )

    assert len(merged) == 2
    assert "clean_diff_evidence" not in merged[0]
    assert merged[0]["source"] == "dino_reference_delta"
    assert merged[1]["source"] == "clean_diff"
    assert merged[1]["consensus_sources"] == ["clean_diff"]


def test_clean_diff_harness_conversion_respects_bbox_space_contract():
    service = HarnessPipelineService()

    image_space = service._diff_detection_to_harness(
        {
            "bbox": [80.0, 160.0, 200.0, 280.0],
            "bbox_space": "image_xyxy",
            "label": "stain",
            "confidence": 0.91,
        },
        img_w=800,
        img_h=1200,
    )
    raw_v3 = service._diff_detection_to_harness(
        {
            "bbox": [120.0, 240.0, 300.0, 420.0],
            "bbox_space": "v3_xyxy",
            "bbox_coordinate_width": 1200,
            "bbox_coordinate_height": 1800,
            "label": "stain",
            "confidence": 0.91,
        },
        img_w=800,
        img_h=1200,
    )
    image_xywh = service._diff_detection_to_harness(
        {
            "bbox": [80.0, 160.0, 120.0, 120.0],
            "bbox_space": "image_xywh",
            "label": "stain",
            "confidence": 0.91,
        },
        img_w=800,
        img_h=1200,
    )

    assert image_space["bbox"] == pytest.approx([80.0, 160.0, 120.0, 120.0])
    assert raw_v3["bbox"] == pytest.approx([80.0, 160.0, 120.0, 120.0])
    assert image_xywh["bbox"] == pytest.approx([80.0, 160.0, 120.0, 120.0])
    with pytest.raises(ValueError, match="must declare image or coordinate-space metadata"):
        service._diff_detection_to_harness(
            {
                "bbox": [120.0, 240.0, 300.0, 420.0],
                "label": "stain",
                "confidence": 0.91,
            },
            img_w=800,
            img_h=1200,
        )
    with pytest.raises(ValueError, match="alignment unusable: resized"):
        service._diff_detection_to_harness(
            {
                "bbox": [80.0, 160.0, 200.0, 280.0],
                "bbox_space": "image_xyxy",
                "alignment_status": "resized",
                "label": "stain",
                "confidence": 0.91,
            },
            img_w=800,
            img_h=1200,
        )


def test_dino_overlap_records_existence_evidence_without_grade_consensus():
    service = HarnessPipelineService()
    detector = {
        "detection_id": "det-1",
        "class_name": "corner_wear",
        "class_id": 1,
        "bbox": [50.0, 50.0, 100.0, 120.0],
        "confidence": 0.82,
        "source": "rfdetr",
        "view": "front_flat",
        "consensus_sources": ["rfdetr"],
        "consensus_count": 1,
    }
    dino = {
        "detection_id": "dino-1",
        "class_name": "dino_reference_anomaly",
        "class_id": -1,
        "bbox": [45.0, 45.0, 120.0, 140.0],
        "confidence": 0.35,
        "source": "dino_reference_delta",
        "view": "front_flat",
        "proposal_only": True,
        "consensus_sources": ["dino_reference_delta"],
        "consensus_count": 1,
        "dino_anomaly_rank": 2,
        "dino_anomaly_score": 0.108,
        "dino_anomaly_percentile": 97.5,
        "dino_component_pad": 0.02,
        "dino_model_id": "facebook/dinov3-vits16-pretrain-lvd1689m",
        "dino_proposal_mode": "patch_component",
        "dino_tile_count": 4,
        "dino_tile_indices": [1, 2, 3, 4],
    }

    merged, unmatched = service._merge_dino_reference_evidence([detector], [dino])

    assert unmatched == []
    assert len(merged) == 1
    enriched = merged[0]
    # Existence-evidence tier: DINO overlap never grants grading consensus.
    assert enriched["consensus_sources"] == ["rfdetr"]
    assert enriched["consensus_count"] == 1
    assert "dino_reference_delta" not in (enriched.get("proposal_sources") or [])
    assert enriched["dino_reference_evidence"] is True
    assert enriched["matched_dino_overlap_min"] > 0.9
    assert enriched["dino_anomaly_score"] == 0.108
    assert enriched["dino_anomaly_percentile"] == 97.5
    assert enriched["dino_tile_indices"] == [1, 2, 3, 4]


def test_dino_overlap_keeps_strongest_anomaly_evidence():
    service = HarnessPipelineService()
    detector = {
        "detection_id": "det-1",
        "class_name": "corner_wear",
        "class_id": 1,
        "bbox": [50.0, 50.0, 100.0, 120.0],
        "confidence": 0.82,
        "source": "rfdetr",
        "view": "front_flat",
        "consensus_sources": ["rfdetr"],
        "consensus_count": 1,
    }

    def dino_box(detection_id, score, rank):
        return {
            "detection_id": detection_id,
            "class_name": "dino_reference_anomaly",
            "class_id": -1,
            "bbox": [45.0, 45.0, 120.0, 140.0],
            "confidence": 0.35,
            "source": "dino_reference_delta",
            "view": "front_flat",
            "proposal_only": True,
            "dino_anomaly_score": score,
            "dino_anomaly_rank": rank,
            "dino_anomaly_percentile": 90.0 + rank,
        }

    strong = dino_box("dino-strong", 0.108, 1)
    weak = dino_box("dino-weak", 0.041, 2)

    # Strong first, weak second: weak must not overwrite the recorded evidence.
    merged, unmatched = service._merge_dino_reference_evidence(
        [detector], [strong, weak]
    )
    assert unmatched == []
    assert merged[0]["dino_anomaly_score"] == 0.108
    assert merged[0]["dino_anomaly_rank"] == 1

    # Weak first, strong second: strong must replace the weak evidence.
    merged, unmatched = service._merge_dino_reference_evidence(
        [detector], [weak, strong]
    )
    assert unmatched == []
    assert merged[0]["dino_anomaly_score"] == 0.108
    assert merged[0]["dino_anomaly_rank"] == 1
    assert merged[0]["dino_reference_evidence"] is True
    assert merged[0]["consensus_count"] == 1


def test_grade_gate_requires_vlm_for_clean_diff_consensus(monkeypatch):
    monkeypatch.setenv("PREMIUM_REQUIRE_VLM_CONFIRMATION", "1")
    service = HarnessPipelineService()
    defect = SimpleNamespace(
        vlm_rejected=False,
        heuristic_rejected=False,
        consensus_count=2,
        consensus_sources=["yolo", "clean_diff"],
        detection_source="yolo",
    )

    assert service._grade_eligible_defect(defect) is False

    defect.consensus_sources = ["yolo", "clean_diff", "vlm"]
    defect.consensus_count = 3
    assert service._grade_eligible_defect(defect) is True


def test_color_fading_review_policy_blocks_grade_and_detector_fallback(monkeypatch):
    monkeypatch.setenv("PREMIUM_REQUIRE_VLM_CONFIRMATION", "1")
    service = HarnessPipelineService()
    defect = SimpleNamespace(
        vlm_color_fading_human_audit_required=True,
        vlm_color_fading_automated_grade_excluded=True,
        vlm_rejected=False,
        heuristic_rejected=False,
        heuristic_active_rejected=False,
        consensus_count=3,
        consensus_sources=["yolo", "clean_diff", "vlm"],
        detection_source="yolo",
        confidence=0.99,
        view=ViewSlot.FRONT_FLAT,
    )

    assert service._grade_eligible_defect(defect) is False
    assert service._detector_only_grade_fallback([defect]) == []


def test_color_fading_required_reviews_bypass_threshold_and_review_cap(monkeypatch):
    monkeypatch.setenv("PREMIUM_MAX_REVIEW_CANDIDATES_PER_VIEW", "0")
    service = HarnessPipelineService()
    required = {
        "detection_id": "fade-required",
        "class_name": "color_fading",
        "confidence": 0.01,
        "detector_confidence": 0.01,
        "vlm_color_fading_human_audit_required": True,
    }
    optional = {
        "detection_id": "stain-optional",
        "class_name": "stain",
        "confidence": 0.99,
        "detector_confidence": 0.99,
    }

    selected = service._select_review_candidates([optional, required])

    assert selected == [required]
    assert required["review_confidence_threshold_bypassed"] is True
    assert (
        required["review_confidence_bypass_reason"]
        == "color_fading_unconditional_human_review"
    )


@pytest.mark.asyncio
async def test_run_clean_cover_diff_instantiates_diff_service(monkeypatch, tmp_path):
    service = HarnessPipelineService()
    scan_path = tmp_path / "scan.jpg"
    clean_path = tmp_path / "clean.jpg"
    _save_image(scan_path)
    _save_image(clean_path)

    async def fake_find_clean_reference_cover(comic_id, session, view_slot=ViewSlot.FRONT_FLAT):
        return str(clean_path)

    calls = []

    async def fake_run_diff(self, scan_path: str, clean_path: str):
        calls.append((scan_path, clean_path))
        return {
            "defects_v3": [
                {
                    "bbox": [10.0, 20.0, 80.0, 90.0],
                    "label": "stain",
                    "confidence": 0.77,
                }
            ],
            "global_stats": {"mean_delta_e_after_toning_norm": 4.2},
        }

    monkeypatch.setattr(service, "_find_clean_reference_cover", fake_find_clean_reference_cover)
    monkeypatch.setattr(
        "app.services.clean_cover_diff_service.CleanCoverDiffService.run_diff",
        fake_run_diff,
    )

    result = await service._run_clean_cover_diff(
        "clean-diff-regression",
        {},
        str(scan_path),
    )

    assert calls == [(str(scan_path), str(clean_path))]
    assert result == [
        {
            "bbox": [10.0, 20.0, 80.0, 90.0],
            "label": "stain",
            "confidence": 0.77,
        }
    ]


@pytest.mark.asyncio
async def test_run_clean_cover_diff_marks_stored_local_copy_provenance(monkeypatch, tmp_path):
    """WO-2026-07-09-E: defects sourced against a stored local reference copy
    carry clean_reference_source="stored_local_copy" so audits can tell them
    apart from the CoverBrowser/GoCollect-sourced clean_diff default.
    """
    service = HarnessPipelineService()
    scan_path = tmp_path / "scan.jpg"
    clean_path = tmp_path / "clean.jpg"
    _save_image(scan_path)
    _save_image(clean_path)

    async def fake_find_clean_reference_cover(comic_id, session, view_slot=ViewSlot.FRONT_FLAT):
        # Mirrors what _find_clean_reference_cover itself does when the D3
        # stored-reference fast path resolves the view.
        session.setdefault("clean_reference_source_by_view", {})["front_flat"] = "stored_local_copy"
        return str(clean_path)

    async def fake_run_diff(self, scan_path: str, clean_path: str):
        return {
            "defects_v3": [
                {
                    "bbox": [10.0, 20.0, 80.0, 90.0],
                    "label": "stain",
                    "confidence": 0.77,
                }
            ],
            "global_stats": {"mean_delta_e_after_toning_norm": 4.2},
        }

    monkeypatch.setattr(service, "_find_clean_reference_cover", fake_find_clean_reference_cover)
    monkeypatch.setattr(
        "app.services.clean_cover_diff_service.CleanCoverDiffService.run_diff",
        fake_run_diff,
    )

    session = {}
    result = await service._run_clean_cover_diff(
        "clean-diff-stored-copy",
        session,
        str(scan_path),
        view_slot=ViewSlot.FRONT_FLAT,
    )

    assert result[0]["clean_reference_source"] == "stored_local_copy"


@pytest.mark.asyncio
async def test_audit_single_uses_working_image_for_detectors_by_default(tmp_path):
    service = HarnessPipelineService()
    working_path = tmp_path / "front_flat.jpg"
    native_path = tmp_path / "front_flat_native.jpg"
    _save_image(working_path, size=(800, 1200))
    _save_image(native_path, size=(1600, 2400))

    comic_id = "audit-native-resolution"
    session = service.get_or_create_session(comic_id)
    session["job_mode"] = "audit_single"
    session["views"]["front_flat"] = {
        "path": str(working_path),
        "native_path": str(native_path),
        "width": 800,
        "height": 1200,
        "working_width": 800,
        "working_height": 1200,
        "native_width": 1600,
        "native_height": 2400,
        "filename": "front.jpg",
        "errors": [],
    }

    detector_sizes = []

    async def fake_detect_view(image, slot):
        detector_sizes.append(image.size)
        return [], []

    async def fake_analyze_view(detections, **_kwargs):
        assert detections == []
        return ViewLaneOutcome()

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    assert detector_sizes == [(800, 1200)]
    front_view = result.views[0]
    assert front_view.image_width == 800
    assert front_view.image_height == 1200
    assert front_view.native_image_width == 1600
    assert front_view.native_image_height == 2400
    assert front_view.working_image_width == 800
    assert front_view.working_image_height == 1200
    assert front_view.used_native_image is False
    assert front_view.resolution_mode == "working"
    assert result.telemetry_snapshot["view_resolution"]["front_flat"] == {
        "detector_width": 800,
        "detector_height": 1200,
        "native_width": 1600,
        "native_height": 2400,
        "working_width": 800,
        "working_height": 1200,
        "used_native": False,
        "resolution_mode": "working",
    }


@pytest.mark.asyncio
async def test_harness_records_dino_status_telemetry(tmp_path):
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)

    comic_id = "dino-status-telemetry"
    session = service.get_or_create_session(comic_id)
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": [],
    }

    async def fake_detect_view(image, slot):
        return [], []

    async def fake_dino_stage(**_kwargs):
        from app.services.premium_pipeline import _record_dino_reference_status

        _record_dino_reference_status(
            "alignment_low_quality",
            metadata={"reason": "inlier_ratio_below_min"},
        )
        return []

    async def fake_analyze_view(detections, **_kwargs):
        assert detections == []
        return ViewLaneOutcome()

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(service, "_run_dino_reference_proposals", side_effect=fake_dino_stage), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    assert result.telemetry_snapshot["dino_reference_statuses"] == [
        "alignment_low_quality",
    ]
    assert result.telemetry_snapshot["dino_reference_status_records"] == [
        {
            "status": "alignment_low_quality",
            "metadata": {"reason": "inlier_ratio_below_min"},
        }
    ]
    lane_records = result.telemetry_snapshot["appearance_lane_telemetry_records"]
    assert [(row["lane"], row["outcome"], row["status"]) for row in lane_records] == [
        ("dino_reference", "skipped", "alignment_low_quality"),
        ("clean_cover_diff", "skipped", "missing_reference"),
    ]
    assert session["appearance_lane_telemetry_records"] == lane_records
    assert result.telemetry_snapshot["clean_reference_diff_status_records"] == []


@pytest.mark.asyncio
async def test_harness_skips_view_without_usable_path(tmp_path):
    service = HarnessPipelineService()
    back_path = tmp_path / "back_flat.jpg"
    _save_image(back_path)

    comic_id = "missing-view-path"
    session = service.get_or_create_session(comic_id)
    session["views"]["front_flat"] = {
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": ["validation failed"],
    }
    session["views"]["back_flat"] = {
        "path": str(back_path),
        "width": 1200,
        "height": 1800,
        "filename": "back.jpg",
        "errors": [],
    }

    async def fake_detect_view(image, slot):
        return [], []

    async def fake_analyze_view(detections, **_kwargs):
        assert detections == []
        return ViewLaneOutcome()

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    assert result.views_processed == 1
    assert result.views[0].view == ViewSlot.BACK_FLAT
    assert any("Skipping front_flat: view has no usable image path" in warning for warning in result.warnings)


@pytest.mark.asyncio
async def test_harness_fails_when_all_views_are_skipped(tmp_path):
    service = HarnessPipelineService()

    comic_id = "all-views-skipped"
    session = service.get_or_create_session(comic_id)
    session["views"]["front_flat"] = {
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": ["validation failed"],
    }

    with pytest.raises(ValueError, match="No usable views were processed"):
        await service.run_pipeline(comic_id)


@pytest.mark.asyncio
async def test_harness_uses_detector_grade_fallback_when_judge_has_no_success(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("PREMIUM_EVAL_DETECTOR_ONLY_GRADE_FALLBACK", "eval")
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)

    comic_id = "judge-outage-fallback"
    session = service.get_or_create_session(comic_id)
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": [],
    }

    detections = [
        {
            "detection_id": "yolo-tear-1",
            "class_name": "tear_chip",
            "class_id": 3,
            "bbox": [20.0, 20.0, 120.0, 120.0],
            "confidence": 0.88,
            "source": "yolo",
            "view": "front_flat",
        },
        {
            "detection_id": "yolo-tear-low",
            "class_name": "tear_chip",
            "class_id": 3,
            "bbox": [200.0, 20.0, 80.0, 80.0],
            "confidence": 0.30,
            "source": "yolo",
            "view": "front_flat",
        },
    ]

    async def fake_detect_view(image, slot):
        return [dict(detection) for detection in detections], []

    async def fake_analyze_view(detections, **_kwargs):
        candidates = []
        for detection in detections:
            candidate = dict(detection)
            candidate["consensus_sources"] = ["yolo"]
            candidate["consensus_count"] = 1
            candidate["vlm_required_missing"] = True
            candidate["vlm_description"] = "api_error:timeout"
            candidates.append(candidate)
        return ViewLaneOutcome(
            review_detections=candidates,
            vlm_calls=0,
            vlm_successes=0,
            vlm_failures=0,
        )

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    assert result.telemetry_snapshot["vlm_calls"] == 0
    assert result.telemetry_snapshot["vlm_successes"] == 0
    assert result.telemetry_snapshot["vlm_failures"] == 0
    assert result.telemetry_snapshot["detector_grade_fallback_used"] is True
    assert result.telemetry_snapshot["detector_grade_fallback_count"] == 1
    assert result.grade_confidence_status == "degraded_no_vlm"
    grade_inputs = [
        defect for defect in result.defects if defect.id in result.grade_input_defect_ids
    ]
    assert [defect.origin_detection_id for defect in grade_inputs] == ["yolo-tear-1"]
    assert all(defect.grade_eligible is True for defect in grade_inputs)
    assert {
        defect.origin_detection_id
        for defect in result.defects
        if defect.grade_eligible is not True
    } == {"yolo-tear-low"}
    assert any("VLM judge produced no successful verdicts" in warning for warning in result.warnings)
    assert float(result.current_grade) < 9.9


@pytest.mark.asyncio
async def test_harness_fails_closed_when_judge_has_no_success_by_default(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("PREMIUM_EVAL_DETECTOR_ONLY_GRADE_FALLBACK", raising=False)
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)

    comic_id = "judge-outage-fail-closed"
    session = service.get_or_create_session(comic_id)
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": [],
    }

    detection = {
        "detection_id": "yolo-tear-1",
        "class_name": "tear_chip",
        "class_id": 3,
        "bbox": [20.0, 20.0, 120.0, 120.0],
        "confidence": 0.88,
        "source": "yolo",
        "view": "front_flat",
    }

    async def fake_detect_view(image, slot):
        return [dict(detection)], []

    async def fake_analyze_view(detections, **_kwargs):
        candidate = dict(detections[0])
        candidate["consensus_sources"] = ["yolo"]
        candidate["consensus_count"] = 1
        candidate["vlm_required_missing"] = True
        candidate["vlm_description"] = "api_error:timeout"
        return ViewLaneOutcome(
            review_detections=[candidate],
            vlm_calls=0,
            vlm_successes=0,
            vlm_failures=0,
        )

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    assert result.telemetry_snapshot["detector_grade_fallback_used"] is False
    assert result.telemetry_snapshot["detector_grade_fallback_count"] == 0
    assert result.grade_confidence_status == "degraded_no_vlm"
    assert result.grade_input_defect_ids == []
    assert all(defect.grade_eligible is not True for defect in result.defects)
    assert any(
        "detector-only grade fallback is disabled" in warning
        for warning in result.warnings
    )


@pytest.mark.asyncio
async def test_harness_dino_corroborated_box_prefers_degraded_fallback(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("PREMIUM_EVAL_DETECTOR_ONLY_GRADE_FALLBACK", "eval")
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)

    comic_id = "dino-overlap-vlm-down"
    session = service.get_or_create_session(comic_id)
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": [],
    }

    detection = {
        "detection_id": "yolo-dino-supported",
        "class_name": "corner_wear",
        "class_id": 1,
        "bbox": [20.0, 20.0, 120.0, 120.0],
        "confidence": 0.88,
        "source": "yolo",
        "view": "front_flat",
    }

    async def fake_detect_view(image, slot):
        return [dict(detection)], []

    async def fake_analyze_view(detections, **_kwargs):
        candidate = dict(detections[0])
        # Post-N3 state: DINO overlap is existence evidence, not consensus.
        candidate["consensus_sources"] = ["yolo"]
        candidate["consensus_count"] = 1
        candidate["dino_reference_evidence"] = True
        candidate["matched_dino_iou"] = 0.41
        candidate["vlm_required_missing"] = True
        candidate["vlm_description"] = "VLM confirmation required but the judge produced no verdict"
        return ViewLaneOutcome(
            review_detections=[candidate],
            vlm_calls=1,
            vlm_successes=0,
            vlm_failures=1,
        )

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    assert result.telemetry_snapshot["detector_grade_fallback_used"] is True
    assert result.telemetry_snapshot["detector_grade_fallback_count"] == 1
    assert result.grade_confidence_status == "degraded_no_vlm"
    assert result.defects[0].vlm_required_missing is True
    assert result.defects[0].dino_reference_evidence is True
    assert "dino_reference_delta" not in result.defects[0].consensus_sources


@pytest.mark.asyncio
async def test_harness_clean_diff_corroborated_box_prefers_degraded_fallback(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("PREMIUM_EVAL_DETECTOR_ONLY_GRADE_FALLBACK", "eval")
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)

    comic_id = "clean-diff-vlm-down"
    session = service.get_or_create_session(comic_id)
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": [],
    }

    detection = {
        "detection_id": "yolo-clean-diff-supported",
        "class_name": "stain",
        "class_id": 4,
        "bbox": [20.0, 20.0, 120.0, 120.0],
        "confidence": 0.88,
        "source": "yolo",
        "view": "front_flat",
    }

    async def fake_detect_view(image, slot):
        return [dict(detection)], []

    async def fake_analyze_view(detections, **_kwargs):
        candidate = dict(detections[0])
        candidate["consensus_sources"] = ["yolo"]
        candidate["consensus_count"] = 1
        candidate["clean_diff_evidence"] = True
        candidate["matched_diff_iou"] = 0.46
        candidate["vlm_required_missing"] = True
        candidate["vlm_description"] = "VLM confirmation required but the judge produced no verdict"
        return ViewLaneOutcome(
            review_detections=[candidate],
            vlm_calls=1,
            vlm_successes=0,
            vlm_failures=1,
        )

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    assert result.telemetry_snapshot["detector_grade_fallback_used"] is True
    assert result.telemetry_snapshot["detector_grade_fallback_count"] == 1
    assert result.grade_confidence_status == "degraded_no_vlm"
    assert result.defects[0].vlm_required_missing is True
    assert result.defects[0].clean_diff_evidence is True
    assert "clean_diff" not in result.defects[0].consensus_sources


@pytest.mark.asyncio
async def test_harness_fallback_excludes_heuristic_rejected_detections(tmp_path):
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)

    comic_id = "heuristic-reject-vlm-down"
    session = service.get_or_create_session(comic_id)
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": [],
    }

    detection = {
        "detection_id": "heuristic-rejected-yolo",
        "class_name": "corner_wear",
        "class_id": 1,
        "bbox": [20.0, 20.0, 120.0, 120.0],
        "confidence": 0.95,
        "source": "yolo",
        "view": "front_flat",
    }

    async def fake_detect_view(image, slot):
        return [dict(detection)], []

    async def fake_analyze_view(detections, **_kwargs):
        candidate = dict(detections[0])
        candidate["consensus_sources"] = ["yolo"]
        candidate["consensus_count"] = 1
        candidate["heuristic_rejected"] = True
        candidate["heuristic_active_rejected"] = True
        candidate["vlm_description"] = "Heuristic rejected corner_wear"
        return ViewLaneOutcome(
            review_detections=[candidate],
            vlm_calls=1,
            vlm_successes=0,
            vlm_failures=1,
        )

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    assert result.telemetry_snapshot["detector_grade_fallback_used"] is False
    assert result.defects[0].heuristic_active_rejected is True


@pytest.mark.asyncio
async def test_harness_zero_confirm_marks_review_candidates_for_human_and_gemini(tmp_path):
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)

    comic_id = "zero-confirm-review-candidates"
    session = service.get_or_create_session(comic_id)
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": [],
    }

    detection = {
        "detection_id": "qwen-rejected-corner",
        "class_name": "corner_wear",
        "class_id": 1,
        "bbox": [20.0, 20.0, 120.0, 120.0],
        "confidence": 0.82,
        "source": "yolo",
        "view": "front_flat",
    }

    async def fake_detect_view(image, slot):
        return [dict(detection)], []

    async def fake_analyze_view(detections, **_kwargs):
        candidate = dict(detections[0])
        candidate["consensus_sources"] = ["yolo"]
        candidate["consensus_count"] = 1
        candidate["vlm_judge_attempted"] = True
        candidate["vlm_verdict"] = "reject"
        candidate["vlm_rejected"] = True
        candidate["vlm_description"] = "Qwen rejected this as printed corner art"
        return ViewLaneOutcome(
            review_detections=[candidate],
            vlm_calls=1,
            vlm_successes=1,
            vlm_failures=0,
        )

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    assert result.telemetry_snapshot["detector_grade_fallback_used"] is False
    assert result.telemetry_snapshot["zero_confirm_review_required"] is True
    assert (
        result.telemetry_snapshot["zero_confirm_review_reason"]
        == "no_confirmed_grade_defects_with_review_candidates"
    )
    assert result.telemetry_snapshot["zero_confirm_review_candidate_count"] == 1
    assert result.telemetry_snapshot["zero_confirm_review_selected_count"] == 1
    assert result.telemetry_snapshot["zero_confirm_review_suppressed_count"] == 0
    assert result.telemetry_snapshot["zero_confirm_review_top_k"] == 5
    assert result.telemetry_snapshot["zero_confirm_gemini_review_recommended"] is True
    assert result.telemetry_snapshot["clean_cover_possible"] is False
    assert result.defects[0].grade_eligible is False
    assert result.defects[0].needs_human_review is True
    assert result.defects[0].gemini_review_recommended is True
    assert result.defects[0].zero_confirm_review_rank == 1
    assert result.defects[0].zero_confirm_suppressed is False
    assert "zero_confirm_review_required" in result.defects[0].human_review_reason_codes


@pytest.mark.asyncio
async def test_harness_unresolved_gold_roi_gets_targeted_human_review(tmp_path):
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)

    comic_id = "gold-roi-targeted-human-review"
    session = service.get_or_create_session(comic_id)
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": [],
    }

    accepted = _proposal(
        "accepted-corner",
        class_name="corner_wear",
        confidence=0.91,
        bbox=[20.0, 20.0, 100.0, 100.0],
        view=ViewSlot.FRONT_FLAT.value,
    )
    gold_roi = _proposal(
        "goldroi-source-spine",
        class_name="spine_issue",
        confidence=0.99,
        bbox=[20.0, 200.0, 50.0, 700.0],
        source="gold_roi",
        proposal_only=True,
        proposal_sources=["gold_roi"],
        proposal_source_count=1,
        view=ViewSlot.FRONT_FLAT.value,
    )

    async def fake_detect_view(image, slot):
        return [dict(accepted), dict(gold_roi)], []

    async def fake_analyze_view(detections, **_kwargs):
        accepted_candidate = dict(detections[0])
        accepted_candidate["consensus_sources"] = ["yolo", "vlm"]
        accepted_candidate["consensus_count"] = 2
        accepted_candidate["vlm_judge_attempted"] = True
        accepted_candidate["vlm_verdict"] = "confirm"
        accepted_candidate["vlm_description"] = "physical corner wear"

        gold_candidate = dict(detections[1])
        gold_candidate["consensus_sources"] = ["gold_roi"]
        gold_candidate["consensus_count"] = 1
        gold_candidate["vlm_judge_attempted"] = True
        gold_candidate["vlm_verdict"] = "review_rebox_reclass"
        gold_candidate["vlm_uncertain"] = True
        gold_candidate["vlm_description"] = "target box may contain spine damage"

        return ViewLaneOutcome(
            accepted_detections=[accepted_candidate],
            review_detections=[gold_candidate],
            vlm_calls=2,
            vlm_successes=2,
            vlm_failures=0,
        )

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    assert result.telemetry_snapshot["zero_confirm_review_required"] is False
    assert result.telemetry_snapshot["gold_roi_human_review_required_count"] == 1
    gold_defect = next(
        defect for defect in result.defects if defect.detection_source == "gold_roi"
    )
    assert gold_defect.grade_eligible is False
    assert gold_defect.needs_human_review is True
    assert "gold_roi_verification_unresolved" in gold_defect.human_review_reason_codes


@pytest.mark.asyncio
async def test_harness_audit_resurrects_rejected_regions_under_single_budget(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("PREMIUM_HUMAN_REVIEW_BUDGET_PER_COVER", "2")
    monkeypatch.setenv("PREMIUM_ENABLE_REJECTED_REGION_REVIEW", "true")
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)

    comic_id = "audit-rejected-region-resurrection"
    session = service.get_or_create_session(comic_id)
    session["job_mode"] = "audit_single"
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": [],
    }

    accepted = _proposal(
        "accepted-spine",
        class_name="spine_issue",
        confidence=0.93,
        bbox=[24.0, 260.0, 60.0, 520.0],
        view=ViewSlot.FRONT_FLAT.value,
    )
    rejected = [
        _proposal(
            "rejected-crease-band",
            class_name="water_damage",
            confidence=0.91,
            bbox=[220.0, 340.0, 410.0, 110.0],
            view=ViewSlot.FRONT_FLAT.value,
            consensus_group_id="crease-band-region",
        ),
        _proposal(
            "rejected-tear-same-band",
            class_name="tear_chip",
            confidence=0.86,
            bbox=[250.0, 355.0, 340.0, 80.0],
            view=ViewSlot.FRONT_FLAT.value,
            consensus_group_id="crease-band-region",
        ),
        _proposal(
            "rejected-water-region",
            class_name="surface_wear",
            confidence=0.74,
            bbox=[790.0, 210.0, 170.0, 220.0],
            view=ViewSlot.FRONT_FLAT.value,
        ),
        _proposal(
            "rejected-corner-region",
            class_name="corner_wear",
            confidence=0.88,
            bbox=[1010.0, 1540.0, 100.0, 110.0],
            view=ViewSlot.FRONT_FLAT.value,
        ),
    ]

    async def fake_detect_view(image, slot):
        return [dict(accepted), *[dict(detection) for detection in rejected]], []

    async def fake_analyze_view(detections, **_kwargs):
        accepted_candidate = dict(detections[0])
        accepted_candidate["consensus_sources"] = ["yolo", "vlm"]
        accepted_candidate["consensus_count"] = 2
        accepted_candidate["vlm_judge_attempted"] = True
        accepted_candidate["vlm_verdict"] = "confirm"
        accepted_candidate["vlm_description"] = "physical spine damage"

        review_detections = []
        for detection in detections[1:]:
            candidate = dict(detection)
            candidate["consensus_sources"] = ["yolo"]
            candidate["consensus_count"] = 1
            candidate["vlm_judge_attempted"] = True
            candidate["vlm_verdict"] = "reject"
            candidate["vlm_rejected"] = True
            candidate["vlm_description"] = f"Rejected {candidate['class_name']} hypothesis"
            review_detections.append(candidate)

        return ViewLaneOutcome(
            accepted_detections=[accepted_candidate],
            review_detections=review_detections,
            vlm_calls=len(detections),
            vlm_successes=len(detections),
            vlm_failures=0,
        )

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    telemetry = result.telemetry_snapshot
    assert telemetry["zero_confirm_review_required"] is False
    assert telemetry["human_review_budget_per_cover"] == 2
    assert telemetry["human_review_budget_used_count"] == 2
    assert telemetry["rejected_region_review"]["cluster_count"] == 2
    assert telemetry["rejected_region_review"]["candidate_count"] == 2
    assert telemetry["rejected_region_review"]["selected_count"] == 2
    assert telemetry["rejected_region_review"]["suppressed_count"] == 0
    assert telemetry["rejected_region_review"]["uncorroborated_count"] == 1

    selected_rejected = [
        defect
        for defect in result.defects
        if "rejected_region_review_required" in defect.human_review_reason_codes
    ]
    assert len(selected_rejected) == 2
    assert sum(
        defect.origin_detection_id in {"rejected-crease-band", "rejected-tear-same-band"}
        for defect in selected_rejected
    ) == 1
    assert all(defect.needs_human_review for defect in selected_rejected)
    cluster_representative = next(
        defect
        for defect in selected_rejected
        if defect.origin_detection_id in {"rejected-crease-band", "rejected-tear-same-band"}
    )
    assert any(
        reason.startswith("rejected_region_cluster=")
        for reason in cluster_representative.vlm_review_reasons
    )


@pytest.mark.asyncio
async def test_harness_audit_surfaces_rebox_reclass_reviews_under_single_budget(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("PREMIUM_HUMAN_REVIEW_BUDGET_PER_COVER", "1")
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)

    comic_id = "audit-rebox-reclass-review-budget"
    session = service.get_or_create_session(comic_id)
    session["job_mode"] = "audit_single"
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": [],
    }

    accepted = _proposal(
        "accepted-spine",
        class_name="spine_issue",
        confidence=0.92,
        bbox=[30.0, 260.0, 60.0, 520.0],
        view=ViewSlot.FRONT_FLAT.value,
    )
    low_confidence_rebox = [
        _proposal(
            "rebox-low-detector-1",
            class_name="crease_bend",
            confidence=0.02,
            bbox=[220.0, 340.0, 410.0, 110.0],
            view=ViewSlot.FRONT_FLAT.value,
        ),
        _proposal(
            "rebox-low-detector-2",
            class_name="tear_chip",
            confidence=0.01,
            bbox=[760.0, 610.0, 120.0, 90.0],
            view=ViewSlot.FRONT_FLAT.value,
        ),
    ]
    rejected = _proposal(
        "rejected-other-region",
        class_name="corner_wear",
        confidence=0.88,
        bbox=[1010.0, 1540.0, 100.0, 110.0],
        view=ViewSlot.FRONT_FLAT.value,
    )

    async def fake_detect_view(image, slot):
        return [
            dict(accepted),
            *[dict(detection) for detection in low_confidence_rebox],
            dict(rejected),
        ], []

    async def fake_analyze_view(detections, **_kwargs):
        accepted_candidate = dict(detections[0])
        accepted_candidate["consensus_sources"] = ["yolo", "vlm"]
        accepted_candidate["consensus_count"] = 2
        accepted_candidate["vlm_judge_attempted"] = True
        accepted_candidate["vlm_verdict"] = "confirm"
        accepted_candidate["vlm_description"] = "physical spine damage"

        review_detections = []
        for detection in detections[1:3]:
            candidate = dict(detection)
            candidate["consensus_sources"] = ["yolo"]
            candidate["consensus_count"] = 1
            candidate["vlm_judge_attempted"] = True
            candidate["vlm_verdict"] = "review_rebox_reclass"
            candidate["vlm_uncertain"] = True
            candidate["vlm_description"] = "Physical damage visible, but box/class needs review"
            review_detections.append(candidate)

        rejected_candidate = dict(detections[3])
        rejected_candidate["consensus_sources"] = ["yolo"]
        rejected_candidate["consensus_count"] = 1
        rejected_candidate["vlm_judge_attempted"] = True
        rejected_candidate["vlm_verdict"] = "reject"
        rejected_candidate["vlm_rejected"] = True
        rejected_candidate["vlm_description"] = "Rejected printed art hypothesis"
        review_detections.append(rejected_candidate)

        return ViewLaneOutcome(
            accepted_detections=[accepted_candidate],
            review_detections=review_detections,
            vlm_calls=len(detections),
            vlm_successes=len(detections),
            vlm_failures=0,
        )

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    telemetry = result.telemetry_snapshot
    assert telemetry["zero_confirm_review_required"] is False
    assert telemetry["bouncer_outcomes"]["review_vlm_rebox_reclass"] == 2
    assert telemetry["rebox_reclass_review"]["candidate_count"] == 2
    assert telemetry["rebox_reclass_review"]["selected_count"] == 1
    assert telemetry["rebox_reclass_review"]["suppressed_count"] == 1
    assert telemetry["human_review_budget_per_cover"] == 1
    assert telemetry["human_review_budget_used_count"] == 1
    assert telemetry["rejected_region_review"]["selected_count"] == 0

    rebox_candidates = [
        defect
        for defect in result.defects
        if defect.origin_detection_id in {"rebox-low-detector-1", "rebox-low-detector-2"}
    ]
    assert len(rebox_candidates) == 2
    selected = [
        defect
        for defect in rebox_candidates
        if "review_rebox_reclass_required" in defect.human_review_reason_codes
    ]
    assert len(selected) == 1
    assert selected[0].needs_human_review is True


@pytest.mark.asyncio
async def test_harness_audit_uses_adaptive_human_review_budget(
    monkeypatch,
    tmp_path,
):
    monkeypatch.delenv("PREMIUM_HUMAN_REVIEW_BUDGET_PER_COVER", raising=False)
    monkeypatch.setenv("PREMIUM_AUDIT_ADAPTIVE_HUMAN_REVIEW_BUDGET", "true")
    monkeypatch.setenv("PREMIUM_AUDIT_HUMAN_REVIEW_BUDGET_CAP", "8")
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)

    comic_id = "audit-adaptive-human-review-budget"
    session = service.get_or_create_session(comic_id)
    session["job_mode"] = "audit_single"
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": [],
    }

    accepted = _proposal(
        "accepted-corner",
        class_name="corner_wear",
        confidence=0.92,
        bbox=[30.0, 40.0, 80.0, 80.0],
        view=ViewSlot.FRONT_FLAT.value,
    )
    review_candidates = [
        _proposal(
            f"rebox-region-{idx}",
            class_name="water_damage",
            confidence=0.05,
            bbox=[120.0 + idx * 95.0, 220.0 + (idx % 2) * 260.0, 60.0, 70.0],
            view=ViewSlot.FRONT_FLAT.value,
        )
        for idx in range(8)
    ]

    async def fake_detect_view(image, slot):
        return [dict(accepted), *[dict(detection) for detection in review_candidates]], []

    async def fake_analyze_view(detections, **_kwargs):
        accepted_candidate = dict(detections[0])
        accepted_candidate["consensus_sources"] = ["yolo", "vlm"]
        accepted_candidate["consensus_count"] = 2
        accepted_candidate["vlm_judge_attempted"] = True
        accepted_candidate["vlm_verdict"] = "confirm"
        accepted_candidate["vlm_description"] = "physical corner wear"

        review_detections = []
        for detection in detections[1:]:
            candidate = dict(detection)
            candidate["consensus_sources"] = ["yolo"]
            candidate["consensus_count"] = 1
            candidate["vlm_judge_attempted"] = True
            candidate["vlm_verdict"] = "review_rebox_reclass"
            candidate["vlm_uncertain"] = True
            candidate["vlm_description"] = (
                "Cloud critic saw possible physical damage; routed to review."
            )
            review_detections.append(candidate)

        return ViewLaneOutcome(
            accepted_detections=[accepted_candidate],
            review_detections=review_detections,
            vlm_calls=len(detections),
            vlm_successes=len(detections),
            vlm_failures=0,
        )

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    telemetry = result.telemetry_snapshot
    assert telemetry["human_review_budget_mode"] == "audit_adaptive"
    assert telemetry["human_review_budget_audit_adaptive_reason"] == "env_opt_in"
    assert telemetry["human_review_budget_per_cover"] == 8
    assert telemetry["human_review_budget_audit_region_cluster_count"] == 8
    assert telemetry["human_review_budget_used_count"] == 8
    assert telemetry["rebox_reclass_review"]["selected_count"] == 8
    assert sum(1 for defect in result.defects if defect.needs_human_review) == 8


@pytest.mark.asyncio
async def test_harness_audit_without_gold_uses_fixed_human_review_budget(
    monkeypatch,
    tmp_path,
):
    monkeypatch.delenv("PREMIUM_HUMAN_REVIEW_BUDGET_PER_COVER", raising=False)
    monkeypatch.delenv("PREMIUM_AUDIT_ADAPTIVE_HUMAN_REVIEW_BUDGET", raising=False)
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)

    comic_id = "audit-nongold-fixed-human-review-budget"
    session = service.get_or_create_session(comic_id)
    session["job_mode"] = "audit_single"
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": [],
    }

    accepted = _proposal(
        "accepted-corner",
        class_name="corner_wear",
        confidence=0.92,
        bbox=[30.0, 40.0, 80.0, 80.0],
        view=ViewSlot.FRONT_FLAT.value,
    )
    review_candidates = [
        _proposal(
            f"rebox-region-{idx}",
            class_name="water_damage",
            confidence=0.05,
            bbox=[120.0 + idx * 95.0, 220.0 + (idx % 2) * 260.0, 60.0, 70.0],
            view=ViewSlot.FRONT_FLAT.value,
        )
        for idx in range(8)
    ]

    async def fake_detect_view(image, slot):
        return [dict(accepted), *[dict(detection) for detection in review_candidates]], []

    async def fake_analyze_view(detections, **_kwargs):
        accepted_candidate = dict(detections[0])
        accepted_candidate["consensus_sources"] = ["yolo", "vlm"]
        accepted_candidate["consensus_count"] = 2
        accepted_candidate["vlm_judge_attempted"] = True
        accepted_candidate["vlm_verdict"] = "confirm"
        accepted_candidate["vlm_description"] = "physical corner wear"

        review_detections = []
        for detection in detections[1:]:
            candidate = dict(detection)
            candidate["consensus_sources"] = ["yolo"]
            candidate["consensus_count"] = 1
            candidate["vlm_judge_attempted"] = True
            candidate["vlm_verdict"] = "review_rebox_reclass"
            candidate["vlm_uncertain"] = True
            candidate["vlm_description"] = (
                "Cloud critic saw possible physical damage; routed to review."
            )
            review_detections.append(candidate)

        return ViewLaneOutcome(
            accepted_detections=[accepted_candidate],
            review_detections=review_detections,
            vlm_calls=len(detections),
            vlm_successes=len(detections),
            vlm_failures=0,
        )

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    telemetry = result.telemetry_snapshot
    assert telemetry["human_review_budget_mode"] == "audit_fixed_default"
    assert telemetry["human_review_budget_per_cover"] == 5
    assert telemetry["human_review_budget_used_count"] == 5
    assert telemetry["rebox_reclass_review"]["selected_count"] == 5
    assert sum(1 for defect in result.defects if defect.needs_human_review) == 5


@pytest.mark.asyncio
async def test_harness_audit_budget_uses_candidate_density_when_clusters_are_coarse(
    monkeypatch,
    tmp_path,
):
    monkeypatch.delenv("PREMIUM_HUMAN_REVIEW_BUDGET_PER_COVER", raising=False)
    monkeypatch.setenv("PREMIUM_AUDIT_ADAPTIVE_HUMAN_REVIEW_BUDGET", "true")
    monkeypatch.setenv("PREMIUM_AUDIT_HUMAN_REVIEW_BUDGET_FLOOR", "1")
    monkeypatch.setenv("PREMIUM_AUDIT_HUMAN_REVIEW_BUDGET_CAP", "15")
    monkeypatch.setenv("PREMIUM_AUDIT_HUMAN_REVIEW_CANDIDATES_PER_SLOT", "3")
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)

    comic_id = "audit-adaptive-candidate-density-budget"
    session = service.get_or_create_session(comic_id)
    session["job_mode"] = "audit_single"
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": [],
    }

    review_candidates = [
        _proposal(
            f"coarse-region-{idx}",
            class_name="water_damage",
            confidence=0.8 - idx * 0.02,
            bbox=[250.0 + idx * 3.0, 420.0 + idx * 2.0, 420.0, 360.0],
            view=ViewSlot.FRONT_FLAT.value,
        )
        for idx in range(12)
    ]

    async def fake_detect_view(image, slot):
        return [dict(detection) for detection in review_candidates], []

    async def fake_analyze_view(detections, **_kwargs):
        review_detections = []
        for detection in detections:
            candidate = dict(detection)
            candidate["consensus_sources"] = ["yolo"]
            candidate["consensus_count"] = 1
            candidate["vlm_judge_attempted"] = True
            candidate["vlm_verdict"] = "reject"
            candidate["vlm_rejected"] = True
            candidate["vlm_description"] = "Rejected coarse water hypothesis"
            review_detections.append(candidate)
        return ViewLaneOutcome(
            review_detections=review_detections,
            vlm_calls=len(review_detections),
            vlm_successes=len(review_detections),
            vlm_failures=0,
        )

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    telemetry = result.telemetry_snapshot
    assert telemetry["human_review_budget_mode"] == "audit_adaptive"
    assert telemetry["human_review_budget_audit_region_cluster_count"] == 0
    assert telemetry["human_review_budget_audit_candidate_count"] == 0
    assert telemetry["human_review_budget_audit_candidate_density_budget"] == 0
    assert telemetry["human_review_budget_per_cover"] == 1
    assert telemetry["vlm_reject_auto_prune"]["pruned_count"] == 12


@pytest.mark.asyncio
async def test_harness_zero_confirm_limits_human_review_to_ranked_top_k(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("PREMIUM_ZERO_CONFIRM_REVIEW_TOP_K", "5")
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)

    comic_id = "zero-confirm-ranked-top-k"
    session = service.get_or_create_session(comic_id)
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": [],
    }

    detections = [
        _proposal(
            "ordinary-surface-1",
            class_name="surface_wear",
            confidence=0.99,
            bbox=[500.0, 700.0, 100.0, 100.0],
            view=ViewSlot.FRONT_FLAT.value,
        ),
        _proposal(
            "ordinary-writing",
            class_name="writing_marking",
            confidence=0.98,
            bbox=[850.0, 700.0, 100.0, 100.0],
            view=ViewSlot.FRONT_FLAT.value,
        ),
        _proposal(
            "ordinary-stain",
            class_name="stain",
            confidence=0.97,
            bbox=[700.0, 900.0, 80.0, 80.0],
            view=ViewSlot.FRONT_FLAT.value,
        ),
        _proposal(
            "corner-zone",
            class_name="corner_wear",
            confidence=0.75,
            bbox=[15.0, 20.0, 80.0, 80.0],
            view=ViewSlot.FRONT_FLAT.value,
        ),
        _proposal(
            "tear-edge-zone",
            class_name="tear_chip",
            confidence=0.74,
            bbox=[1120.0, 500.0, 60.0, 90.0],
            view=ViewSlot.FRONT_FLAT.value,
        ),
        _proposal(
            "ordinary-crease",
            class_name="crease_bend",
            confidence=0.96,
            bbox=[500.0, 1100.0, 120.0, 90.0],
            view=ViewSlot.FRONT_FLAT.value,
        ),
        _proposal(
            # Lowest-confidence proposal in the fixture, but above tape's
            # 0.60 operating threshold (WO-F promotion, 2026-07-24) — the
            # protected-family ranking must still lift it into the top-k.
            # Sub-threshold tape is dropped before candidacy by design.
            "protected-tape-low-confidence",
            class_name="tape",
            confidence=0.65,
            bbox=[550.0, 900.0, 70.0, 70.0],
            view=ViewSlot.FRONT_FLAT.value,
        ),
    ]

    async def fake_detect_view(image, slot):
        return [dict(detection) for detection in detections], []

    async def fake_analyze_view(detections, **_kwargs):
        review_detections = []
        for detection in detections:
            candidate = dict(detection)
            candidate["consensus_sources"] = ["yolo"]
            candidate["consensus_count"] = 1
            candidate["vlm_judge_attempted"] = True
            candidate["vlm_verdict"] = "reject"
            candidate["vlm_rejected"] = True
            candidate["vlm_description"] = "Qwen rejected this candidate"
            review_detections.append(candidate)
        return ViewLaneOutcome(
            review_detections=review_detections,
            vlm_calls=len(review_detections),
            vlm_successes=len(review_detections),
            vlm_failures=0,
        )

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    assert result.telemetry_snapshot["zero_confirm_review_required"] is True
    candidate_count = result.telemetry_snapshot["zero_confirm_review_candidate_count"]
    assert candidate_count == 5
    assert result.telemetry_snapshot["vlm_reject_auto_prune"]["by_class"] == {
        "crease_bend": 1
    }
    assert result.telemetry_snapshot["zero_confirm_review_selected_count"] == 5
    assert (
        result.telemetry_snapshot["zero_confirm_review_suppressed_count"]
        == candidate_count - 5
    )
    assert result.telemetry_snapshot["zero_confirm_review_top_k"] == 5

    selected = [
        defect
        for defect in result.defects
        if "zero_confirm_review_required" in defect.human_review_reason_codes
    ]
    suppressed = [defect for defect in result.defects if defect.zero_confirm_suppressed]
    assert len(selected) == 5
    assert len(suppressed) == candidate_count - 5
    assert sum(1 for defect in result.defects if defect.needs_human_review) == 5
    assert sum(1 for defect in result.defects if defect.gemini_review_recommended) == 5
    assert {defect.zero_confirm_review_rank for defect in result.defects} == set(
        range(1, candidate_count + 1)
    )
    assert "protected-tape-low-confidence" in {
        defect.origin_detection_id for defect in selected
    }
    assert all("zero_confirm_review_required" not in defect.human_review_reason_codes for defect in suppressed)


@pytest.mark.asyncio
async def test_harness_audit_zero_confirm_reserves_boundary_zone_candidates(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("PREMIUM_HUMAN_REVIEW_BUDGET_PER_COVER", "3")
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)

    comic_id = "audit-zero-confirm-zone-diversity"
    session = service.get_or_create_session(comic_id)
    session["job_mode"] = "audit_single"
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": [],
    }

    detections = [
        _proposal(
            f"center-water-{idx}",
            class_name="water_damage",
            confidence=0.95 - idx * 0.02,
            bbox=[420.0, 520.0 + idx * 120.0, 260.0, 150.0],
            view=ViewSlot.FRONT_FLAT.value,
        )
        for idx in range(4)
    ] + [
        _proposal(
            "top-left-corner-chip",
            class_name="tear_chip",
            confidence=0.35,
            bbox=[18.0, 24.0, 56.0, 42.0],
            view=ViewSlot.FRONT_FLAT.value,
        ),
        _proposal(
            "bottom-right-corner-chip",
            class_name="tear_chip",
            confidence=0.34,
            bbox=[1020.0, 1600.0, 52.0, 50.0],
            view=ViewSlot.FRONT_FLAT.value,
        ),
    ]

    async def fake_detect_view(image, slot):
        return [dict(detection) for detection in detections], []

    async def fake_analyze_view(detections, **_kwargs):
        review_detections = []
        for detection in detections:
            candidate = dict(detection)
            candidate["consensus_sources"] = ["yolo"]
            candidate["consensus_count"] = 1
            candidate["vlm_judge_attempted"] = True
            candidate["vlm_verdict"] = "reject"
            candidate["vlm_rejected"] = True
            candidate["vlm_description"] = "Qwen rejected this candidate"
            review_detections.append(candidate)
        return ViewLaneOutcome(
            review_detections=review_detections,
            vlm_calls=len(review_detections),
            vlm_successes=len(review_detections),
            vlm_failures=0,
        )

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    selected_ids = {
        defect.origin_detection_id
        for defect in result.defects
        if "zero_confirm_review_required" in defect.human_review_reason_codes
    }
    assert len(selected_ids) == 2
    assert result.telemetry_snapshot["vlm_reject_auto_prune"]["by_class"] == {
        "water_damage": 4
    }
    assert "top-left-corner-chip" in selected_ids
    assert "bottom-right-corner-chip" in selected_ids


@pytest.mark.asyncio
async def test_harness_zero_confirm_marks_no_candidate_cover_as_possible_clean(tmp_path):
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)

    comic_id = "zero-confirm-clean-cover"
    session = service.get_or_create_session(comic_id)
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": [],
    }

    async def fake_detect_view(image, slot):
        return [], []

    async def fake_analyze_view(detections, **_kwargs):
        assert detections == []
        return ViewLaneOutcome()

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    assert result.defects == []
    assert result.telemetry_snapshot["zero_confirm_review_required"] is True
    assert (
        result.telemetry_snapshot["zero_confirm_review_reason"]
        == "no_candidates_possible_clean_cover"
    )
    assert result.telemetry_snapshot["zero_confirm_review_candidate_count"] == 0
    assert result.telemetry_snapshot["zero_confirm_review_selected_count"] == 0
    assert result.telemetry_snapshot["zero_confirm_review_suppressed_count"] == 0
    assert result.telemetry_snapshot["zero_confirm_review_top_k"] == 5
    assert result.telemetry_snapshot["zero_confirm_gemini_review_recommended"] is True
    assert result.telemetry_snapshot["clean_cover_possible"] is True


@pytest.mark.asyncio
async def test_harness_run_pipeline_does_not_clear_shared_crop_store(tmp_path):
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)
    sentinel = service._crop_service.extract(
        Image.new("RGB", (100, 100), "white"),
        [10.0, 10.0, 20.0, 20.0],
        ViewSlot.FRONT_FLAT,
    )

    comic_id = "crop-store-isolation"
    session = service.get_or_create_session(comic_id)
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": [],
    }

    async def fake_detect_view(image, slot):
        assert service._crop_service.get(sentinel.key) is sentinel
        return [], []

    async def fake_analyze_view(detections, **_kwargs):
        assert detections == []
        return ViewLaneOutcome()

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        await service.run_pipeline(comic_id)

    assert service._crop_service.get(sentinel.key) is sentinel


@pytest.mark.asyncio
async def test_harness_run_pipeline_cleans_run_local_crops_on_success(tmp_path):
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)
    run_crop_key = None

    comic_id = "crop-store-success-cleanup"
    session = service.get_or_create_session(comic_id)
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": [],
    }

    async def fake_detect_view(image, slot):
        nonlocal run_crop_key
        crop = service._crop_service.extract(image, [10.0, 10.0, 20.0, 20.0], slot)
        run_crop_key = crop.key
        assert service._crop_service.get(run_crop_key) is crop
        return [], []

    async def fake_analyze_view(detections, **_kwargs):
        assert detections == []
        return ViewLaneOutcome()

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        await service.run_pipeline(comic_id)

    assert run_crop_key is not None
    assert service._crop_service.get(run_crop_key) is None


@pytest.mark.asyncio
async def test_harness_run_pipeline_cleans_run_local_crops_on_exception(tmp_path):
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)
    run_crop_key = None

    comic_id = "crop-store-exception-cleanup"
    session = service.get_or_create_session(comic_id)
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": [],
    }

    async def fake_detect_view(image, slot):
        nonlocal run_crop_key
        crop = service._crop_service.extract(image, [10.0, 10.0, 20.0, 20.0], slot)
        run_crop_key = crop.key
        raise RuntimeError("detector exploded")

    with patch.object(service, "_detect_view", side_effect=fake_detect_view):
        with pytest.raises(RuntimeError, match="detector exploded"):
            await service.run_pipeline(comic_id)

    assert run_crop_key is not None
    assert service._crop_service.get(run_crop_key) is None


@pytest.mark.asyncio
async def test_harness_run_pipeline_uses_run_local_geometry_metrics(tmp_path):
    service = HarnessPipelineService()
    image_path = tmp_path / "front_flat.jpg"
    _save_image(image_path)
    service._geometry_snap_metrics_by_view["front_flat"] = {
        "enabled": True,
        "attempted": 99,
        "applied": 99,
        "skipped_non_structural": 0,
        "skipped_disabled": 0,
        "failed": 0,
        "boxes_resized_after_snap": 99,
    }

    comic_id = "geometry-metrics-isolation"
    session = service.get_or_create_session(comic_id)
    session["views"]["front_flat"] = {
        "path": str(image_path),
        "width": 1200,
        "height": 1800,
        "filename": "front.jpg",
        "errors": [],
    }

    async def fake_detect_view(image, slot):
        return [], []

    async def fake_analyze_view(detections, **_kwargs):
        assert detections == []
        return ViewLaneOutcome()

    with patch.object(service, "_detect_view", side_effect=fake_detect_view), \
        patch.object(
            service,
            "_run_dino_reference_proposals",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(
            service,
            "_run_clean_cover_diff",
            new_callable=AsyncMock,
            return_value=[],
        ), \
        patch.object(service._lane_runtime, "analyze_view", side_effect=fake_analyze_view):
        result = await service.run_pipeline(comic_id)

    proposal_geometry = result.telemetry_snapshot["proposal_geometry"]
    assert proposal_geometry["by_view"] == {}
    assert proposal_geometry["totals"]["attempted"] == 0
    assert result.telemetry_snapshot["boxes_resized_after_snap"] == 0
