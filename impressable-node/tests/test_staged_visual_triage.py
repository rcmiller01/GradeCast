import json
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from app.harness.agents import RFDETRDetectorAgent
from app.harness.crop_service import CropService
from app.harness.lanes import CANDIDATE_PROGRESS_PATH, FamilyLaneRuntime
from app.models.premium import ViewSlot
from app.services.harness_pipeline import HarnessPipelineService
from app.services.staged_visual_triage import deferred_qa_sample, route_geometry, write_receipt


def test_invalid_detector_geometry_is_recorded_without_aborting() -> None:
    rows = [
        {"view": "front_flat", "class_name": "tear_chip", "bbox": None, "confidence": "bad"},
        {"view": "front_flat", "class_name": "tear_chip", "bbox": [1, 2, 4, 5], "confidence": float("nan")},
    ]
    receipt = route_geometry(rows, image_sha256="a" * 64, image_size=(20, 20))
    assert receipt["raw_count"] == 2
    assert receipt["candidate_count"] == 1
    assert len(receipt["raw_queries"]) == 2
    assert receipt["raw_queries"][0]["bbox_xywh"] is None
    assert receipt["candidates"][0]["confidence"] == 0.0
    assert receipt["dispositions"][0]["action"] == "invalid_geometry"


def proposal(name, box, score, *, view="front_flat", family="tear_chip"):
    return {
        "detection_id": name, "bbox": box, "confidence": score,
        "view": view, "class_name": family, "model_id": "specialist-v1",
    }


def test_zero_score_is_routed_and_only_off_image_box_is_removed():
    routed = route_geometry(
        [proposal("weak", [10, 10, 5, 5], 0.0),
         proposal("off", [120, 10, 5, 5], 0.9)],
        image_sha256="a" * 64, image_size=(100, 100),
    )
    assert routed["raw_count"] == 2
    assert routed["candidate_count"] == 1
    assert routed["candidates"][0]["confidence"] == 0.0
    assert {row["action"] for row in routed["dispositions"]} == {
        "route_group", "invalid_geometry",
    }


def test_groups_preserve_every_member_and_never_cross_family_or_view():
    rows = [
        proposal("a", [10, 10, 20, 20], .2),
        proposal("b", [11, 11, 20, 20], .1),
        proposal("c", [11, 11, 20, 20], .9, family="corner_wear"),
        proposal("d", [11, 11, 20, 20], .8, view="front_angled"),
    ]
    routed = route_geometry(rows, image_sha256="b" * 64, image_size=(100, 100))
    assert routed["group_count"] == 3
    assert sorted(len(group["member_ids"]) for group in routed["groups"]) == [1, 1, 2]
    assert len({row["candidate_id"] for row in routed["candidates"]}) == 4
    assert len({row["candidate_id"] for row in routed["dispositions"]}) == 4


def test_group_bound_splits_without_dropping_and_ids_are_repeatable():
    rows = [proposal(str(index), [10, 10, 20, 20], index / 100) for index in range(10)]
    first = route_geometry(rows, image_sha256="c" * 64, image_size=(100, 100))
    second = route_geometry(rows, image_sha256="c" * 64, image_size=(100, 100))
    assert first == second
    assert sorted(len(group["member_ids"]) for group in first["groups"]) == [2, 8]
    assert first["candidate_count"] == len(first["dispositions"]) == 10


def test_ids_survive_detector_result_reordering_and_exact_duplicates_stay_distinct():
    rows = [proposal("a", [10, 10, 20, 20], .2),
            proposal("b", [50, 50, 20, 20], .1)]
    first = route_geometry(rows, image_sha256="c" * 64, image_size=(100, 100))
    reversed_rows = route_geometry(list(reversed(rows)), image_sha256="c" * 64,
                                   image_size=(100, 100))
    assert {row["candidate_id"] for row in first["candidates"]} == {
        row["candidate_id"] for row in reversed_rows["candidates"]
    }
    duplicates = route_geometry([rows[0], rows[0]], image_sha256="c" * 64,
                                image_size=(100, 100))
    assert len({row["candidate_id"] for row in duplicates["candidates"]}) == 2


def test_transitive_chain_does_not_merge_distinct_regions():
    rows = [
        proposal("left", [10, 10, 20, 20], .3),
        proposal("middle", [15, 10, 20, 20], .2),
        proposal("right", [20, 10, 20, 20], .1),
    ]
    routed = route_geometry(rows, image_sha256="d" * 64, image_size=(100, 100))
    assert routed["group_count"] == 2


def test_clipping_preserves_edge_touching_box():
    routed = route_geometry(
        [proposal("edge", [-4, 90, 10, 20], .001)],
        image_sha256="e" * 64, image_size=(100, 100),
    )
    assert routed["candidates"][0]["clipped_bbox_xyxy"] == [0.0, 90.0, 6.0, 100.0]


def test_receipt_is_idempotent_and_rejects_conflicting_replay(tmp_path):
    receipt = {"image_sha256": "f" * 64, "view": "front_flat", "candidate_count": 2}
    first = write_receipt(tmp_path, receipt)
    assert first == write_receipt(tmp_path, receipt)
    assert json.loads(first.read_text()) == receipt
    assert write_receipt(tmp_path, {**receipt, "visual_triage_elapsed_s": 2.3}) == first
    assert write_receipt(tmp_path, {**receipt, "image_path": "/uploads/job-b/front.jpg"}) == first
    with pytest.raises(ValueError, match=r"conflicting.*candidate_count"):
        write_receipt(tmp_path, {**receipt, "candidate_count": 3})


def test_receipt_rerun_ignores_run_scoped_detector_handles(tmp_path):
    def make(handle, box=(1, 2, 3, 4)):
        return {
            "image_sha256": "e" * 64, "view": "front_flat",
            "candidates": [{"candidate_id": "raw_a", "bbox_xyxy": list(box),
                            "source_detection_id": handle}],
            "locked_cover_stages": {"dispositions": [
                {"detection_id": handle, "action": "off_book", "bbox": list(box)}]},
        }
    first = write_receipt(tmp_path, make("run1"))
    assert write_receipt(tmp_path, make("run2")) == first
    with pytest.raises(ValueError, match=r"conflicting.*candidates"):
        write_receipt(tmp_path, make("run3", box=(1, 2, 3, 5)))


def test_receipt_rerun_ignores_how_long_the_spine_side_read_took(tmp_path):
    # ASM #72 graded again on 14 Nov 2026 failed twice: the back cover's receipt from 11 Nov differed only in
    # spine_side_gate.elapsed_s (5.732 s then 5.463 s and 5.976 s). The read itself must still match.
    def make(elapsed, decision="upright"):
        return {"image_sha256": "d" * 64, "view": "back_flat", "spine_side": "right", "spine_side_source": "default",
                "spine_side_gate": {"decision": decision, "e0": 1830, "e180": 6, "elapsed_s": elapsed,
                                    "margin": -0.9935, "policy": "spine_side_gate.v1", "total": 1836, "v0": 0, "v180": 0}}
    first = write_receipt(tmp_path, make(5.732))
    assert write_receipt(tmp_path, make(5.976)) == first
    with pytest.raises(ValueError, match=r"conflicting.*spine_side_gate"):
        write_receipt(tmp_path, make(5.5, decision="flipped"))


def test_deferred_qa_sample_is_repeatable_and_nonempty():
    ids = [f"group-{index}" for index in range(12)]
    assert deferred_qa_sample(ids) == deferred_qa_sample(list(reversed(ids)))
    assert len(deferred_qa_sample(ids)) == 1
    assert deferred_qa_sample([]) == []


@pytest.mark.asyncio
async def test_raw_rfdetr_path_asks_for_zero_floor_without_per_query_crops(monkeypatch):
    detector = RFDETRDetectorAgent(
        model_path="unused.pth", target_class_name="tear_chip", target_class_id=3,
        confidence_threshold=.9,
    )
    seen = []
    monkeypatch.setattr(detector, "_load_model", lambda: object())
    monkeypatch.setattr(detector, "_predict_with_temp_file",
                        lambda model, image, threshold: seen.append(threshold) or object())
    monkeypatch.setattr(detector, "_normalise_results", lambda result: [([1, 2, 3, 4], .001)])
    monkeypatch.setattr(detector._crop_service, "extract",
                        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("crop called")))
    rows = await detector.detect_raw(Image.new("RGB", (30, 30)), ViewSlot.FRONT_FLAT)
    assert seen == [0.0]
    assert len(rows) == 1 and rows[0]["confidence"] == .001


@pytest.mark.asyncio
async def test_shadow_capture_preserves_existing_selected_proposals(monkeypatch, tmp_path):
    monkeypatch.setenv("PREMIUM_STAGED_TRIAGE_MODE", "shadow")
    monkeypatch.setenv("PREMIUM_STAGED_TRIAGE_LEDGER_DIR", str(tmp_path))
    service = HarnessPipelineService()
    detector = RFDETRDetectorAgent(
        model_path="unused.pth", target_class_name="tear_chip", target_class_id=3,
        model_id="tear_probe", confidence_threshold=.12,
    )
    weak = proposal("weak", [10, 10, 10, 10], .01)
    strong = proposal("strong", [70, 70, 10, 10], .5)

    async def detect(_image, _view):
        return [strong], [weak, strong]

    monkeypatch.setattr(detector, "detect_with_raw_predict", detect)
    service._proposal_detectors = {"rfdetr"}
    service._rfdetr_detectors = [detector]
    selected, _warnings = await service._detect_view(
        Image.new("RGB", (100, 100), "white"), ViewSlot.FRONT_FLAT,
    )
    assert [row["detection_id"] for row in selected] == ["strong"]
    receipts = list(tmp_path.glob("*.json"))
    assert len(receipts) == 1
    saved = json.loads(receipts[0].read_text())
    assert saved["candidate_count"] == 2
    assert {row["source_detection_id"] for row in saved["candidates"]} == {"weak", "strong"}


@pytest.mark.asyncio
async def test_active_zero_floor_groups_without_confidence_or_footprint_rejection(monkeypatch, tmp_path):
    monkeypatch.setenv("PREMIUM_STAGED_TRIAGE_MODE", "active")
    monkeypatch.setenv("PREMIUM_STAGED_TRIAGE_LEDGER_DIR", str(tmp_path))
    service = HarnessPipelineService()
    detector = RFDETRDetectorAgent(
        model_path="unused.pth", target_class_name="tear_chip", target_class_id=3,
        model_id="tear_probe", confidence_threshold=.9,
    )

    async def detect_raw(_image, _view):
        return [
            proposal("weak", [10, 10, 10, 10], .001),
            proposal("overlap", [11, 11, 10, 10], .0001),
            proposal("off", [200, 200, 10, 10], .99),
        ]

    monkeypatch.setattr(detector, "detect_raw", detect_raw)
    service._proposal_detectors = {"rfdetr"}
    service._rfdetr_detectors = [detector]
    selected, _warnings = await service._detect_view(
        Image.new("RGB", (100, 100), "white"), ViewSlot.FRONT_FLAT,
    )
    assert len(selected) == 1
    assert selected[0]["staged_routing_action"] == "uncertain"
    assert len(selected[0]["staged_member_ids"]) == 2
    assert service._cover_footprint_gate_enabled is False
    saved = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert saved["raw_count"] == 3
    assert saved["candidate_count"] == 2
    assert saved["forwarded_group_count"] == 1


@pytest.mark.asyncio
async def test_active_lane_ignores_legacy_confidence_and_call_caps(monkeypatch):
    monkeypatch.setenv("PREMIUM_VLM_JUDGE_CONFIDENCE_THRESHOLDS", "tear_chip=0.9")
    crop_service = CropService()
    image = Image.new("RGB", (100, 100), "white")
    crop = crop_service.extract(image, [10, 10, 20, 20], ViewSlot.FRONT_FLAT)
    runtime = FamilyLaneRuntime(crop_service)
    runtime._family_packet_mode = "active"
    runtime._describe_agent.describe = AsyncMock(return_value=None)
    runtime._judge_detection = AsyncMock(return_value={
        "verdict": "reject", "reason": "test visual review", "judge_call_count": 1,
        "adjusted_confidence": .1, "adjusted_severity": 1,
        "corrected_class": None,
    })
    detection = {
        "detection_id": "group-one", "bbox": [10, 10, 20, 20],
        "confidence": .001, "class_name": "tear_chip", "class_id": 3,
        "source": "rfdetr", "view": "front_flat", "crop_key": crop.key,
    }
    detections = [{**detection, "detection_id": f"group-{index}"} for index in range(3)]
    await runtime.analyze_view(
        detections, ViewSlot.FRONT_FLAT, 100, 100, "active-zero-floor",
        max_judge_calls=0, staged_triage_active=True,
    )
    assert runtime._judge_detection.await_count == 3
    assert all(not row.get("vlm_judge_skipped_by_call_cap") for row in detections)
    assert all(not row.get("vlm_judge_skipped_by_confidence_floor") for row in detections)


@pytest.mark.asyncio
async def test_active_triage_respects_explicit_family_packet_off():
    crop_service = CropService()
    image = Image.new("RGB", (100, 100), "white")
    crop = crop_service.extract(image, [10, 10, 20, 20], ViewSlot.FRONT_FLAT)
    runtime = FamilyLaneRuntime(crop_service)
    runtime._family_packet_mode = "off"
    runtime._describe_agent.describe = AsyncMock(return_value=None)
    runtime._judge_detection = AsyncMock(return_value={
        "verdict": "reject", "reason": "test", "judge_call_count": 1,
        "adjusted_confidence": .1, "adjusted_severity": 1, "corrected_class": None,
    })
    runtime._run_family_packet_analysis = AsyncMock()
    detections = [
        {"detection_id": f"group-{index}", "bbox": [10 + index, 10, 20, 20],
         "confidence": .5, "class_name": family, "class_id": 3, "source": "rfdetr",
         "view": "front_flat", "crop_key": crop.key}
        for index, family in enumerate(("tear_chip", "tear_chip", "crease_bend"))
    ]
    await runtime.analyze_view(
        detections, ViewSlot.FRONT_FLAT, 100, 100, "packets-off",
        staged_triage_active=True,
    )
    runtime._run_family_packet_analysis.assert_not_awaited()
    assert runtime._judge_detection.await_count == 3


@pytest.mark.asyncio
async def test_active_checkpoint_resumes_completed_paid_candidate(tmp_path):
    crop_service = CropService()
    crop = crop_service.extract(Image.new("RGB", (100, 100)), [10, 10, 20, 20],
                                ViewSlot.FRONT_FLAT)
    runtime = FamilyLaneRuntime(crop_service)
    runtime._family_packet_mode = "active"
    runtime._describe_agent.describe = AsyncMock(return_value=None)
    runtime._judge_detection = AsyncMock(return_value={
        "verdict": "reject", "reason": "artifact", "judge_call_count": 1,
        "adjusted_confidence": .1, "adjusted_severity": 1,
        "corrected_class": None,
    })
    original = {
        "detection_id": "stable-group", "bbox": [10, 10, 20, 20],
        "confidence": .001, "class_name": "tear_chip", "class_id": 3,
        "source": "rfdetr", "view": "front_flat", "crop_key": crop.key,
    }
    checkpoint = tmp_path / "job.jsonl"
    token = CANDIDATE_PROGRESS_PATH.set(checkpoint)
    try:
        for _ in range(2):
            await runtime.analyze_view(
                [dict(original)], ViewSlot.FRONT_FLAT, 100, 100,
                "job:front_flat:imagehash:modelhash", staged_triage_active=True,
            )
    finally:
        CANDIDATE_PROGRESS_PATH.reset(token)
    assert runtime._judge_detection.await_count == 1
    assert any(json.loads(line).get("event") == "candidate_resumed"
               for line in checkpoint.read_text().splitlines())
    assert checkpoint.stat().st_mode & 0o777 == 0o600


def test_seed_policy_keeps_the_seed_box_and_rejects_oversized_members():
    rows = [
        proposal("seed", [100, 100, 20, 20], .9),
        proposal("near", [102, 102, 20, 20], .5),
        proposal("huge_low", [95, 95, 60, 60], .8),
        proposal("other_family", [100, 100, 20, 20], .7, family="crease_bend"),
    ]
    routed = route_geometry(rows, image_sha256="d" * 64, image_size=(1000, 1000), policy="seed")
    groups = {g["representative_id"]: g for g in routed["groups"]}
    seed_group = next(g for g in routed["groups"] if len(g["member_ids"]) == 2)
    assert routed["policy"] == "staged_visual_triage.seed_region.v1"
    assert seed_group["region_bbox_xyxy"] == [100, 100, 120, 120]
    assert seed_group["union_bbox_xyxy"] == [100, 100, 122, 122]
    # The 3.6x-area low-confidence box starts its own region instead of inflating the seed's.
    assert routed["group_count"] == 3
    assert {g["family"] for g in groups.values()} == {"tear_chip", "crease_bend"}


def test_seed_policy_routes_oversize_boxes_to_one_whole_view_group_per_family():
    rows = [
        proposal("small", [10, 10, 5, 5], .9),
        proposal("big1", [0, 0, 50, 50], .4),
        proposal("big2", [40, 40, 50, 50], .3),
    ]
    routed = route_geometry(rows, image_sha256="e" * 64, image_size=(100, 100), policy="seed")
    oversize = [g for g in routed["groups"] if g["oversize"]]
    assert len(oversize) == 1 and len(oversize[0]["member_ids"]) == 2
    assert oversize[0]["region_bbox_xyxy"] == [0, 0, 90, 90]
    assert routed["candidate_count"] == 3


def test_unknown_region_policy_is_rejected():
    with pytest.raises(ValueError):
        route_geometry([proposal("a", [1, 1, 2, 2], .5)], image_sha256="f" * 64,
                       image_size=(10, 10), policy="union")


def test_geometry_variant_receipts_sit_beside_the_default_receipt(tmp_path):
    from app.services.staged_visual_triage import write_receipt

    base = {"image_sha256": "a" * 64, "view": "front_flat", "groups": [{"group_id": "g1"}]}
    default = write_receipt(tmp_path, base)
    clipped = write_receipt(tmp_path, {**base, "groups": [{"group_id": "g2"}], "geometry_variant": "edgesnap_clip24"})

    assert default != clipped
    assert "+edgesnap_clip24_" in clipped.name and "+" not in default.name


def test_long_geometry_variant_receipt_name_fits_the_filesystem(tmp_path):
    # Live failure 2026-10-11 (job f92fffb2): the floors variant pushed the receipt
    # name to 260 characters and every graded job failed with "File name too long".
    from app.services.staged_visual_triage import write_receipt

    variant = "edgesnap_trust_clip11e3_oncover5_minscore0020_floors_keep098prod20261010"
    base = {
        "image_sha256": "7c" * 32, "view": "front_flat", "groups": [{"group_id": "g1"}],
        "detector_manifest_sha256": "e7" * 32, "geometry_variant": variant,
    }
    path = write_receipt(tmp_path, base)
    assert len(path.name.encode()) <= 255
    assert path.name.startswith("7c" * 32 + "_front_flat_staged_visual_triage.geometry.v1+")
    assert json.loads(path.read_text())["geometry_variant"] == variant   # full variant kept inside
    assert write_receipt(tmp_path, base) == path                         # stable name, rerun-safe
    other = write_receipt(tmp_path, {**base, "geometry_variant": variant + "x", "groups": [{"group_id": "g2"}]})
    assert other != path and len(other.name.encode()) <= 255
    short = write_receipt(tmp_path, {**base, "geometry_variant": "edgesnap_clip24"})
    assert "+edgesnap_clip24_" in short.name                             # short names unchanged
    modelled = write_receipt(tmp_path, {**base, "model_artifact_sha256": "ab" * 32, "groups": [{"group_id": "g3"}]})
    assert len(modelled.name.encode()) <= 255 and modelled != path       # model hash also fits
