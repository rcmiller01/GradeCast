#!/usr/bin/env python3
"""Export annotated defects into COCO JSON splits and optionally run detection training."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional

import torch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.annotation_store import read_entries
from app.core.dataset_split import (
    DEFAULT_SPLITS,
    assign_splits,
    ensure_no_leakage,
    group_entries,
    validate_splits,
)
from app.core.fs_layout import get_dataset_root
from app.services.annotation_tooling import export_to_coco


def parse_split_overrides(raw_splits: Optional[List[str]]) -> Dict[str, float]:
    if not raw_splits:
        return dict(DEFAULT_SPLITS)
    splits: Dict[str, float] = {}
    for token in raw_splits:
        if "=" not in token:
            raise ValueError(f"Invalid split format '{token}'. Use name=value syntax.")
        name, value = token.split("=", 1)
        splits[name] = float(value)
    return splits


def export_split(entries, output_path: Path) -> Path | None:
    entry_list = list(entries)
    if not entry_list:
        print(f"[WARN] No entries available for {output_path.stem}; skipping export.")
        return None
    try:
        return export_to_coco(entry_list, output_path)
    except ValueError as exc:
        print(f"[WARN] Unable to export {output_path.name}: {exc}")
        return None


def launch_trainer(args, train_json: Path, val_json: Path, dataset_version: str) -> None:
    if not train_json or not train_json.exists():
        raise FileNotFoundError("Training JSON missing; cannot launch trainer")
    if not val_json or not val_json.exists():
        raise FileNotFoundError("Validation JSON missing; cannot launch trainer")

    output_dir = args.trainer_output_dir or (PROJECT_ROOT / "artifacts" / "detection" / dataset_version)
    output_dir = Path(output_dir)

    cmd = [
        sys.executable,
        str(args.trainer_script),
        "--train-json",
        str(train_json),
        "--val-json",
        str(val_json),
        "--image-root",
        str(args.image_root),
        "--output-dir",
        str(output_dir),
        "--epochs",
        str(args.trainer_epochs),
        "--batch-size",
        str(args.trainer_batch_size),
        "--lr",
        str(args.trainer_lr),
        "--model",
        args.trainer_model,
        "--device",
        args.trainer_device,
    ]
    if args.trainer_amp:
        cmd.append("--amp")
    if args.trainer_extra:
        cmd.extend(args.trainer_extra)

    print("[INFO] Launching detection trainer:")
    print(" ".join(cmd))
    subprocess.run(cmd, check=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Export COCO splits and optionally run detection training")
    parser.add_argument("--dataset-version", default="v0.1_phase2", help="Label used for output directory naming")
    parser.add_argument("--dataset-version-filter", help="Only include annotations from this version")
    parser.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "dataset_manifests" / "coco")
    parser.add_argument("--split", action="append", help="Override split ratios via name=value (e.g. --split train=0.8)")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--min-entries", type=int, default=10, help="Warn if any split has fewer than this many entries")
    parser.add_argument("--image-root", type=Path, help="Root folder for raw images referenced by annotations")

    parser.add_argument("--run-trainer", action="store_true", help="Kick off train_detection.py after exporting")
    parser.add_argument("--trainer-script", type=Path, default=PROJECT_ROOT / "scripts" / "train_detection.py")
    parser.add_argument("--trainer-output-dir", type=Path)
    parser.add_argument("--trainer-epochs", type=int, default=1)
    parser.add_argument("--trainer-batch-size", type=int, default=2)
    parser.add_argument("--trainer-lr", type=float, default=5e-4)
    parser.add_argument(
        "--trainer-model",
        choices=["fasterrcnn_resnet50_fpn_v2", "retinanet_resnet50_fpn_v2"],
        default="fasterrcnn_resnet50_fpn_v2",
    )
    parser.add_argument("--trainer-device", default="cuda" if torch.cuda.is_available() else "cpu")
    parser.add_argument("--trainer-amp", action="store_true", help="Enable mixed precision when launching trainer")
    parser.add_argument(
        "--trainer-extra",
        nargs=argparse.REMAINDER,
        help="Additional arguments appended verbatim when launching train_detection.py",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.image_root is None:
        args.image_root = get_dataset_root(create=False)

    entries = read_entries(PROJECT_ROOT)
    if args.dataset_version_filter:
        entries = [entry for entry in entries if entry.dataset_version == args.dataset_version_filter]

    if not entries:
        raise ValueError("No annotations found; run scripts/import_photos.py first")

    splits = validate_splits(parse_split_overrides(args.split))
    assignments = assign_splits(group_entries(entries), splits, seed=args.seed)
    ensure_no_leakage(assignments)

    output_root = (args.output_dir / args.dataset_version).resolve()
    output_root.mkdir(parents=True, exist_ok=True)

    exported_paths: Dict[str, Path | None] = {}
    for split_name, split_entries in assignments.items():
        output_path = output_root / f"{split_name}.coco.json"
        exported_paths[split_name] = export_split(split_entries, output_path)
        count = len(split_entries)
        if count < args.min_entries:
            print(f"[WARN] Split '{split_name}' only has {count} entries")

    summary = {name: len(split_entries) for name, split_entries in assignments.items()}
    print(json.dumps({"dataset_version": args.dataset_version, "counts": summary, "output_root": str(output_root)}, indent=2))

    if args.run_trainer:
        train_json = exported_paths.get("train")
        val_json = exported_paths.get("val")
        if not train_json or not val_json:
            raise RuntimeError("Train/val splits missing – cannot launch training")
        launch_trainer(args, train_json, val_json, dataset_version=args.dataset_version)

 
if __name__ == "__main__":
    main()
