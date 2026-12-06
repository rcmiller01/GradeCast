"""Spine side from the v2 text-orientation gate (SPINE_SIDE_FROM_GATE), back_flat only."""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image

from app.harness.agents import RFDETRDetectorAgent
from app.models.premium import ViewSlot
from app.services import harness_pipeline as hp
from app.services import spine_side_gate
from app.services.harness_pipeline import HarnessPipelineService

QUAD = np.float32([[100, 100], [900, 100], [900, 1100], [100, 1100]])
LEFT_SPINE = [110, 300, 40, 400]     # inside a left-edge band of the cover
RIGHT_SPINE = [850, 300, 40, 400]    # inside today's right-edge band


def _service(monkeypatch, tmp_path, boxes, flag):
    monkeypatch.setenv("PREMIUM_STAGED_TRIAGE_MODE", "active")
    monkeypatch.setenv("PREMIUM_STAGED_TRIAGE_LEDGER_DIR", str(tmp_path))
    monkeypatch.setenv("PREMIUM_STAGED_TRIAGE_REGION_POLICY", "seed")
    monkeypatch.setenv("PREMIUM_LOCKED_COVER_STAGES", "true")
    if flag is None:
        monkeypatch.delenv(spine_side_gate.SPINE_SIDE_FROM_GATE_ENV, raising=False)
    else:
        monkeypatch.setenv(spine_side_gate.SPINE_SIDE_FROM_GATE_ENV, flag)
    service = HarnessPipelineService()
    detector = RFDETRDetectorAgent(model_path="unused.pth", target_class_name="spine_stress",
                                   target_class_id=6, model_id="spine_probe", confidence_threshold=.9)

    async def detect_raw(_image, view):
        return [{"detection_id": f"s{i}", "bbox": list(b), "confidence": .6,
                 "class_name": "spine_stress", "view": view.value} for i, b in enumerate(boxes)]

    monkeypatch.setattr(detector, "detect_raw", detect_raw)
    monkeypatch.setattr(service, "_locked_flat_cover_quad", lambda slot, image: QUAD)
    service._proposal_detectors = {"rfdetr"}
    service._rfdetr_detectors = [detector]
    receipts = []
    monkeypatch.setattr(hp, "write_staged_triage_receipt", lambda _d, r: receipts.append(r))
    return service, receipts


def _kept(selected):
    return sorted(tuple(d["bbox"]) for d in selected)


@pytest.mark.asyncio
async def test_flag_off_keeps_todays_right_side_and_writes_no_new_fields(monkeypatch, tmp_path):
    service, receipts = _service(monkeypatch, tmp_path, [LEFT_SPINE, RIGHT_SPINE], None)
    calls = []
    monkeypatch.setattr(spine_side_gate, "read_gate", lambda image: calls.append(1))
    assert service._spine_side_from_gate is False
    selected, _ = await service._detect_view(Image.new("RGB", (1000, 1200), "white"), ViewSlot.BACK_FLAT)
    assert _kept(selected) == [tuple(RIGHT_SPINE)]
    assert calls == []
    assert not any(k.startswith("spine_side") for k in receipts[-1])


@pytest.mark.asyncio
@pytest.mark.parametrize("decision,expected,source", [
    ("rotated_180", LEFT_SPINE, "gate"),
    ("upright", RIGHT_SPINE, "default"),
    ("abstain", RIGHT_SPINE, "default"),
])
async def test_gate_outcome_picks_the_spine_side(monkeypatch, tmp_path, decision, expected, source):
    service, receipts = _service(monkeypatch, tmp_path, [LEFT_SPINE, RIGHT_SPINE], "true")
    read = {"decision": decision, "e0": 0, "e180": 0, "v0": 0, "v180": 0, "total": 0, "margin": 0.0}
    monkeypatch.setattr(spine_side_gate, "read_gate", lambda image: read)
    selected, _ = await service._detect_view(Image.new("RGB", (1000, 1200), "white"), ViewSlot.BACK_FLAT)
    assert _kept(selected) == [tuple(expected)]
    receipt = receipts[-1]
    assert receipt["spine_side_source"] == source
    assert receipt["spine_side"] == ("left" if decision == "rotated_180" else "right")
    assert receipt["spine_side_gate"]["decision"] == decision


@pytest.mark.asyncio
async def test_gate_never_runs_on_other_views(monkeypatch, tmp_path):
    service, receipts = _service(monkeypatch, tmp_path, [[110, 300, 40, 400]], "true")
    calls = []
    monkeypatch.setattr(spine_side_gate, "read_gate", lambda image: calls.append(1))
    await service._detect_view(Image.new("RGB", (1000, 1200), "white"), ViewSlot.FRONT_FLAT)
    assert calls == []
    assert not any(k.startswith("spine_side") for k in receipts[-1])
