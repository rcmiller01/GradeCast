#!/usr/bin/env python3
"""Create train/val/test manifests with preprocessing, tiling, and augmentation."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, Iterable, List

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
from app.core.image_preprocess import (
    NormalizationStats,
    compute_channel_stats,
    preprocess_file,
    save_normalization_stats,
    tile_image,
)
from app.core.augmentation import AugmentationPipeline, load_augmentation_config


def prepare_output_dirs(output_root: Path, dataset_version: str) -> Dict[str, Path]:
    split_dirs = {}
    for split in ("train", "val", "test"):
        path = output_root / dataset_version / split
        path.mkdir(parents=True, exist_ok=True)
        split_dirs[split] = path
    return split_dirs


def manifest_path(manifest_root: Path, dataset_version: str, split: str) -> Path:
    path = manifest_root / dataset_version
    path.mkdir(parents=True, exist_ok=True)
    return path / f"{split}.jsonl"


def write_manifest(records: Iterable[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fp:
        for record in records:
            fp.write(json.dumps(record) + "\n")


def resolve_normalization_stats(args, image_paths: List[Path]) -> NormalizationStats:
    stats_path = Path(args.norm_stats_json) if args.norm_stats_json else None
    if stats_path and stats_path.exists() and not args.recompute_norm_stats:
        with stats_path.open("r", encoding="utf-8") as fp:
            payload = json.load(fp)
        return NormalizationStats(mean=tuple(payload["mean"]), std=tuple(payload["std"]))

    sample_every = args.stats_sample_every
    stats = compute_channel_stats(image_paths, sample_every=sample_every)
    if stats_path:
        save_normalization_stats(stats, stats_path)
    return stats


def build_dataset(args: argparse.Namespace) -> None:
    entries = read_entries(PROJECT_ROOT)
    if args.dataset_version_filter:
        entries = [e for e in entries if e.dataset_version == args.dataset_version_filter]

    if not entries:
        raise ValueError("No annotations available to build dataset")

    dataset_root = get_dataset_root()
    splits = validate_splits(DEFAULT_SPLITS)
    assignments = assign_splits(group_entries(entries), splits, seed=args.seed)
    ensure_no_leakage(assignments)

    output_root = Path(args.output_root).resolve()
    manifest_root = Path(args.manifest_root).resolve()
    output_dirs = prepare_output_dirs(output_root, args.dataset_version)

    image_paths = [dataset_root / entry.filename for entry in entries if (dataset_root / entry.filename).exists()]
    norm_stats = resolve_normalization_stats(args, image_paths)

    aug_pipeline = None
    if args.augmentation_config:
        config = load_augmentation_config(Path(args.augmentation_config))
        aug_pipeline = AugmentationPipeline(config)

    summary = {}
    for split_name, split_entries in assignments.items():
        records = []
        for entry in split_entries:
            image_path = dataset_root / entry.filename
            if not image_path.exists():
                print(f"[WARN] Missing file for annotation: {image_path}")
                continue

            processed_image, tensor = preprocess_file(
                image_path,
                target_longest_edge=args.target_longest_edge,
                pad_to_square=args.pad_to_square,
                normalization_stats=norm_stats,
            )

            relative_name = Path(entry.filename).name
            output_path = output_dirs[split_name] / entry.comic_id / relative_name
            output_path.parent.mkdir(parents=True, exist_ok=True)
            processed_image.save(output_path)

            record = {
                "image_path": str(output_path.relative_to(PROJECT_ROOT)),
                "tensor_shape": tensor.shape,
                "comic_id": entry.comic_id,
                "view": entry.view,
                "defect_types": entry.defect_types,
                "severity": entry.severity,
                "notes": entry.notes,
                "dataset_version": args.dataset_version,
                "split": split_name,
                "source_image": entry.source_image,
            }
            records.append(record)

            if args.tile_size:
                for idx, (tile, meta) in enumerate(
                    tile_image(processed_image, tile_size=args.tile_size, stride=args.tile_stride)
                ):
                    tile_path = output_path.parent / f"{output_path.stem}_tile{idx:04d}.png"
                    tile.save(tile_path)
                    tile_record = record | {
                        "image_path": str(tile_path.relative_to(PROJECT_ROOT)),
                        "tile_metadata": meta,
                        "is_tile": True,
                    }
                    records.append(tile_record)

            if aug_pipeline and args.augment_copies > 0:
                for aug_idx in range(args.augment_copies):
                    augmented = aug_pipeline.augment(processed_image, seed=args.seed + aug_idx)
                    aug_path = output_path.parent / f"{output_path.stem}_aug{aug_idx:02d}.png"
                    augmented.save(aug_path)
                    aug_record = record | {
                        "image_path": str(aug_path.relative_to(PROJECT_ROOT)),
                        "is_augmented": True,
                        "augmentation_idx": aug_idx,
                    }
                    records.append(aug_record)

        summary[split_name] = len(records)
        write_manifest(records, manifest_path(manifest_root, args.dataset_version, split_name))

    print(json.dumps({"dataset_version": args.dataset_version, "summary": summary}, indent=2))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build dataset manifests with preprocessing")
    parser.add_argument("--dataset-version", default="v0.1_phase2")
    parser.add_argument("--dataset-version-filter", help="Only include annotations matching this version")
    parser.add_argument("--output-root", default="processed_images", help="Directory for processed outputs")
    parser.add_argument("--manifest-root", default="dataset_manifests", help="Directory for manifest files")
    parser.add_argument("--target-longest-edge", type=int, default=2048)
    parser.add_argument("--pad-to-square", action="store_true")
    parser.add_argument("--tile-size", type=int)
    parser.add_argument("--tile-stride", type=int, default=512)
    parser.add_argument("--augmentation-config", help="Path to YAML defining augmentation settings")
    parser.add_argument("--augment-copies", type=int, default=0)
    parser.add_argument("--norm-stats-json", help="Path to store/load normalization stats JSON")
    parser.add_argument("--recompute-norm-stats", action="store_true")
    parser.add_argument("--stats-sample-every", type=int, default=1, help="Sample every N images when computing stats")
    parser.add_argument("--seed", type=int, default=42)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    build_dataset(args)

if __name__ == "__main__":
    main()
