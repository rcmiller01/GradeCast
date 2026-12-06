#!/usr/bin/env python3
"""Ingest raw photos for a comic, organize them, and record annotations."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Iterable, List, Literal

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from pydantic import BaseModel, Field

from app.core.annotation_schema import AnnotationEntry, LocationROI
from app.core.annotation_store import append_entries
from app.core.fs_layout import (
    baseline_image_path,
    defect_image_path,
    ensure_comic_layout,
    get_dataset_root,
)

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}

class PhotoTask(BaseModel):
    filename: str
    bucket: Literal["baseline", "defect"] = "baseline"
    view: str = "front_cover"
    defect_category: str | None = None
    defect_types: List[str] = Field(default_factory=list)
    severity: str | None = None
    angle: str | None = None
    notes: str | None = None
    location_roi: LocationROI | None = None

    def resolve_source(self, source_dir: Path) -> Path:
        candidate = Path(self.filename)
        if not candidate.is_absolute():
            candidate = source_dir / candidate
        return candidate.expanduser()

def prompt(prompt_text: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default is not None else ""
    result = input(f"{prompt_text}{suffix}: ").strip()
    return result or (default or "")

def prompt_task_for_file(path: Path) -> PhotoTask:
    print(f"\nConfiguring metadata for {path.name}")
    bucket = prompt("Bucket baseline/defect", "baseline").lower()
    if bucket not in {"baseline", "defect"}:
        bucket = "baseline"
    view = prompt("View (front_cover/back_cover/spine/interior/etc.)", "front_cover")
    severity = None
    defect_category = None
    defect_types: List[str] = []
    angle = None
    roi_obj: LocationROI | None = None
    if bucket == "defect":
        defect_category = prompt("Defect category (taxonomy id)", "spine_binding")
        severity = prompt("Severity", "minor")
        angle = prompt("Angle label", "angleA")
        raw_defects = prompt("Defect types (comma-separated)", "spine_ticks")
        defect_types = [item.strip() for item in raw_defects.split(",") if item.strip()]
        roi_raw = prompt("ROI x,y,w,h in 0-1 (blank for full image)", "")
        if roi_raw:
            try:
                x, y, w, h = (float(value.strip()) for value in roi_raw.split(","))
                roi_obj = LocationROI(x=x, y=y, width=w, height=h)
            except Exception as exc:  # noqa: BLE001
                print(f"Invalid ROI input ({exc}); skipping ROI for this image.")
    notes = prompt("Notes", "") or None
    return PhotoTask(
        filename=path.name,
        bucket=bucket,  # type: ignore[arg-type]
        view=view,
        severity=severity,
        defect_category=defect_category,
        defect_types=defect_types,
        angle=angle,
        location_roi=roi_obj,
        notes=notes,
    )

def load_manifest(manifest_path: Path) -> List[PhotoTask]:
    with manifest_path.open("r", encoding="utf-8") as fp:
        payload = json.load(fp)
    if isinstance(payload, dict) and "entries" in payload:
        payload = payload["entries"]
    if not isinstance(payload, list):
        raise ValueError("Manifest must be a list or an object with an 'entries' list")

    tasks: List[PhotoTask] = []
    for item in payload:
        roi_payload = item.get("location_roi") if isinstance(item, dict) else None
        if roi_payload:
            item["location_roi"] = LocationROI(**roi_payload)
        tasks.append(PhotoTask(**item))
    return tasks

def iter_source_images(source_dir: Path) -> Iterable[Path]:
    for candidate in sorted(source_dir.iterdir()):
        if candidate.is_file() and candidate.suffix.lower() in IMAGE_EXTENSIONS:
            yield candidate

def collect_tasks(args: argparse.Namespace) -> List[PhotoTask]:
    source_dir = Path(args.source_dir).expanduser().resolve()
    if not source_dir.exists():
        raise FileNotFoundError(f"Source directory not found: {source_dir}")

    if args.manifest:
        return load_manifest(Path(args.manifest))

    tasks: List[PhotoTask] = []
    for image_path in iter_source_images(source_dir):
        tasks.append(prompt_task_for_file(image_path))
    if not tasks:
        raise ValueError("No images discovered for import")
    return tasks

def copy_or_move(src: Path, dest: Path, move: bool) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if move:
        shutil.move(str(src), str(dest))
    else:
        shutil.copy2(src, dest)

def ingest_photos(args: argparse.Namespace) -> None:
    comic_id = args.comic_id
    source_dir = Path(args.source_dir).expanduser().resolve()
    tasks = collect_tasks(args)

    ensure_comic_layout(comic_id)
    dataset_root = get_dataset_root()

    entries: List[AnnotationEntry] = []
    for task in tasks:
        src = task.resolve_source(source_dir)
        if not src.exists():
            raise FileNotFoundError(f"Source image missing: {src}")

        if task.bucket == "baseline":
            destination = baseline_image_path(comic_id, task.view, suffix=src.suffix or ".jpg")
        else:
            category = task.defect_category or "unspecified"
            severity = task.severity or "unspecified"
            angle = task.angle or "angleA"
            destination = defect_image_path(comic_id, category, severity, angle, suffix=src.suffix or ".jpg")

        copy_or_move(src, destination, move=args.move)

        entries.append(
            AnnotationEntry(
                comic_id=comic_id,
                filename=str(destination.relative_to(dataset_root)),
                view=task.view,
                defect_types=task.defect_types,
                severity=task.severity,
                location_roi=task.location_roi,
                notes=task.notes,
                source_image=str(destination),
            )
        )

    annotations_file = append_entries(entries)
    summary = {
        "comic_id": comic_id,
        "images_ingested": len(entries),
        "annotations_file": str(annotations_file),
    }
    print(json.dumps(summary, indent=2))

def main() -> None:
    parser = argparse.ArgumentParser(description="Organize raw photos and log annotations")
    parser.add_argument("--comic-id", required=True, help="Target comic identifier")
    parser.add_argument("--source-dir", required=True, help="Directory with raw photos to ingest")
    parser.add_argument("--manifest", help="Optional JSON manifest describing metadata per photo")
    parser.add_argument("--move", action="store_true", help="Move files instead of copying")
    args = parser.parse_args()
    ingest_photos(args)

if __name__ == "__main__":
    main()
