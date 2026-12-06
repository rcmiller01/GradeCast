"""Where proposals come from (alpha plan M3, item 3.4; decision D7, "Subscription endpoint").

"Detector boundary: detection as its own service behind an endpoint, with subscription keys and metering;
a remote-detector option in the worker; a no-detector mode; the written model folder format with a sample;
neutral default floors ... Done when: a fresh self-hosted copy runs with no model, with a home-trained
model, or against your endpoint."

PREMIUM_PROPOSAL_DETECTORS names the source:
- `rfdetr`: the RF-DETR models in a local model folder (the hosted service; unchanged).
- `remote`: a detection service at PREMIUM_REMOTE_DETECTOR_URL, with the subscription key in
  PREMIUM_REMOTE_DETECTOR_KEY. It returns the same raw predictions the local models give, already held to
  the service's own floors, so everything after detection is the same code. It needs staged triage
  (the path that takes raw predictions); without it the worker refuses to start.
- `none`: no detector. No model is loaded and no proposal is made; the audit is done by hand.

PREMIUM_RFDETR_MODEL_DIRS lists model folders for a home-trained model (MODELS.md); unset keeps the
hosted layout (PREMIUM_RFDETR_SPECIALIST_DIR and its unified sibling).
"""
import asyncio
import hashlib
import io
import json

import httpx
import pytest
from PIL import Image

from app.models.premium import ViewSlot
from app.services import harness_pipeline as hp

URL = "https://detect.example.org"
KEY = "gcd_" + "k" * 40


@pytest.fixture
def env(monkeypatch, tmp_path):
    for name in ("PREMIUM_PROPOSAL_DETECTORS", "PREMIUM_REMOTE_DETECTOR_URL", "PREMIUM_REMOTE_DETECTOR_KEY",
                 "PREMIUM_RFDETR_MODEL_DIRS", "PREMIUM_RFDETR_SPECIALIST_DIR", "PREMIUM_STAGED_TRIAGE_HEAD_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PREMIUM_STAGED_TRIAGE_MODE", "active")
    monkeypatch.setenv("PREMIUM_STAGED_TRIAGE_LEDGER_DIR", str(tmp_path / "ledger"))
    return monkeypatch


def detectors(env, value):
    """The settings object reads PREMIUM_PROPOSAL_DETECTORS once, at import; a worker sets it before."""
    env.setenv("PREMIUM_PROPOSAL_DETECTORS", value)
    env.setattr(hp.app_settings, "PREMIUM_PROPOSAL_DETECTORS", value, raising=False)


def model_folder(root, name="tear_chip", content=b"weights"):
    """One specialist the way MODELS.md describes it: a folder with run_manifest.json and a checkpoint."""
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "checkpoint_best_regular.pth").write_bytes(content)
    (folder / "run_manifest.json").write_text(json.dumps({
        "backend": "rfdetr", "slot": name, "version": "home1", "model_variant": "RFDETRMedium",
        "best_checkpoint_sha256": hashlib.sha256(content).hexdigest(),
        "best_metrics": {"val/mAP_50": 0.42},
    }))
    return folder


# --- the three modes -----------------------------------------------------------------------------

def test_no_detector_loads_no_model_and_makes_no_proposal(env, tmp_path):
    model_folder(tmp_path / "models")
    env.setenv("PREMIUM_RFDETR_SPECIALIST_DIR", str(tmp_path / "models"))     # even with models present
    detectors(env, "none")
    harness = hp.HarnessPipelineService()
    assert harness._rfdetr_specs == [] and harness._rfdetr_detectors == []
    assert not harness._uses_yolo_fallback()


def test_remote_detection_uses_the_endpoint_and_loads_no_local_model(env, tmp_path):
    model_folder(tmp_path / "models")
    env.setenv("PREMIUM_RFDETR_SPECIALIST_DIR", str(tmp_path / "models"))
    detectors(env, "remote")
    env.setenv("PREMIUM_REMOTE_DETECTOR_URL", URL)
    env.setenv("PREMIUM_REMOTE_DETECTOR_KEY", KEY)
    harness = hp.HarnessPipelineService()
    assert harness._rfdetr_specs == []
    [agent] = harness._rfdetr_detectors
    assert type(agent).__name__ == "RemoteDetectorAgent" and agent._model_id == "remote" and agent.url == URL
    assert not harness._uses_yolo_fallback()


@pytest.mark.parametrize("missing", ["PREMIUM_REMOTE_DETECTOR_URL", "PREMIUM_REMOTE_DETECTOR_KEY"])
def test_remote_detection_without_its_address_or_key_refuses_to_start(env, missing):
    detectors(env, "remote")
    env.setenv("PREMIUM_REMOTE_DETECTOR_URL", URL)
    env.setenv("PREMIUM_REMOTE_DETECTOR_KEY", KEY)
    env.delenv(missing)
    with pytest.raises(RuntimeError, match=missing):
        hp.HarnessPipelineService()


def test_remote_detection_needs_staged_triage(env):
    detectors(env, "remote")
    env.setenv("PREMIUM_REMOTE_DETECTOR_URL", URL)
    env.setenv("PREMIUM_REMOTE_DETECTOR_KEY", KEY)
    env.setenv("PREMIUM_STAGED_TRIAGE_MODE", "off")
    with pytest.raises(RuntimeError, match="PREMIUM_STAGED_TRIAGE_MODE"):
        hp.HarnessPipelineService()


def test_the_hosted_setting_still_loads_the_local_models(env, tmp_path):
    model_folder(tmp_path / "models")
    env.setenv("PREMIUM_RFDETR_SPECIALIST_DIR", str(tmp_path / "models"))
    detectors(env, "rfdetr")
    harness = hp.HarnessPipelineService()
    assert [spec.model_id for spec in harness._rfdetr_specs] == ["tear_chip:home1"]
    assert type(harness._rfdetr_detectors[0]).__name__ == "RFDETRDetectorAgent"


# --- a home-trained model folder -----------------------------------------------------------------

def test_model_dirs_load_a_folder_of_models_or_one_model(env, tmp_path):
    model_folder(tmp_path / "set", "tear_chip")
    model_folder(tmp_path / "set", "stain", b"other")
    single = model_folder(tmp_path / "one", "corner_wear", b"third")
    env.setenv("PREMIUM_RFDETR_MODEL_DIRS", f"{tmp_path / 'set'},{single}")
    assert sorted(spec.class_name for spec in hp._load_rfdetr_specs()) == ["corner_wear", "stain", "tear_chip"]


def test_model_dirs_take_the_place_of_the_hosted_layout(env, tmp_path):
    model_folder(tmp_path / "hosted", "tear_chip")
    model_folder(tmp_path / "home", "stain")
    env.setenv("PREMIUM_RFDETR_SPECIALIST_DIR", str(tmp_path / "hosted"))
    env.setenv("PREMIUM_RFDETR_MODEL_DIRS", str(tmp_path / "home"))
    assert [spec.class_name for spec in hp._load_rfdetr_specs()] == ["stain"]


# --- the remote client ---------------------------------------------------------------------------

def image():
    return Image.new("RGB", (64, 96), (200, 180, 160))


ROWS = [
    {"detection_id": "a", "bbox": [1.0, 2.0, 10.0, 12.0], "confidence": 0.62, "class_name": "tear_chip",
     "class_id": 3, "source": "rfdetr", "view": "front_flat", "model_id": "tear_chip:ck1000", "model_sha256": "ab" * 32},
]


def agent_with(handler):
    from app.harness.remote_detector import RemoteDetectorAgent

    return RemoteDetectorAgent(URL, KEY, transport=httpx.MockTransport(handler))


def test_the_client_sends_the_view_and_the_key_and_keeps_each_rows_model(env):
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["authorization"]
        seen["path"] = request.url.path
        seen["body"] = request.read()
        return httpx.Response(200, json={"schema": "gradecast_detect_v1", "predictions": ROWS,
                                         "models": [{"model_id": "tear_chip:ck1000", "sha256": "ab" * 32}],
                                         "floor_set": "hosted"})
    agent = agent_with(handler)
    rows = asyncio.run(agent.detect_raw(image(), ViewSlot.FRONT_FLAT))
    assert rows == ROWS
    assert seen["auth"] == f"Bearer {KEY}" and seen["path"] == "/v1/detect"
    assert b'name="view"' in seen["body"] and b"front_flat" in seen["body"] and b'name="image"' in seen["body"]
    assert hp.detector_health(agent)["outcome"] == "succeeded"


@pytest.mark.parametrize("status", [401, 429, 500])
def test_a_refused_or_failed_call_gives_no_rows_and_a_failed_health_record(env, status):
    agent = agent_with(lambda request: httpx.Response(status, json={"code": "x", "message": "no"}))
    assert asyncio.run(agent.detect_raw(image(), ViewSlot.FRONT_FLAT)) == []
    health = hp.detector_health(agent)
    assert health["outcome"] == "failed" and str(status) in health["error"]


def test_an_unreachable_service_gives_no_rows_and_never_shows_the_key(env, caplog):
    def handler(request):
        raise httpx.ConnectError("refused")
    agent = agent_with(handler)
    assert asyncio.run(agent.detect_raw(image(), ViewSlot.FRONT_FLAT)) == []
    assert hp.detector_health(agent)["outcome"] == "failed"
    assert KEY not in caplog.text and KEY not in repr(agent)


def test_the_active_path_keeps_the_model_hash_a_remote_row_carries():
    """Local detectors' rows get their spec's hash; a remote row already names its model."""
    assert hp._with_model_sha({"model_sha256": "ab" * 32}, None) == {"model_sha256": "ab" * 32}
    assert hp._with_model_sha({}, "cd" * 32) == {"model_sha256": "cd" * 32}
    assert hp._with_model_sha({}, None) == {"model_sha256": ""}


def test_the_image_goes_as_a_jpeg_the_service_can_read(env):
    got = {}

    def handler(request):
        body = request.read()
        start = body.index(b"\xff\xd8")
        got["image"] = Image.open(io.BytesIO(body[start:]))
        return httpx.Response(200, json={"schema": "gradecast_detect_v1", "predictions": [], "models": []})
    asyncio.run(agent_with(handler).detect_raw(image(), ViewSlot.BACK_FLAT))
    assert got["image"].size == (64, 96)


# --- the staged-triage receipt names the detectors (found 13 Nov in a real run) --------------------

def test_no_detector_and_remote_detection_never_share_a_receipt(env, tmp_path):
    """A copy that graded a photo with no detector, then with a detection service, wrote two different
    receipts under one name (the local model list is empty both times) and the second job failed as a
    conflict. The manifest names the service's models and floor set, and stays as it was for local ones."""
    detectors(env, "none")
    none_manifest = hp.HarnessPipelineService()._detector_manifest()
    detectors(env, "remote")
    env.setenv("PREMIUM_REMOTE_DETECTOR_URL", URL)
    env.setenv("PREMIUM_REMOTE_DETECTOR_KEY", KEY)
    harness = hp.HarnessPipelineService()
    [agent] = harness._rfdetr_detectors
    agent.last_models = [{"model_id": "tear_chip:ck1000", "sha256": "ab" * 32}]
    agent.last_floor_set = "hosted"
    remote_manifest = harness._detector_manifest()
    assert none_manifest == [] and remote_manifest != none_manifest
    assert ["remote", "tear_chip:ck1000", "ab" * 32] in remote_manifest and ["remote-floors", "hosted"] in remote_manifest


def test_the_local_manifest_is_unchanged(env, tmp_path):
    model_folder(tmp_path / "models")
    env.setenv("PREMIUM_RFDETR_SPECIALIST_DIR", str(tmp_path / "models"))
    detectors(env, "rfdetr")
    harness = hp.HarnessPipelineService()
    assert harness._detector_manifest() == [[spec.model_id, spec.sha256] for spec in harness._rfdetr_specs]


def test_the_client_remembers_which_models_answered(env):
    agent = agent_with(lambda request: httpx.Response(200, json={
        "schema": "gradecast_detect_v1", "predictions": ROWS, "floor_set": "hosted",
        "models": [{"model_id": "tear_chip:ck1000", "sha256": "ab" * 32}]}))
    asyncio.run(agent.detect_raw(image(), ViewSlot.FRONT_FLAT))
    assert agent.last_models == [{"model_id": "tear_chip:ck1000", "sha256": "ab" * 32}] and agent.last_floor_set == "hosted"
