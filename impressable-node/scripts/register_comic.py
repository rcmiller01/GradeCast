#!/usr/bin/env python3
"""Utility script to register a new comic's baseline assets and metadata."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import List, Tuple

# Ensure project root on sys.path for local imports
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.fs_layout import (  # noqa: E402
    DEFAULT_VIEWS,
    baseline_image_path,
    ensure_comic_layout,
    get_dataset_root,
)
from app.core.annotation_schema import AnnotationEntry  # noqa: E402
from app.core.annotation_store import append_entries  # noqa: E402


def parse_view_mapping(pairs: List[str]) -> List[Tuple[str, Path]]:
    """Parse CLI args of the form view=/path/to/image.jpg."""
    mappings: List[Tuple[str, Path]] = []
    for pair in pairs:
        if "=" not in pair:
            raise ValueError(f"Baseline argument must be view=path, got '{pair}'")
        view, raw_path = pair.split("=", 1)
        path = Path(raw_path).expanduser()
        if not path.exists():
            raise FileNotFoundError(f"Baseline image not found: {path}")
        mappings.append((view.strip(), path))
    return mappings


def copy_baseline_images(comic_id: str, baselines: List[Tuple[str, Path]]) -> List[AnnotationEntry]:
    """Copy baseline images into the dataset layout and emit annotation entries."""
    dataset_root = get_dataset_root()
    entries: List[AnnotationEntry] = []
    for view, src in baselines:
        destination = baseline_image_path(comic_id, view, suffix=src.suffix or ".jpg")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, destination)
        entries.append(
            AnnotationEntry(
                comic_id=comic_id,
                filename=str(destination.relative_to(dataset_root)),
                view=view,
                notes="baseline image",
                source_image=str(destination),
            )
        )
    return entries



def register_comic() -> None:
    parser = argparse.ArgumentParser(description="Register a new comic dataset entry")
    parser.add_argument("--comic-id", required=True, help="Unique comic identifier or slug")
    parser.add_argument(
        "--baseline",
        action="append",
        default=[],
        help="Baseline image mapping in the form view=/path/to/image.jpg (can repeat)",
    )
    parser.add_argument(
        "--views",
        nargs="*",
        default=DEFAULT_VIEWS,
        help="Optional list of expected views to pre-create under baseline",
    )
    parser.add_argument("--notes", default="", help="Optional notes to store with baseline entries")
    args = parser.parse_args()

    ensure_comic_layout(args.comic_id, views=args.views)

    entries: List[AnnotationEntry] = []
    if args.baseline:
        baselines = parse_view_mapping(args.baseline)
        entries.extend(copy_baseline_images(args.comic_id, baselines))
    else:
        # still create placeholder metadata so dataset manifests know about this comic
        entries.append(
            AnnotationEntry(
                comic_id=args.comic_id,
                filename=f"placeholder::{args.comic_id}",
                view="front_cover",
                notes=(args.notes or "registered comic without baseline images yet"),
                defect_types=[],
            )
        )

    if args.notes:
        for entry in entries:
            entry.notes = (entry.notes + " | " if entry.notes else "") + args.notes

    annotations_file = append_entries(entries, root=PROJECT_ROOT)

    summary = {
        "comic_id": args.comic_id,
        "entries_written": len(entries),
        "annotations_file": str(annotations_file),
    }
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    register_comic()
