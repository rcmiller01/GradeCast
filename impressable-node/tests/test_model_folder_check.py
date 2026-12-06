"""`scripts/check_model_folder.py` says what the worker would load from a model folder (alpha plan M3, 3.4).

MODELS.md describes the folder a home-trained model goes in. The check reads it the way the worker does
(PREMIUM_RFDETR_MODEL_DIRS) and lists each model it would use and each one it would skip, with the
reason, without loading any weights. Exit status 0 when at least one model would load, 1 when none would.
"""
import hashlib
import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_model_folder.py"


def check(folder, capsys):
    spec = importlib.util.spec_from_file_location("check_model_folder", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    status = module.main([str(folder)])
    return status, capsys.readouterr().out


def model(root, name, manifest_extra=None, checkpoint=b"weights"):
    folder = root / name
    folder.mkdir(parents=True)
    if checkpoint is not None:
        (folder / "checkpoint_best_regular.pth").write_bytes(checkpoint)
    manifest = {"backend": "rfdetr", "slot": name, "version": "home1", "model_variant": "RFDETRMedium",
                "best_metrics": {"val/mAP_50": 0.42}}
    manifest.update(manifest_extra or {})
    (folder / "run_manifest.json").write_text(json.dumps(manifest))
    return folder


def test_a_good_model_is_listed_with_its_class_and_score(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("PREMIUM_RFDETR_MIN_MAP50", raising=False)
    model(tmp_path, "tear_chip")
    status, out = check(tmp_path, capsys)
    assert status == 0 and "tear_chip:home1" in out and "0.42" in out


def test_models_that_would_be_skipped_say_why(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("PREMIUM_RFDETR_MIN_MAP50", raising=False)
    model(tmp_path, "tear_chip")
    model(tmp_path, "not_a_family")
    model(tmp_path, "stain", checkpoint=None)
    model(tmp_path, "corner_wear", {"best_metrics": {"val/mAP_50": 0.05}})
    status, out = check(tmp_path, capsys)
    assert status == 0
    assert "not_a_family" in out and "taxonomy" in out
    assert "stain" in out and "checkpoint missing" in out
    assert "corner_wear" in out and "mAP50" in out


def test_a_folder_with_no_usable_model_exits_1(tmp_path, capsys):
    status, out = check(tmp_path, capsys)
    assert status == 1 and "no model" in out.lower()
