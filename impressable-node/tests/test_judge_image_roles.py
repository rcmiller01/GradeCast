"""Exercise the staged path down to the encoded HTTP body. Never contact a model."""
import base64
import hashlib
import io
import json

import cv2
import httpx
import numpy as np
import pytest
from PIL import Image

from app.harness import agents, lanes
from app.harness.agents import RFDETRDetectorAgent
from app.models.premium import ViewSlot
from app.services import harness_pipeline as hp
from tests.test_locked_regions import row, textured


@pytest.fixture
def requests_seen(monkeypatch, tmp_path):
    packets = []

    def record(request):
        payload = json.loads(request.content)
        parts = payload["messages"][-1]["content"]
        images = [base64.b64decode(p["image_url"]["url"].split(",")[1])
                  for p in parts if p["type"] == "image_url"]
        packets.append({
            "sizes": [Image.open(io.BytesIO(raw)).size for raw in images],
            "hashes": [hashlib.sha256(raw).hexdigest() for raw in images],
            "bytes": sum(map(len, images)),
            "prompt": " ".join(p["text"] for p in parts if p["type"] == "text"),
        })
        answer = json.dumps({
            "verdict": "confirm", "adjusted_confidence": .91, "adjusted_severity": 2,
            "reason": "synthetic fixture", "visual_evidence": "torn paper",
        })
        return httpx.Response(200, json={"choices": [{"message": {"content": answer}}]})

    client = httpx.AsyncClient
    monkeypatch.setattr(agents.httpx, "AsyncClient", lambda *a, **kw: client(
        transport=httpx.MockTransport(record),
    ))
    for key, value in {
        "STAGED_TRIAGE_MODE": "active", "STAGED_TRIAGE_REGION_POLICY": "seed",
        "STAGED_JUDGE_IMAGES": "paired",
        "STAGED_TRIAGE_LEDGER_DIR": str(tmp_path), "FAMILY_PACKET_PRUNING": "off",
        "JUDGE_SINGLE_CALL": "true", "JUDGE_DESCRIBER_CONTEXT": "true",
        "JUDGE_LOCKED_RULES": "true", "VLM_PROVIDER": "openrouter",
        "QWEN_CODEX_JUDGE_FLOW": "on", "QWEN_CODEX_SINGLE_PRIMARY_PASS": "true",
        "JUDGE_MODEL": "google/gemini-3.8-flash", "DESCRIBE_MODEL": "google/gemini-3.8-flash",
        "PIPELINE_PROFILE": "qwen235b_sonnet_guarded", "PROPOSAL_DETECTORS": "rfdetr",
        "LOCKED_COVER_STAGES": "true", "CROSS_VIEW_ANCHOR": "true",
        "JUDGE_CRITIC_MODE": "observe",
    }.items():
        monkeypatch.setenv("PREMIUM_" + key, value)
    monkeypatch.setattr(lanes.app_settings, "PREMIUM_VLM_PROVIDER", "openrouter")
    monkeypatch.setattr(lanes.app_settings, "OPENROUTER_API_KEY", "fixture")
    return packets


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["local", "paired"])
async def test_live_ledger_identifies_policy_before_a_shadow_comparison(monkeypatch, requests_seen, policy):
    monkeypatch.setenv("PREMIUM_STAGED_JUDGE_IMAGES", policy)
    records = []
    monkeypatch.setattr(hp, "write_staged_triage_receipt", lambda folder, row: records.append(row))
    await staged(monkeypatch, ViewSlot.FRONT_FLAT, True, False)
    row, = records
    assert row["judge_images"] == policy
    assert len(row["cross_view_anchor"]["angled_to_flat"]) == 3
    assert not requests_seen


async def staged(monkeypatch, slot, angle, corner):
    service = hp.HarnessPipelineService()
    img = textured()
    family = "corner_wear" if corner else "tear_chip"
    fake = RFDETRDetectorAgent(
        model_path="unused.pth", target_class_name=family, target_class_id=3,
        model_id="fixture", confidence_threshold=.9,
    )

    async def detect(_image, view):
        is_angle = view == ViewSlot.FRONT_ANGLED
        bbox = [275, 285, 40, 40] if is_angle else [300, 300, 40, 40]
        if corner:
            bbox = [100, 100, 40, 40]
        return [{
            **row("a1" if is_angle else "f1", bbox, .93 if is_angle else .96, family),
            "view": view.value, "model_id": "fixture", "class_id": 3, "source": "rfdetr",
        }]

    monkeypatch.setattr(fake, "detect_raw", detect)
    if corner:
        quad = np.float32([[100, 100], [800, 100], [800, 600], [100, 600]])
        monkeypatch.setattr(service, "_locked_flat_cover_quad", lambda *_: quad)
    service._proposal_detectors = {"rfdetr"}
    service._rfdetr_detectors = [fake]
    shift = np.float64([[1, 0, 25], [0, 1, 15], [0, 0, 1]])
    other = cv2.warpPerspective(img, np.linalg.inv(shift), (900, 700))
    pending = {"front_flat": {
        "angled_slot": ViewSlot.FRONT_ANGLED, "angled_image": Image.fromarray(other),
    }} if angle else {}
    token = hp._CROSS_VIEW_CONTEXT.set({"pending": pending, "anchored": set(), "registrations": {}})
    try:
        selected, _ = await service._detect_view(Image.fromarray(img), slot)
    finally:
        hp._CROSS_VIEW_CONTEXT.reset(token)
    (detection,) = selected
    if corner:
        assert detection["staged_routing_reason"] == "locked_corner_fusion"
    crop = service._crop_service.get(detection["crop_key"])
    return service, detection, crop


@pytest.mark.parametrize("slot, angle, corner", [
    (ViewSlot.FRONT_FLAT, False, False), (ViewSlot.FRONT_FLAT, True, False),
    (ViewSlot.BACK_FLAT, False, True), (ViewSlot.CENTERFOLD, False, False),
])
@pytest.mark.asyncio
async def test_staged_judge_receives_real_sheets_and_one_vote(
    monkeypatch, requests_seen, slot, angle, corner,
):
    service, detection, crop = await staged(monkeypatch, slot, angle, corner)
    result = await service._lane_runtime._judge_detection_qwen_codex(
        detection, crop, None, view_slot=slot,
    )
    (packet,) = requests_seen
    assert packet["sizes"][:2] == [(768, 512), (768, 416)]
    assert len(packet["hashes"]) == len(set(packet["hashes"])) == 2 + angle
    assert "Image 1 is the context-first sheet" in packet["prompt"]
    assert "Image 2 is the zoom/enhanced sheet" in packet["prompt"]
    assert ("Image 3 is the same area" in packet["prompt"]) is angle
    assert detection["vlm_packet_sha256_context"] != detection["vlm_packet_sha256_zoom"]
    assert result["judge_call_count"] == 1
    assert result["single_primary_verdict"] == "confirm"
    assert result["final_judge_source"] == "single_primary"
    assert not result.get("zoom_verdict")
    assert not result.get("zoom_visual_evidence")
    assert result["visual_packet_ids"]["context"] != result["visual_packet_ids"]["zoom"]
    assert bool(result["visual_packet_ids"].get("angled")) is angle


@pytest.mark.parametrize("failure", ["absent", "missing", "reused", "copied", "base"])
@pytest.mark.asyncio
async def test_only_known_distinct_sheets_are_advertised(monkeypatch, requests_seen, failure):
    slot = ViewSlot.FRONT_FLAT
    service, detection, crop = await staged(monkeypatch, slot, True, False)
    store = service._crop_service
    service._attach_qwen_codex_reviewer_sheets(detection, Image.fromarray(textured()), slot, crop)
    context = store.get(detection["judge_context_crop_key"])
    if failure == "absent":
        del detection["judge_context_crop_key"]
    elif failure == "missing":
        detection["judge_zoom_crop_key"] = "expired"
    elif failure == "reused":
        detection["judge_zoom_crop_key"] = context.key
    elif failure == "base":
        detection["judge_zoom_crop_key"] = crop.key
    else:
        duplicate = store.register_image(
            context.image.copy(), slot, image_width=900, image_height=700,
            crop_xyxy=crop.crop_xyxy,
        )
        detection["judge_zoom_crop_key"] = duplicate.key
    result = await service._lane_runtime._judge_detection_qwen_codex(
        detection, crop, None, view_slot=slot,
    )
    (packet,) = requests_seen
    assert len(packet["hashes"]) == len(set(packet["hashes"])) == 2
    assert packet["sizes"][0] == crop.image.size
    assert "Image 1 is a local crop" in packet["prompt"]
    assert "Image 2 is the same area" in packet["prompt"]
    assert "Image 3" not in packet["prompt"]
    assert "sheet" not in packet["prompt"] and "both images" not in packet["prompt"]
    assert set(result["visual_packet_ids"]) == {"local", "angled"}
    assert result["final_judge_source"] == "single_primary"
    assert not result.get("zoom_verdict")


@pytest.mark.asyncio
@pytest.mark.parametrize("angle", [False, True])
async def test_local_policy_does_not_build_or_advertise_sheets(monkeypatch, requests_seen, angle):
    monkeypatch.setenv("PREMIUM_STAGED_JUDGE_IMAGES", "local")
    service, detection, crop = await staged(monkeypatch, ViewSlot.FRONT_FLAT, angle, False)
    assert "judge_context_crop_key" not in detection
    assert "judge_zoom_crop_key" not in detection
    result = await service._lane_runtime._judge_detection_qwen_codex(
        detection, crop, None, view_slot=ViewSlot.FRONT_FLAT,
    )
    (packet,) = requests_seen
    assert len(packet["hashes"]) == 1 + angle
    assert "Image 1 is a local crop" in packet["prompt"]
    assert ("Image 2" in packet["prompt"]) is angle
    assert result["judge_call_count"] == 1 and not result["edge_consensus_met"]
    assert set(result["visual_packet_ids"]) == ({"local", "angled"} if angle else {"local"})


def test_unknown_staged_image_policy_is_refused(monkeypatch):
    monkeypatch.setenv("PREMIUM_STAGED_JUDGE_IMAGES", "typo")
    with pytest.raises(ValueError, match="STAGED_JUDGE_IMAGES"):
        hp.HarnessPipelineService()
