"""Tests for app.core.run_manifest — Phase 0.5.4 manifest module.

Pins the contract that callers depend on:
  - Best epoch is selected by max `val/mAP_50_95`, NOT last row.
  - Empty / train-only rows are skipped.
  - save/load round-trips cleanly.
  - sha256 is stable for a known byte string.
  - Missing metrics.csv/log.txt yields a manifest with `best_epoch=None`.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core.run_manifest import (
    MANIFEST_FILENAME,
    SCHEMA_VERSION,
    RunManifest,
    _find_best_epoch,
    _sha256_of_file,
)


# ---------------------------------------------------------------------------
# Synthetic metrics.csv fixtures
# ---------------------------------------------------------------------------

_HEADER = (
    "epoch,step,train/loss,val/loss,val/mAP_50,val/mAP_50_95,"
    "val/precision,val/recall,val/F1\n"
)


def _write_metrics_csv(slot_dir: Path, rows: list[str]) -> None:
    slot_dir.mkdir(parents=True, exist_ok=True)
    (slot_dir / "metrics.csv").write_text(_HEADER + "\n".join(rows) + "\n")


def _write_rfdetr_log(slot_dir: Path, rows: list[dict]) -> None:
    slot_dir.mkdir(parents=True, exist_ok=True)
    (slot_dir / "log.txt").write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# _find_best_epoch
# ---------------------------------------------------------------------------

def test_find_best_epoch_picks_max_not_last(tmp_path: Path):
    """The canonical bug this module fixes: last row is NOT best.

    Epoch 5 has the best mAP_50_95; epoch 9 is the patience-trigger.
    """
    _write_metrics_csv(
        tmp_path,
        [
            "0,49,,,,,,,",            # train-only row (val cols empty)
            "1,99,0.5,0.4,0.30,0.18,0.5,0.4,0.45",
            "3,299,0.3,0.25,0.62,0.41,0.7,0.65,0.67",
            "5,499,0.2,0.20,0.71,0.48,0.78,0.72,0.75",  # <-- best
            "7,699,0.15,0.22,0.65,0.43,0.74,0.68,0.71",
            "9,899,0.12,0.24,0.60,0.40,0.72,0.65,0.68",  # last but worse
        ],
    )

    best_epoch, metrics = _find_best_epoch(tmp_path)
    assert best_epoch == 5
    assert metrics["val/mAP_50"] == 0.71
    assert metrics["val/mAP_50_95"] == 0.48
    assert metrics["val/precision"] == 0.78


def test_find_best_epoch_skips_train_only_rows(tmp_path: Path):
    _write_metrics_csv(
        tmp_path,
        [
            "0,49,0.9,,,,,,",   # no val cols
            "1,99,0.5,0.4,0.30,0.18,0.5,0.4,0.45",
        ],
    )
    best_epoch, metrics = _find_best_epoch(tmp_path)
    assert best_epoch == 1
    assert metrics["val/mAP_50"] == 0.30


def test_find_best_epoch_missing_csv_returns_none(tmp_path: Path):
    best_epoch, metrics = _find_best_epoch(tmp_path)
    assert best_epoch is None
    assert metrics == {}


def test_find_best_epoch_falls_back_to_rfdetr_log(tmp_path: Path):
    _write_rfdetr_log(
        tmp_path,
        [
            {
                "epoch": 0,
                "train_loss": 9.0,
                "test_loss": 8.0,
                "test_results_json": {
                    "map": 0.90,
                    "precision": 0.80,
                    "recall": 0.70,
                    "f1_score": 0.74,
                },
                "test_coco_eval_bbox": [0.20, 0.90],
            },
            {
                "epoch": 1,
                "train_loss": 6.0,
                "test_loss": 5.0,
                "test_results_json": {
                    "map": 0.70,
                    "precision": 0.78,
                    "recall": 0.88,
                    "f1_score": 0.83,
                },
                "test_coco_eval_bbox": [0.55, 0.70],
            },
        ],
    )

    best_epoch, metrics = _find_best_epoch(tmp_path)
    assert best_epoch == 1
    assert metrics["val/mAP_50_95"] == 0.55
    assert metrics["val/mAP_50"] == 0.70
    assert metrics["val/precision"] == 0.78
    assert metrics["val/recall"] == 0.88
    assert metrics["val/F1"] == 0.83
    assert metrics["val/loss"] == 5.0
    assert metrics["train/loss"] == 6.0


def test_find_best_epoch_all_empty_val_returns_none(tmp_path: Path):
    _write_metrics_csv(
        tmp_path,
        [
            "0,49,0.9,,,,,,",
            "1,99,0.7,,,,,,",
        ],
    )
    best_epoch, metrics = _find_best_epoch(tmp_path)
    assert best_epoch is None
    assert metrics == {}


def test_find_best_epoch_alternate_metric_key(tmp_path: Path):
    """Caller can override metric_key (e.g. when promoting on F1)."""
    _write_metrics_csv(
        tmp_path,
        [
            "1,99,0.5,0.4,0.70,0.40,0.5,0.4,0.45",
            "3,299,0.3,0.25,0.62,0.41,0.7,0.65,0.95",   # best by F1
        ],
    )
    best_epoch, metrics = _find_best_epoch(tmp_path, metric_key="val/F1")
    assert best_epoch == 3
    assert metrics["val/F1"] == 0.95


# ---------------------------------------------------------------------------
# _sha256_of_file
# ---------------------------------------------------------------------------

def test_sha256_of_file_matches_known_value(tmp_path: Path):
    p = tmp_path / "tiny.bin"
    p.write_bytes(b"hello world")
    # sha256("hello world") = b94d27b9934d3e08a52e52d7da7dabfac484efe37a5380ee9088f7ace2efcde9
    assert _sha256_of_file(p) == (
        "b94d27b9934d3e08a52e52d7da7dabfac484efe37a5380ee9088f7ace2efcde9"
    )


# ---------------------------------------------------------------------------
# from_metrics_csv builder
# ---------------------------------------------------------------------------

def test_from_metrics_csv_end_to_end(tmp_path: Path):
    _write_metrics_csv(
        tmp_path,
        [
            "1,99,0.5,0.4,0.30,0.18,0.5,0.4,0.45",
            "5,499,0.2,0.20,0.71,0.48,0.78,0.72,0.75",
            "9,899,0.12,0.24,0.60,0.40,0.72,0.65,0.68",
        ],
    )
    # Write a fake checkpoint so sha256/path get populated.
    (tmp_path / "checkpoint_best_regular.pth").write_bytes(b"fake-weights")

    m = RunManifest.from_metrics_csv(
        tmp_path,
        slot="corner_wear",
        version="v5",
        model_variant="RFDETRMedium",
        hyperparams={"lr": 1e-4, "epochs": 10},
        wall_clock_min=42.5,
        notes="unit test",
    )

    assert m.schema_version == SCHEMA_VERSION
    assert m.slot == "corner_wear"
    assert m.version == "v5"
    assert m.best_epoch == 5
    assert m.best_metrics["val/mAP_50"] == 0.71
    assert m.best_checkpoint_sha256 is not None
    assert m.best_checkpoint_path is not None
    assert m.best_checkpoint_path.endswith("checkpoint_best_regular.pth")
    assert m.hyperparams == {"lr": 1e-4, "epochs": 10}
    assert m.wall_clock_min == 42.5
    assert m.val_set_id == "eval_set_v1"
    assert m.completed_at and m.completed_at.endswith("Z")


def test_from_metrics_csv_missing_checkpoint(tmp_path: Path):
    _write_metrics_csv(
        tmp_path,
        ["1,99,0.5,0.4,0.30,0.18,0.5,0.4,0.45"],
    )
    m = RunManifest.from_metrics_csv(
        tmp_path,
        slot="foxing",
        version="v5",
        model_variant="RFDETRMedium",
    )
    assert m.best_checkpoint_sha256 is None
    assert m.best_checkpoint_path is None
    assert m.best_epoch == 1


def test_from_metrics_csv_missing_csv_yields_empty(tmp_path: Path):
    """No csv → manifest still builds, but best_epoch/metrics are empty."""
    m = RunManifest.from_metrics_csv(
        tmp_path,
        slot="stain",
        version="v5",
        model_variant="RFDETRMedium",
    )
    assert m.best_epoch is None
    assert m.best_metrics == {}


# ---------------------------------------------------------------------------
# save / load round-trip
# ---------------------------------------------------------------------------

def test_save_load_roundtrip(tmp_path: Path):
    m = RunManifest(
        slot="tear_chip",
        version="v5",
        model_variant="RFDETRMedium",
        backend="rfdetr",
        hyperparams={"lr": 1e-4},
        best_epoch=7,
        best_metrics={"val/mAP_50": 0.66},
        notes="ok",
    )
    path = m.save(tmp_path)
    assert path.name == MANIFEST_FILENAME

    loaded = RunManifest.load(path)
    assert loaded == m


def test_load_from_slot_dir_missing_returns_none(tmp_path: Path):
    assert RunManifest.load_from_slot_dir(tmp_path) is None


def test_load_from_slot_dir_present(tmp_path: Path):
    m = RunManifest(slot="tape", version="v6", model_variant="RFDETRMedium")
    m.save(tmp_path)
    loaded = RunManifest.load_from_slot_dir(tmp_path)
    assert loaded is not None
    assert loaded.slot == "tape"
    assert loaded.version == "v6"


def test_saved_file_is_valid_json(tmp_path: Path):
    m = RunManifest(slot="surface_wear", version="v5", model_variant="RFDETRMedium")
    path = m.save(tmp_path)
    data = json.loads(path.read_text())
    assert data["slot"] == "surface_wear"
    assert data["schema_version"] == SCHEMA_VERSION


# ---------------------------------------------------------------------------
# Schema stability / additive-only guard
# ---------------------------------------------------------------------------

def test_schema_version_is_pinned():
    """If we bump schema_version, downstream readers need migration logic.
    This test forces explicit conversation before that happens."""
    assert SCHEMA_VERSION == 1
