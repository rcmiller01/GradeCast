"""Current trust-policy regression tests.

The old dual-run comparison suite targeted retired harness classes. These
tests keep the useful intent: representative detections should route through
the current trust engine predictably, especially around detector-only fallback,
reference corroboration, VLM refutation, and adjacent-class consensus.
"""

import pytest

from app.services.trust_engine import (
    ReasonCode,
    TrustAssigner,
    TrustTier,
    compute_class_consensus,
)


def _det(**overrides):
    detection = {
        "id": "det-1",
        "class_name": "spine_stress",
        "confidence": 0.62,
        "yolo_confidence": 0.62,
        "consensus_count": 1,
        "consensus_sources": ["yolo"],
        "bbox": [100.0, 100.0, 20.0, 80.0],
    }
    detection.update(overrides)
    return detection


def _reason_values(record):
    return {reason.value for reason in record.reason_codes}


def test_confident_detector_only_detection_is_reviewable():
    record = TrustAssigner().assign(_det(confidence=0.62, yolo_confidence=0.62))

    assert record.trust_tier == TrustTier.MARGINAL
    assert record.accepted is True
    assert ReasonCode.YOLO_ONLY.value in _reason_values(record)
    assert ReasonCode.EXISTENCE_GATE_FAILED.value not in _reason_values(record)


def test_low_confidence_detector_only_detection_fails_existence_gate():
    record = TrustAssigner().assign(_det(confidence=0.42, yolo_confidence=0.42))

    assert record.trust_tier == TrustTier.UNTRUSTED
    assert record.accepted is False
    assert {
        ReasonCode.EXISTENCE_GATE_FAILED.value,
        ReasonCode.CONFIDENCE_LOW.value,
    } <= _reason_values(record)


def test_reference_evidence_lifts_trust_without_changing_grading_consensus():
    record = TrustAssigner().assign(
        _det(
            clean_diff_evidence={"source": "clean_reference_delta"},
            matched_diff_iou=0.72,
        )
    )

    assert record.metrics.stage_count == 1
    assert record.trust_tier == TrustTier.CONFIRMED
    assert {
        ReasonCode.CROSS_STAGE_CONFIRMED.value,
        ReasonCode.DIFF_CONFIRMED.value,
    } <= _reason_values(record)


def test_vlm_refutation_hard_rejects_detector_proposal():
    record = TrustAssigner().assign(
        _det(
            confidence=0.55,
            yolo_confidence=0.55,
            consensus_count=2,
            consensus_sources=["yolo", "vlm"],
            vlm_rejected=True,
            vlm_confidence_adjustment=-0.40,
        )
    )

    assert record.trust_tier == TrustTier.UNTRUSTED
    assert record.accepted is False
    assert ReasonCode.VLM_REFUTED.value in _reason_values(record)


def test_adjacent_class_correction_gets_partial_consensus_credit():
    adjacent = compute_class_consensus(
        _det(class_name="crease_bend", vlm_class="spine_stress")
    )
    unrelated = compute_class_consensus(
        _det(class_name="crease_bend", vlm_class="stain")
    )

    assert adjacent == pytest.approx(0.75)
    assert unrelated == pytest.approx(0.0)
