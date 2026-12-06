"""Tests for current harness contracts and lane-runtime helpers."""

from app.harness import (
    BaseFamilyLane,
    ChallengerOutput,
    CropBundle,
    CropService,
    DecisionRecord,
    DetectorOutput,
    ExistenceGateResult,
    FamilyResult,
    SeverityOutput,
    TrustTier,
)
from app.harness.contracts import TrustTier as ContractTrustTier
from app.harness.lanes import FamilyLaneRuntime, family_bucket_for_class
from app.harness.schemas.enums import FamilyBucket


def _runtime() -> FamilyLaneRuntime:
    runtime = FamilyLaneRuntime(CropService())
    runtime._vlm_selection_strategy = "diverse_by_class"
    runtime._grade_cap_reserved_judge_calls = 0
    return runtime


def _detection(detection_id: str, class_name: str, confidence: float) -> dict:
    return {
        "detection_id": detection_id,
        "class_name": class_name,
        "class_id": 0,
        "confidence": confidence,
        "bbox": [10.0, 20.0, 40.0, 50.0],
        "crop_key": f"crop-{detection_id}",
    }


def test_harness_package_exports_current_contracts():
    assert TrustTier is ContractTrustTier
    assert DetectorOutput.__name__ == "DetectorOutput"
    assert ChallengerOutput.__name__ == "ChallengerOutput"
    assert SeverityOutput.__name__ == "SeverityDetectorOutput"
    assert CropBundle.__name__ == "CropBundle"
    assert DecisionRecord.__name__ == "DecisionRecord"
    assert ExistenceGateResult.__name__ == "ExistenceGateResult"
    assert FamilyResult.__name__ == "FamilyResult"
    assert BaseFamilyLane.__name__ == "BaseFamilyLane"
    assert CropService.__name__ == "CropService"


def test_family_bucket_for_class_maps_canonical_and_expanded_classes():
    assert family_bucket_for_class("spine_stress") == FamilyBucket.SPINE_DEFECTS
    assert family_bucket_for_class("missing_piece") == FamilyBucket.TEAR_CHIP_LOSS
    assert family_bucket_for_class("water_damage") == FamilyBucket.STAIN_DISCOLORATION
    assert family_bucket_for_class("color_fading") == FamilyBucket.COLOR_PRINTING_DEFECTS
    assert family_bucket_for_class("unknown_new_class") == FamilyBucket.GENERIC


def test_select_judge_ids_diverse_by_class_prefers_class_heads(monkeypatch):
    monkeypatch.delenv("PREMIUM_VLM_JUDGE_CONF_THRESHOLDS", raising=False)
    monkeypatch.delenv("PREMIUM_VLM_JUDGE_MIN_CONFIDENCE", raising=False)
    runtime = _runtime()
    detections = [
        _detection("a1", "tear_chip", 0.95),
        _detection("a2", "tear_chip", 0.94),
        _detection("b1", "stain", 0.80),
        _detection("c1", "spine_stress", 0.70),
    ]

    selected = runtime._select_judge_ids(detections, max_calls=2)

    assert selected == {"a2", "c1"}


def test_select_judge_ids_confidence_strategy_honors_cap(monkeypatch):
    monkeypatch.delenv("PREMIUM_VLM_JUDGE_CONF_THRESHOLDS", raising=False)
    monkeypatch.delenv("PREMIUM_VLM_JUDGE_MIN_CONFIDENCE", raising=False)
    runtime = _runtime()
    runtime._vlm_selection_strategy = "highest_confidence"
    detections = [
        _detection("a1", "tear_chip", 0.95),
        _detection("a2", "tear_chip", 0.94),
        _detection("b1", "stain", 0.80),
    ]

    selected = runtime._select_judge_ids(detections, max_calls=2)

    assert selected == {"a1", "a2"}


def test_select_judge_ids_honors_family_confidence_floors(monkeypatch):
    monkeypatch.setenv(
        "PREMIUM_VLM_JUDGE_CONF_THRESHOLDS",
        "water_damage=0.80,tear_chip=0.40",
    )
    monkeypatch.delenv("PREMIUM_VLM_JUDGE_MIN_CONFIDENCE", raising=False)
    runtime = _runtime()
    detections = [
        _detection("water-low", "water_damage", 0.76),
        _detection("water-high", "water_damage", 0.82),
        _detection("tear-low", "tear_chip", 0.35),
        _detection("tear-high", "tear_chip", 0.45),
        _detection("spine", "spine_stress", 0.12),
    ]

    selected = runtime._select_judge_ids(detections)

    assert selected == {"water-high", "tear-high", "spine"}
    assert detections[0]["vlm_judge_skipped_by_confidence_floor"] is True
    assert detections[0]["vlm_judge_confidence_floor"] == 0.80
    assert detections[2]["vlm_judge_skipped_by_confidence_floor"] is True


def test_select_judge_ids_applies_family_floors_before_global_cap(monkeypatch):
    monkeypatch.setenv(
        "PREMIUM_VLM_JUDGE_CONF_THRESHOLDS",
        "water_damage=0.80,tear_chip=0.40",
    )
    runtime = _runtime()
    detections = [
        _detection("water-low", "water_damage", 0.76),
        _detection("water-high", "water_damage", 0.82),
        _detection("tear-high", "tear_chip", 0.45),
        _detection("spine", "spine_stress", 0.90),
    ]

    selected = runtime._select_judge_ids(detections, max_calls=2)

    assert selected == {"tear-high", "water-high"}
    assert detections[0]["vlm_judge_skipped_by_confidence_floor"] is True


def test_normalize_judge_response_accepts_boolean_confirmed_and_card_severity():
    runtime = _runtime()
    judge = runtime._normalize_judge_response(
        {
            "confirmed": True,
            "canonical_class": "same",
            "severity_label": "severe",
            "visual_evidence": "visible paper loss",
        },
        _detection("det-1", "tear_chip", 0.72),
        family_card=None,
        latency_ms=12.5,
    )

    assert judge["verdict"] == "confirm"
    assert judge["adjusted_confidence"] == 0.72
    assert judge["adjusted_severity"] == 3
    assert judge["confirmed"] is True
    assert "visible paper loss" in judge["reason"]


def test_normalize_judge_response_rolls_detail_fields_into_reason():
    runtime = _runtime()
    judge = runtime._normalize_judge_response(
        {
            "verdict": "confirm",
            "adjusted_confidence": 0.72,
            "reason": "Paper loss at the corner.",
            "visual_evidence": "jagged exposed fibers",
            "review_reasons": ["box-covers-two-nicks"],
            "box_fit": "needs_split",
            "box_edit_reason": "box covers two separate nicks",
        },
        _detection("det-1", "corner_wear", 0.72),
        family_card=None,
        latency_ms=12.5,
    )

    assert "jagged exposed fibers" in judge["reason"]
    assert "box-covers-two-nicks" in judge["reason"]
    assert "box_fit=needs_split" in judge["reason"]
    assert "box covers two separate nicks" in judge["reason"]


def test_normalize_judge_response_preserves_uncertain_verdict():
    runtime = _runtime()
    judge = runtime._normalize_judge_response(
        {
            "verdict": "review",
            "adjusted_confidence": 0.64,
            "reason": "Needs manual review.",
        },
        _detection("det-1", "tear_chip", 0.72),
        family_card=None,
        latency_ms=12.5,
    )

    assert judge["verdict"] == "uncertain"
    assert judge["confirmed"] is False
    assert judge["reason"] == "Needs manual review."


def test_normalize_judge_response_treats_unknown_verdict_as_uncertain():
    runtime = _runtime()
    judge = runtime._normalize_judge_response(
        {
            "verdict": "maybe",
            "confidence": 0.64,
            "reason": "The model did not choose a supported verdict.",
        },
        _detection("det-1", "water_damage", 0.72),
        family_card=None,
        latency_ms=12.5,
    )

    assert judge["verdict"] == "uncertain"
    assert judge["confirmed"] is False
    assert judge["reason"] == "The model did not choose a supported verdict."


def test_validated_corrected_class_rejects_same_and_noncanonical_values():
    runtime = _runtime()

    assert runtime._validated_corrected_class("same", "tear_chip") is None
    assert runtime._validated_corrected_class("not_a_real_class", "tear_chip") is None
    assert runtime._validated_corrected_class("missing_piece", "tear_chip") == "missing_piece"
