"""Tests for app.core.model_registry — Phase 0.5.2."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core.model_registry import (
    Backend,
    ModelEntry,
    ModelStatus,
    Registry,
    RegistryConflict,
    _DEFAULT_REGISTRY_PATH,
    reload_registry,
)
from tests.private_files import needs_private


# ---------------------------------------------------------------------------
# Round-trip: load → serialize → re-parse → identical
# ---------------------------------------------------------------------------

@needs_private("data/model_registry.json")
def test_default_registry_loads():
    """The committed data/model_registry.json must parse without errors."""
    reg = Registry.load()
    assert reg.schema_version == 1
    assert len(reg.models) > 0, "registry should not be empty after seeding"


def test_entry_to_from_dict_roundtrip():
    e = ModelEntry(
        id="test_model",
        task="specialist",
        class_name="corner_wear",
        backend=Backend.RFDETR,
        artifact_path="runs/test/model.pth",
        status=ModelStatus.CANDIDATE,
        metrics={"mAP_50": 0.5},
        notes="test",
        trained_at="2026-01-01",
        git_sha="abc123",
    )
    assert ModelEntry.from_dict(e.to_dict()) == e


def test_save_and_reload(tmp_path):
    p = tmp_path / "registry.json"
    original = Registry(
        schema_version=1,
        models=[
            ModelEntry(
                id="x", task="specialist", class_name="corner_wear",
                backend=Backend.YOLO, artifact_path="a.pt",
                status=ModelStatus.PRODUCTION, metrics={"mAP_50": 0.8},
            ),
        ],
    )
    original.save(p)
    loaded = Registry.load(p)
    assert loaded.schema_version == original.schema_version
    assert loaded.models == original.models


# ---------------------------------------------------------------------------
# Lookups: get_production / get_candidates / find_by_id
# ---------------------------------------------------------------------------

@pytest.fixture
def small_registry():
    return Registry(
        schema_version=1,
        models=[
            ModelEntry(
                id="corner_v4_yolo", task="specialist", class_name="corner_wear",
                backend=Backend.YOLO, artifact_path="models/specialists/corner_v4.pt",
                status=ModelStatus.PRODUCTION, metrics={"mAP_50": 0.84},
            ),
            ModelEntry(
                id="corner_v5_rfdetr", task="specialist", class_name="corner_wear",
                backend=Backend.RFDETR, artifact_path="runs/specialists_v5/corner_wear/checkpoint_best_regular.pth",
                status=ModelStatus.CANDIDATE, metrics={"mAP_50": 0.85},
            ),
            ModelEntry(
                id="spine_v4_yolo", task="specialist", class_name="spine_stress",
                backend=Backend.YOLO, artifact_path="models/specialists/spine_v4.pt",
                status=ModelStatus.PRODUCTION, metrics={"mAP_50": 0.36},
            ),
        ],
    )


def test_get_production_returns_list(small_registry):
    """get_production returns a list (production may have multiple
    specialists for one class, e.g. spine_tick + spine_stress)."""
    p = small_registry.get_production("specialist", "corner_wear")
    assert len(p) == 1
    assert p[0].id == "corner_v4_yolo"


def test_get_production_empty_for_unknown(small_registry):
    assert small_registry.get_production("specialist", "tape") == []
    assert small_registry.get_production("nonexistent_task", "corner_wear") == []


def test_get_production_multiple_for_same_class():
    """spine_stress production currently has two specialists: spine_tick_v4
    and spine_stress_v1, per premium_pipeline.py:2298-2299. Both fire and
    union their proposals."""
    multi = Registry(
        schema_version=1,
        models=[
            ModelEntry(id="spine_tick_v4_yolo", task="specialist", class_name="spine_stress",
                       backend=Backend.YOLO, artifact_path="a.pt",
                       status=ModelStatus.PRODUCTION),
            ModelEntry(id="spine_stress_v1_yolo", task="specialist", class_name="spine_stress",
                       backend=Backend.YOLO, artifact_path="b.pt",
                       status=ModelStatus.PRODUCTION),
        ],
    )
    entries = multi.get_production("specialist", "spine_stress")
    assert len(entries) == 2
    assert {e.id for e in entries} == {"spine_tick_v4_yolo", "spine_stress_v1_yolo"}


def test_get_production_one_raises_when_multiple(small_registry):
    """For slots that expect exactly one production pick, the safer accessor
    raises on multiplicity instead of silently picking one."""
    multi = Registry(
        schema_version=1,
        models=[
            ModelEntry(id="a", task="specialist", class_name="x", backend=Backend.YOLO,
                       artifact_path="a.pt", status=ModelStatus.PRODUCTION),
            ModelEntry(id="b", task="specialist", class_name="x", backend=Backend.RFDETR,
                       artifact_path="b.pth", status=ModelStatus.PRODUCTION),
        ],
    )
    with pytest.raises(RegistryConflict):
        multi.get_production_one("specialist", "x")


def test_get_production_one_returns_single(small_registry):
    p = small_registry.get_production_one("specialist", "corner_wear")
    assert p is not None
    assert p.id == "corner_v4_yolo"


def test_get_candidates_returns_only_candidates(small_registry):
    cands = small_registry.get_candidates("specialist", "corner_wear")
    assert len(cands) == 1
    assert cands[0].id == "corner_v5_rfdetr"


def test_find_by_id(small_registry):
    e = small_registry.find_by_id("corner_v5_rfdetr")
    assert e is not None
    assert e.class_name == "corner_wear"
    assert small_registry.find_by_id("nope") is None


def test_all_for_class(small_registry):
    entries = small_registry.all_for_class("corner_wear")
    assert len(entries) == 2
    assert {e.status for e in entries} == {ModelStatus.PRODUCTION, ModelStatus.CANDIDATE}


# ---------------------------------------------------------------------------
# Backend enum
# ---------------------------------------------------------------------------

def test_backend_from_str_case_insensitive():
    assert Backend.from_str("yolo") == Backend.YOLO
    assert Backend.from_str("YOLO") == Backend.YOLO
    assert Backend.from_str("RfDeTr") == Backend.RFDETR
    assert Backend.from_str("m2f") == Backend.M2F


def test_backend_unknown_raises():
    with pytest.raises(ValueError):
        Backend.from_str("triton")


# ---------------------------------------------------------------------------
# Status transitions — promotion logic is a JSON edit; validate the shape
# ---------------------------------------------------------------------------

def test_promotion_via_status_edit(tmp_path):
    """Promotion is a 'flip status from candidate → production' edit. Verify
    the registry handles the transition without filesystem ops."""
    p = tmp_path / "registry.json"
    initial = Registry(
        schema_version=1,
        models=[
            ModelEntry(id="c_v4", task="specialist", class_name="corner_wear",
                       backend=Backend.YOLO, artifact_path="a.pt",
                       status=ModelStatus.PRODUCTION),
            ModelEntry(id="c_v5", task="specialist", class_name="corner_wear",
                       backend=Backend.RFDETR, artifact_path="b.pth",
                       status=ModelStatus.CANDIDATE),
        ],
    )
    initial.save(p)

    # Promote v5 → production, retire v4
    data = json.loads(p.read_text())
    for m in data["models"]:
        if m["id"] == "c_v4":
            m["status"] = "retired"
        elif m["id"] == "c_v5":
            m["status"] = "production"
    p.write_text(json.dumps(data, indent=2))

    after = Registry.load(p)
    prod = after.get_production_one("specialist", "corner_wear")
    assert prod is not None
    assert prod.id == "c_v5"
    assert prod.backend == Backend.RFDETR


# ---------------------------------------------------------------------------
# Default registry sanity: production-pick invariant per class
# ---------------------------------------------------------------------------

def test_default_registry_has_unique_model_ids():
    """Every entry id must be unique — they're the stable identifier
    that promotion tooling and external references key off of."""
    reg = Registry.load()
    ids = [m.id for m in reg.models]
    assert len(ids) == len(set(ids)), f"Duplicate model ids: {[i for i in ids if ids.count(i) > 1]}"


@needs_private("data/model_registry.json")
def test_default_registry_spine_stress_has_two_production_specialists():
    """Document the current spine_stress production reality: two YOLO
    specialists (spine_tick_v4 + spine_stress_v1) both run as production.
    If this changes, this test should be updated to match."""
    reg = Registry.load()
    spine_prod = reg.get_production("specialist", "spine_stress")
    spine_prod_ids = {m.id for m in spine_prod}
    assert spine_prod_ids == {"spine_tick_v4_yolo", "spine_stress_v1_yolo"}, (
        f"spine_stress production roster changed: {spine_prod_ids}"
    )


def test_default_registry_has_seed_entries_per_class():
    """Every class with a v5 RF-DETR specialist artifact on disk should
    have a candidate entry in the registry. Catches the case where someone
    trains a new specialist but forgets to register it."""
    reg = Registry.load()
    repo_root = Path(__file__).resolve().parents[2]
    v5_dir = repo_root / "runs" / "specialists_v5"
    if not v5_dir.exists():
        pytest.skip("v5 specialist artifacts not present on this machine")

    registered_classes = {
        m.class_name for m in reg.models
        if m.task == "specialist" and m.backend == Backend.RFDETR
        and m.artifact_path.startswith("runs/specialists_v5/")
    }
    on_disk = {p.name for p in v5_dir.iterdir() if (p / "checkpoint_best_regular.pth").exists()}

    missing = on_disk - registered_classes
    assert not missing, (
        f"v5 specialist artifacts on disk but not in registry: {missing}"
    )


# ---------------------------------------------------------------------------
# Cached accessor
# ---------------------------------------------------------------------------

def test_reload_registry_picks_up_changes(tmp_path, monkeypatch):
    """`reload_registry` must re-read from disk after a registry edit."""
    p = tmp_path / "registry.json"
    initial = Registry(
        schema_version=1,
        models=[
            ModelEntry(id="x", task="specialist", class_name="corner_wear",
                       backend=Backend.YOLO, artifact_path="a.pt",
                       status=ModelStatus.PRODUCTION),
        ],
    )
    initial.save(p)
    monkeypatch.setattr("app.core.model_registry._DEFAULT_REGISTRY_PATH", p)

    reload_registry()
    from app.core.model_registry import get_registry
    assert get_registry().find_by_id("x") is not None

    # Edit the file
    data = json.loads(p.read_text())
    data["models"].append({
        "id": "y", "task": "specialist", "class": "spine_stress",
        "backend": "rfdetr", "artifact_path": "b.pth", "status": "candidate",
        "metrics": {},
    })
    p.write_text(json.dumps(data))

    # Cache still has old value
    assert get_registry().find_by_id("y") is None
    # After reload, new entry is visible
    reload_registry()
    assert get_registry().find_by_id("y") is not None
