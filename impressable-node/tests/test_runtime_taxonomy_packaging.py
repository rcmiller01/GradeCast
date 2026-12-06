"""Required taxonomy resources must survive an empty runtime data bind mount."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from app.core import subtype_resolver
from app.core.workspace_read_model import _evidence_to_legacy_defect
from app.models.premium import DefectEvidence, SeverityLevel, ViewSlot


BACKEND_ROOT = Path(__file__).resolve().parents[1]
CANONICAL_TAXONOMY = BACKEND_ROOT / "data" / "defect_taxonomy.json"


@pytest.fixture(autouse=True)
def isolate_taxonomy_cache():
    subtype_resolver._load_taxonomy.cache_clear()
    yield
    subtype_resolver._load_taxonomy.cache_clear()


def _package_taxonomy(root: Path) -> Path:
    destination = root / "app" / "config" / "defect_taxonomy.json"
    destination.parent.mkdir(parents=True)
    shutil.copyfile(CANONICAL_TAXONOMY, destination)
    return destination


def test_empty_data_mount_does_not_break_workspace_conversion(tmp_path, monkeypatch):
    packaged = _package_taxonomy(tmp_path)
    (tmp_path / "data").mkdir()  # An empty mounted worker scratch directory.
    selected = subtype_resolver._default_taxonomy_path(tmp_path)
    assert selected == packaged
    monkeypatch.setattr(subtype_resolver, "_TAXONOMY_PATH", selected)
    evidence = DefectEvidence(
        id="synthetic-runtime-taxonomy",
        defect_type="spine_stress",
        class_id=0,
        view=ViewSlot.FRONT_FLAT,
        bbox=[10, 20, 50, 30],
        confidence=0.8,
        severity=SeverityLevel.MINOR,
        consensus_count=2,
        consensus_sources=["yolo", "vlm"],
        vlm_description="small spine tick",
    )
    defect = _evidence_to_legacy_defect(evidence)
    assert defect.subtype == "spine_tick"
    assert defect.pressable is False


def test_source_checkout_retains_canonical_data_path():
    assert subtype_resolver._default_taxonomy_path(BACKEND_ROOT) == CANONICAL_TAXONOMY


def test_packaged_taxonomy_wins_over_mutable_data(tmp_path, monkeypatch):
    packaged = _package_taxonomy(tmp_path)
    mutable = tmp_path / "data" / "defect_taxonomy.json"
    mutable.parent.mkdir()
    mutable.write_text('{"categories": []}', encoding="utf-8")
    selected = subtype_resolver._default_taxonomy_path(tmp_path)
    assert selected == packaged
    monkeypatch.setattr(subtype_resolver, "_TAXONOMY_PATH", selected)
    assert subtype_resolver.resolve_subtype("detached_cover") is not None


def test_missing_both_paths_is_not_silently_ignored(tmp_path, monkeypatch):
    selected = subtype_resolver._default_taxonomy_path(tmp_path)
    monkeypatch.setattr(subtype_resolver, "_TAXONOMY_PATH", selected)
    with pytest.raises(FileNotFoundError):
        subtype_resolver.resolve_subtype("spine_stress")


def test_malformed_packaged_taxonomy_does_not_fall_back(tmp_path, monkeypatch):
    packaged = _package_taxonomy(tmp_path)
    legacy = tmp_path / "data" / "defect_taxonomy.json"
    legacy.parent.mkdir()
    shutil.copyfile(CANONICAL_TAXONOMY, legacy)
    packaged.write_text("not json", encoding="utf-8")
    monkeypatch.setattr(
        subtype_resolver, "_TAXONOMY_PATH", subtype_resolver._default_taxonomy_path(tmp_path)
    )
    with pytest.raises(json.JSONDecodeError):
        subtype_resolver.resolve_subtype("spine_stress")


@pytest.mark.parametrize("name", ["Dockerfile", "Dockerfile.gpu"])
def test_images_package_identical_taxonomy_outside_data_mount(name):
    dockerfile = (BACKEND_ROOT / name).read_text(encoding="utf-8")
    assert (
        "COPY impressable-node/data/defect_taxonomy.json ./app/config/defect_taxonomy.json"
        in dockerfile
    )
    assert "assert _load_taxonomy()" in dockerfile
