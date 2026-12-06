from __future__ import annotations

import numpy as np
import pytest
from PIL import Image

from app.services.heuristics_engine import (
    BaseAnalyzer,
    CV2_AVAILABLE,
    CreaseBendAnalyzer,
    HeuristicDecision,
    HeuristicResult,
    HeuristicsEngine,
    cv2,
)


class AlwaysAcceptAnalyzer(BaseAnalyzer):
    name = "always_accept"

    def analyze(self, crop, mask, yolo_confidence, bbox_normalized_xyxy=None):
        return HeuristicResult(
            decision=HeuristicDecision.ACCEPT,
            class_match_score=0.95,
            severity_signal=0.80,
            features={"synthetic": 1.0},
            reason="strong synthetic match",
            analyzer_name=self.name,
        )


def test_grade_cap_classes_do_not_heuristic_accept_without_vlm_or_human_confirmation():
    engine = HeuristicsEngine()
    engine._analyzers["missing_piece"] = AlwaysAcceptAnalyzer()

    result = engine.analyze(
        crop=Image.new("RGB", (64, 64), "white"),
        defect_class="missing_piece",
        yolo_confidence=0.95,
    )

    assert result.decision == HeuristicDecision.ESCALATE
    assert result.class_match_score == 0.95
    assert "grade-cap class requires VLM or human confirmation" in result.reason


def test_non_cap_classes_can_still_heuristic_accept():
    engine = HeuristicsEngine()
    engine._analyzers["corner_wear"] = AlwaysAcceptAnalyzer()

    result = engine.analyze(
        crop=Image.new("RGB", (64, 64), "white"),
        defect_class="corner_wear",
        yolo_confidence=0.95,
    )

    assert result.decision == HeuristicDecision.ACCEPT


@pytest.mark.skipif(not CV2_AVAILABLE, reason="requires OpenCV")
def test_crease_bend_flat_hough_segments_match_nested_output(monkeypatch):
    crop = Image.fromarray(np.zeros((96, 96), dtype=np.uint8))
    bbox = [0.70, 0.10, 0.90, 0.90]
    nested_segments = np.array(
        [[[8, 8, 88, 8]], [[8, 16, 88, 16]]],
        dtype=np.int32,
    )

    monkeypatch.setattr(cv2, "HoughLinesP", lambda *args, **kwargs: nested_segments)
    nested_result = CreaseBendAnalyzer().analyze(crop, None, 0.9, bbox)

    monkeypatch.setattr(
        cv2,
        "HoughLinesP",
        lambda *args, **kwargs: nested_segments.reshape(-1, 4),
    )
    flat_result = CreaseBendAnalyzer().analyze(crop, None, 0.9, bbox)

    assert flat_result.decision == nested_result.decision
    assert flat_result.class_match_score == nested_result.class_match_score
    assert flat_result.severity_signal == nested_result.severity_signal
    assert flat_result.features == nested_result.features
    assert flat_result.reason == nested_result.reason
