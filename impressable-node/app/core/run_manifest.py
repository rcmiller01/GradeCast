"""Run manifest — machine-readable record of a single training run.

Phase 0.5.4. Replaces the pattern of reading `metrics.csv[-1]` for
"best metrics" — which is wrong because after early-stopping the last
row is the patience-trigger epoch, not the promoted best checkpoint
(see dev/v5_results.md's reconstruction-by-hand note).

Each completed training slot emits one `run_manifest.json` in its run
directory (`runs/<version>/<slot>/run_manifest.json`). The manifest
records:
  - The slot and version (e.g. corner_wear at v5).
  - Backend and hyperparams used.
  - Train pool / val set identity.
  - Best epoch + metrics (sourced from metrics.csv, not last row).
  - Checkpoint path + sha256 for reproducibility.
  - Git SHA + wall clock + completion timestamp.

Consumed by:
  - `scripts/evals/*` (future) for cross-version diff and the
    eval-bundle aggregate report.
  - `scripts/regenerate_run_summary.py` to derive `summary.csv` from
    manifests rather than per-row appends.

Schema-versioned and additive-only; cross-version diff depends on
this contract.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import subprocess
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


MANIFEST_FILENAME = "run_manifest.json"
SCHEMA_VERSION = 1


@dataclass
class RunManifest:
    """Machine-readable record of one training run for one slot."""

    schema_version: int = SCHEMA_VERSION
    slot: str = ""                                # e.g. "corner_wear"
    version: str = ""                             # "v5", "v6", "v7", ...
    model_variant: str = ""                       # "RFDETRMedium", "RFDETRLarge", ...
    backend: str = ""                             # "rfdetr" | "yolo" | "m2f"
    hyperparams: Dict[str, Any] = field(default_factory=dict)
    train_pool_hash: Optional[str] = None         # SHA256 of sorted stem list
    val_set_id: Optional[str] = None              # e.g. "internal_train_pool_valid" or "eval_set_v2"
    best_epoch: Optional[int] = None
    best_metrics: Dict[str, Any] = field(default_factory=dict)
    best_checkpoint_path: Optional[str] = None    # relative to repo root
    best_checkpoint_sha256: Optional[str] = None
    git_sha: Optional[str] = None
    wall_clock_min: Optional[float] = None
    completed_at: Optional[str] = None            # ISO-8601 UTC
    # Free-form notes (e.g. "AMP off due to bf16 crash")
    notes: Optional[str] = None

    # ---------------------------------------------------------- I/O
    def save(self, slot_dir: Path) -> Path:
        """Write the manifest as `run_manifest.json` in the slot dir."""
        slot_dir = Path(slot_dir)
        slot_dir.mkdir(parents=True, exist_ok=True)
        path = slot_dir / MANIFEST_FILENAME
        path.write_text(json.dumps(asdict(self), indent=2) + "\n", encoding="utf-8")
        return path

    @classmethod
    def load(cls, path: Path) -> "RunManifest":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(**data)

    @classmethod
    def load_from_slot_dir(cls, slot_dir: Path) -> Optional["RunManifest"]:
        """Convenience: load `run_manifest.json` from a slot dir, or None."""
        path = Path(slot_dir) / MANIFEST_FILENAME
        if not path.exists():
            return None
        return cls.load(path)

    # ---------------------------------------------------------- builders
    @classmethod
    def from_metrics_csv(
        cls,
        slot_dir: Path,
        *,
        slot: str,
        version: str,
        model_variant: str,
        backend: str = "rfdetr",
        hyperparams: Optional[Dict[str, Any]] = None,
        val_set_id: Optional[str] = "eval_set_v1",
        notes: Optional[str] = None,
        wall_clock_min: Optional[float] = None,
        metric_key: str = "val/mAP_50_95",
    ) -> "RunManifest":
        """Build a manifest from RF-DETR's metrics.csv + slot artifacts.

        Resolves the best epoch by maximum `val/mAP_50_95` by default
        (not last row), matching RF-DETR's `checkpoint_best_regular.pth`
        selection. Picks up checkpoint sha256, current git SHA, and a
        UTC timestamp.
        """
        slot_dir = Path(slot_dir)
        best_epoch, best_metrics = _find_best_epoch(slot_dir, metric_key=metric_key)

        ckpt_path = slot_dir / "checkpoint_best_regular.pth"
        ckpt_sha = _sha256_of_file(ckpt_path) if ckpt_path.exists() else None
        ckpt_rel = _to_repo_relative(ckpt_path) if ckpt_path.exists() else None

        return cls(
            schema_version=SCHEMA_VERSION,
            slot=slot,
            version=version,
            model_variant=model_variant,
            backend=backend,
            hyperparams=dict(hyperparams or {}),
            val_set_id=val_set_id,
            best_epoch=best_epoch,
            best_metrics=best_metrics,
            best_checkpoint_path=ckpt_rel,
            best_checkpoint_sha256=ckpt_sha,
            git_sha=_current_git_sha(),
            wall_clock_min=wall_clock_min,
            completed_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            notes=notes,
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _find_best_epoch(
    slot_dir: Path, metric_key: str = "val/mAP_50_95"
) -> tuple[Optional[int], Dict[str, Any]]:
    """Scan `metrics.csv` and return (best_epoch, {metric_key: value, ...}
    for the row with the maximum `metric_key`.

    Skips rows where the target column is empty (train-only rows in
    RF-DETR's metrics.csv).
    """
    csv_path = Path(slot_dir) / "metrics.csv"
    if not csv_path.exists():
        return _find_best_epoch_from_log_txt(slot_dir, metric_key=metric_key)

    best_row: Optional[Dict[str, str]] = None
    best_value = float("-inf")
    with csv_path.open(newline="") as f:
        for row in csv.DictReader(f):
            raw = row.get(metric_key, "")
            if raw is None or raw == "":
                continue
            try:
                value = float(raw)
            except ValueError:
                continue
            if value > best_value:
                best_value = value
                best_row = row

    if best_row is None:
        return None, {}

    try:
        best_epoch = int(best_row.get("epoch", "")) if best_row.get("epoch") else None
    except ValueError:
        best_epoch = None

    # Collect a curated set of metrics from the best row. We don't dump
    # every column — keep the manifest readable and stable across schema
    # changes in RF-DETR.
    interesting_keys = [
        metric_key,
        "val/mAP_50",
        "val/mAP_50_95",
        "val/precision",
        "val/recall",
        "val/F1",
        "val/loss",
        "train/loss",
    ]
    best_metrics: Dict[str, Any] = {}
    for k in interesting_keys:
        raw = best_row.get(k, "")
        if raw:
            try:
                best_metrics[k] = float(raw)
            except ValueError:
                best_metrics[k] = raw

    return best_epoch, best_metrics


def _find_best_epoch_from_log_txt(
    slot_dir: Path,
    metric_key: str = "val/mAP_50_95",
) -> tuple[Optional[int], Dict[str, Any]]:
    """Fallback for RF-DETR builds that emit JSONL `log.txt`.

    RF-DETR 1.5.2 writes one JSON object per epoch with COCO metrics in
    `test_results_json` and `test_coco_eval_bbox`, but does not always
    materialize the older `metrics.csv` file this manifest helper first
    targeted.
    """
    log_path = Path(slot_dir) / "log.txt"
    if not log_path.exists():
        return None, {}

    best_epoch: Optional[int] = None
    best_metrics: Dict[str, Any] = {}
    best_value = float("-inf")

    with log_path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue

            metrics = _metrics_from_rfdetr_log_row(row)
            raw = metrics.get(metric_key)
            if raw is None:
                continue
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            if value > best_value:
                best_value = value
                best_epoch = _coerce_optional_int(row.get("epoch"))
                best_metrics = metrics

    return best_epoch, best_metrics


def _metrics_from_rfdetr_log_row(row: Dict[str, Any]) -> Dict[str, Any]:
    results = row.get("test_results_json")
    if not isinstance(results, dict):
        results = {}
    coco_bbox = row.get("test_coco_eval_bbox")
    if not isinstance(coco_bbox, list):
        coco_bbox = []

    def coco_value(index: int) -> Optional[float]:
        try:
            return float(coco_bbox[index])
        except (IndexError, TypeError, ValueError):
            return None

    map_50_95 = coco_value(0)
    map_50 = _coerce_optional_float(results.get("map"))
    if map_50 is None:
        map_50 = coco_value(1)

    return _drop_none_values({
        "val/mAP_50": map_50,
        "val/mAP_50_95": map_50_95,
        "val/precision": _coerce_optional_float(results.get("precision")),
        "val/recall": _coerce_optional_float(results.get("recall")),
        "val/F1": _coerce_optional_float(results.get("f1_score")),
        "val/loss": _coerce_optional_float(row.get("test_loss")),
        "train/loss": _coerce_optional_float(row.get("train_loss")),
    })


def _coerce_optional_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _coerce_optional_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _drop_none_values(data: Dict[str, Optional[float]]) -> Dict[str, Any]:
    return {key: value for key, value in data.items() if value is not None}


def _sha256_of_file(path: Path, chunk_size: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _to_repo_relative(path: Path) -> str:
    """Best-effort: return `path` relative to the repo root if it's
    inside, otherwise return the absolute path as string."""
    p = Path(path).resolve()
    repo_root = _find_repo_root()
    if repo_root is None:
        return str(p)
    try:
        return str(p.relative_to(repo_root)).replace(os.sep, "/")
    except ValueError:
        return str(p)


def _find_repo_root() -> Optional[Path]:
    """Walk up from this file looking for a .git directory."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / ".git").exists():
            return parent
    return None


def _current_git_sha() -> Optional[str]:
    """Return the current HEAD short SHA, or None if git isn't available."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=2, check=False,
        )
        if result.returncode == 0:
            return result.stdout.strip() or None
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    return None
