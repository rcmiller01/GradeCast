"""The hosted detection service (alpha plan M3, item 3.4; decision D7, "Subscription endpoint").

A self-hosted copy sends each photo to the service with its subscription key and gets back the raw
proposals the RF-DETR models make, already held to the service's own per-family floors, so the floors
and the models stay private. Each key has an optional monthly allowance of photos; every photo detected
is counted against its key and month.

- POST /v1/detect (multipart `image` and `view`, `Authorization: Bearer <key>`): the predictions.
- GET /v1/usage: the key's count for this month and its allowance.
- GET /health: up, and how many models are loaded. No key needed; it names no model.

Keys are stored only as their SHA-256 (`scripts/detector_keys.py` issues them and shows each once); a key
is never logged or returned.
"""
import importlib.util
import io
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.services import detector_service as ds

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


class Detector:
    """Stands in for one RF-DETR agent: its raw predictions for any image."""

    def __init__(self, model_id, rows, fail=False):
        self._model_id, self.rows, self.fail, self.calls = model_id, rows, fail, []

    async def detect_raw(self, image, view):
        self.calls.append((image.size, view.value))
        if self.fail:
            raise RuntimeError("model failed")
        return [dict(row) for row in self.rows]


def row(name, confidence):
    return {"detection_id": f"{name}-{confidence}", "bbox": [1.0, 2.0, 3.0, 4.0], "confidence": confidence,
            "class_name": name, "class_id": 0, "source": "rfdetr", "view": "front_flat"}


def photo(size=(40, 60)):
    buffer = io.BytesIO()
    Image.new("RGB", size, (180, 170, 160)).save(buffer, format="JPEG")
    return buffer.getvalue()


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.delenv("PREMIUM_REGION_SCORE_FLOORS", raising=False)
    keys = ds.KeyStore(tmp_path / "keys.json")
    tear = Detector("tear_chip:ck1000", [row("tear_chip", 0.04), row("tear_chip", 0.30)])
    stain = Detector("stain:v1", [row("stain", 0.01)])
    floors = {"tear_chip": 0.05}                                          # the service's own, private
    app = ds.create_app(detectors=[tear, stain], models=[{"model_id": "tear_chip:ck1000", "sha256": "ab" * 32},
                                                         {"model_id": "stain:v1", "sha256": "cd" * 32}],
                        keys=keys, meter=ds.Meter(tmp_path / "usage.sqlite3"), floors=floors, floor_set="hosted")
    return TestClient(app), keys, tear


def detect(client, key, view="front_flat", image=None):
    return client.post("/v1/detect", headers={"Authorization": f"Bearer {key}"},
                       files={"image": ("view.jpg", image if image is not None else photo(), "image/jpeg")},
                       data={"view": view})


def test_a_known_key_gets_the_raw_predictions_held_to_the_services_floors(service):
    client, keys, tear = service
    key = keys.issue("Sam")
    answer = detect(client, key)
    assert answer.status_code == 200
    body = answer.json()
    assert body["schema"] == "gradecast_detect_v1" and body["floor_set"] == "hosted"
    kept = [(r["class_name"], r["confidence"], r["model_id"]) for r in body["predictions"]]
    assert kept == [("tear_chip", 0.30, "tear_chip:ck1000"), ("stain", 0.01, "stain:v1")]   # 0.04 < tear's 0.05
    assert all(r["model_sha256"] in ("ab" * 32, "cd" * 32) for r in body["predictions"])
    assert tear.calls == [((40, 60), "front_flat")]
    assert "floors" not in json.dumps(body)                                # the values stay on the service


@pytest.mark.parametrize("header", [None, "Bearer gcd_unknown", "Basic abc"])
def test_no_key_or_an_unknown_key_is_refused(service, header):
    client, _keys, tear = service
    headers = {"Authorization": header} if header else {}
    answer = client.post("/v1/detect", headers=headers, files={"image": ("v.jpg", photo(), "image/jpeg")},
                         data={"view": "front_flat"})
    assert answer.status_code == 401 and tear.calls == []


def test_a_revoked_key_is_refused(service):
    client, keys, _tear = service
    key = keys.issue("Sam")
    keys.revoke(keys.list()[0]["id"])
    assert detect(client, key).status_code == 401


def test_each_photo_is_counted_and_the_monthly_allowance_is_kept(service):
    client, keys, tear = service
    key = keys.issue("Sam", monthly_images=2)
    assert detect(client, key).status_code == 200 and detect(client, key).status_code == 200
    third = detect(client, key)
    assert third.status_code == 429 and "allowance" in third.json()["message"]
    assert len(tear.calls) == 2                                            # refused before any model ran
    usage = client.get("/v1/usage", headers={"Authorization": f"Bearer {key}"}).json()
    assert usage["images"] == 2 and usage["monthly_images"] == 2 and len(usage["month"]) == 7


def test_a_photo_the_models_failed_on_is_not_counted(tmp_path):
    keys = ds.KeyStore(tmp_path / "keys.json")
    meter = ds.Meter(tmp_path / "usage.sqlite3")
    client = TestClient(ds.create_app(detectors=[Detector("x", [], fail=True)], models=[], keys=keys, meter=meter))
    key = keys.issue("Sam")
    assert detect(client, key).status_code == 502
    assert client.get("/v1/usage", headers={"Authorization": f"Bearer {key}"}).json()["images"] == 0


@pytest.mark.parametrize("view,image,status", [("sideways", None, 400), ("front_flat", b"not a photo", 400)])
def test_a_bad_view_or_image_is_refused_and_not_counted(service, view, image, status):
    client, keys, tear = service
    key = keys.issue("Sam")
    assert detect(client, key, view=view, image=image).status_code == status
    assert tear.calls == []
    assert client.get("/v1/usage", headers={"Authorization": f"Bearer {key}"}).json()["images"] == 0


def test_health_needs_no_key_and_names_no_model(service):
    client, _keys, _tear = service
    body = client.get("/health").json()
    assert body == {"ok": True, "models": 2}


def test_keys_are_stored_only_as_hashes_and_never_returned(service, tmp_path, caplog):
    client, keys, _tear = service
    key = keys.issue("Sam", monthly_images=100)
    stored = (tmp_path / "keys.json").read_text()
    assert key not in stored and key.startswith("gcd_")
    listed = keys.list()
    assert listed[0]["label"] == "Sam" and listed[0]["monthly_images"] == 100 and key not in json.dumps(listed)
    answer = detect(client, key)
    assert key not in answer.text and key not in caplog.text


def test_the_service_reads_its_floor_set_from_the_floors_file(tmp_path, monkeypatch):
    config = tmp_path / "floors.json"
    config.write_text(json.dumps({"sets": {"hosted": {"floors": {"tear_chip": 0.05, "spine_issue": 0.1}}}}))
    monkeypatch.setenv("PREMIUM_REGION_SCORE_FLOORS", "hosted")
    name, floors = ds.service_floors(config)
    assert name == "hosted" and floors == {"tear_chip": 0.05, "spine_issue": 0.1}
    assert ds.keep(row("spine_stress", 0.05), floors) is False                 # spine_stress folds to spine_issue
    assert ds.keep(row("stain", 0.001), floors) is True                         # a family with no floor is kept


def script(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_key_command_issues_lists_and_revokes(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DETECTOR_KEYS_FILE", str(tmp_path / "keys.json"))
    cli = script("detector_keys")
    assert cli.main(["issue", "--label", "Sam", "--monthly-images", "300"]) == 0
    out = capsys.readouterr().out
    key = next(word for word in out.split() if word.startswith("gcd_"))
    assert "shown once" in out
    assert cli.main(["list"]) == 0
    listed = capsys.readouterr().out
    assert "Sam" in listed and "300" in listed and key not in listed
    key_id = listed.split()[0]
    assert cli.main(["revoke", key_id]) == 0
    assert ds.KeyStore(tmp_path / "keys.json").check(key) is None
