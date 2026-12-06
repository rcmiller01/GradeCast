#!/usr/bin/env python3
"""Trace native-vs-working image dimensions for premium audit jobs.

The audit lane keeps two copies when an uploaded image is larger than the
working detector target: a retained native image and a resized working copy.
This script scans local upload/result artifacts so native-resolution behavior
can be verified without reading ad hoc terminal output.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from pathlib import Path
from typing import Any

from PIL import Image


IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
VIEW_NAMES = {
    "front_flat",
    "back_flat",
    "front_angled",
    "back_angled",
    "centerfold",
}
TARGET_LONG_SIDE = 1200


def _repo_relative(path: Path, repo_root: Path) -> str:
    try:
        return str(path.resolve().relative_to(repo_root.resolve()))
    except ValueError:
        return str(path)


def _image_size(path: Path) -> tuple[int, int] | None:
    try:
        with Image.open(path) as img:
            return img.size
    except Exception:
        return None


def _materialized_view_name(path: Path) -> tuple[str, str] | None:
    stem = path.stem
    if stem.endswith("_native"):
        view = stem[: -len("_native")]
        if view in VIEW_NAMES:
            return view, "native"
    if stem in VIEW_NAMES:
        return stem, "working"
    return None


def _object_slot_name(path: Path) -> str | None:
    stem = path.stem
    parts = stem.split("__")
    if len(parts) >= 3:
        return parts[-2]
    return None


def scan_materialized_uploads(upload_root: Path, repo_root: Path) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, dict[str, Any]]] = defaultdict(lambda: defaultdict(dict))
    if not upload_root.exists():
        return []

    for path in upload_root.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        parsed = _materialized_view_name(path)
        if not parsed:
            continue
        view, kind = parsed
        size = _image_size(path)
        if size is None:
            continue
        job_key = _repo_relative(path.parent, repo_root)
        grouped[job_key][view][kind] = {
            "path": _repo_relative(path, repo_root),
            "width": size[0],
            "height": size[1],
            "long_side": max(size),
        }

    records: list[dict[str, Any]] = []
    for job_key, views in sorted(grouped.items()):
        for view, parts in sorted(views.items()):
            working = parts.get("working")
            native = parts.get("native")
            records.append(
                {
                    "job_key": job_key,
                    "view": view,
                    "working": working,
                    "native": native,
                    "native_retained": native is not None,
                    "native_larger_than_working": bool(
                        native
                        and working
                        and native["long_side"] > working["long_side"]
                    ),
                    "working_only_at_target": bool(
                        working
                        and not native
                        and working["long_side"] <= TARGET_LONG_SIDE
                    ),
                }
            )
    return records


def scan_object_uploads(upload_root: Path, repo_root: Path) -> list[dict[str, Any]]:
    object_root = upload_root / "uploads"
    if not object_root.exists():
        return []

    records: list[dict[str, Any]] = []
    for path in object_root.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        size = _image_size(path)
        slot = _object_slot_name(path)
        if size is None or slot is None:
            continue
        rel_parts = path.relative_to(upload_root).parts
        job_key = "/".join(rel_parts[:3]) if len(rel_parts) >= 3 else str(path.parent)
        records.append(
            {
                "job_key": job_key,
                "slot": slot,
                "path": _repo_relative(path, repo_root),
                "width": size[0],
                "height": size[1],
                "long_side": max(size),
                "over_working_target": max(size) > TARGET_LONG_SIDE,
            }
        )
    return sorted(records, key=lambda row: (row["job_key"], row["slot"], row["path"]))


def scan_results(result_root: Path, repo_root: Path) -> list[dict[str, Any]]:
    if not result_root.exists():
        return []

    records: list[dict[str, Any]] = []
    for path in sorted(result_root.rglob("final_result.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        telemetry = payload.get("telemetry_snapshot") or {}
        view_resolution = (
            telemetry.get("view_resolution")
            if isinstance(telemetry, dict)
            else None
        )
        views = payload.get("views") or []
        view_dimensions = []
        for view in views if isinstance(views, list) else []:
            if not isinstance(view, dict):
                continue
            view_dimensions.append(
                {
                    "view": view.get("view"),
                    "image_width": view.get("image_width"),
                    "image_height": view.get("image_height"),
                    "native_image_width": view.get("native_image_width"),
                    "native_image_height": view.get("native_image_height"),
                    "working_image_width": view.get("working_image_width"),
                    "working_image_height": view.get("working_image_height"),
                    "used_native_image": view.get("used_native_image"),
                }
            )
        records.append(
            {
                "path": _repo_relative(path, repo_root),
                "job_id": payload.get("job_id") or path.parent.name,
                "job_mode": payload.get("job_mode"),
                "has_view_resolution": bool(view_resolution),
                "view_resolution": view_resolution or {},
                "view_dimensions": view_dimensions,
            }
        )
    return records


def build_report(
    upload_root: Path,
    result_root: Path,
    repo_root: Path,
) -> dict[str, Any]:
    materialized_views = scan_materialized_uploads(upload_root, repo_root)
    object_uploads = scan_object_uploads(upload_root, repo_root)
    result_records = scan_results(result_root, repo_root)
    audit_results = [
        row for row in result_records if row.get("job_mode") == "audit_single"
    ]
    native_detector_results = [
        row
        for row in audit_results
        if any(
            bool(snapshot.get("used_native"))
            and snapshot.get("detector_width") == snapshot.get("native_width")
            and snapshot.get("detector_height") == snapshot.get("native_height")
            for snapshot in row.get("view_resolution", {}).values()
            if isinstance(snapshot, dict)
        )
    ]
    summary = {
        "upload_root": _repo_relative(upload_root, repo_root),
        "result_root": _repo_relative(result_root, repo_root),
        "materialized_view_count": len(materialized_views),
        "materialized_views_with_native": sum(
            1 for row in materialized_views if row["native_retained"]
        ),
        "materialized_views_without_native": sum(
            1 for row in materialized_views if not row["native_retained"]
        ),
        "materialized_views_native_larger_than_working": sum(
            1 for row in materialized_views if row["native_larger_than_working"]
        ),
        "legacy_working_only_at_target": sum(
            1 for row in materialized_views if row["working_only_at_target"]
        ),
        "object_upload_count": len(object_uploads),
        "object_uploads_over_working_target": sum(
            1 for row in object_uploads if row["over_working_target"]
        ),
        "result_count": len(result_records),
        "results_with_view_resolution": sum(
            1 for row in result_records if row["has_view_resolution"]
        ),
        "audit_single_result_count": len(audit_results),
        "audit_single_results_with_native_detector": len(native_detector_results),
    }
    summary["native_trace_passes"] = (
        summary["materialized_view_count"] == 0
        or summary["materialized_views_with_native"] > 0
        or summary["audit_single_results_with_native_detector"] > 0
    )
    return {
        "schema_version": "native_resolution_trace.v1",
        "summary": summary,
        "materialized_views": materialized_views,
        "object_uploads": object_uploads,
        "results": result_records,
    }


def _default_upload_root(repo_root: Path) -> Path:
    return Path(
        os.getenv(
            "PREMIUM_UPLOAD_DIR",
            str(repo_root / "impressable-node" / "data" / "premium_uploads"),
        )
    )


def _default_result_root(repo_root: Path) -> Path:
    return Path(
        os.getenv(
            "PREMIUM_RESULTS_DIR",
            str(repo_root / "impressable-node" / "data" / "premium_results"),
        )
    )


def parse_args() -> argparse.Namespace:
    repo_root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(
        description="Trace native-vs-working dimensions in local premium artifacts.",
    )
    parser.add_argument("--upload-root", type=Path, default=_default_upload_root(repo_root))
    parser.add_argument("--result-root", type=Path, default=_default_result_root(repo_root))
    parser.add_argument("--repo-root", type=Path, default=repo_root)
    parser.add_argument("--out", type=Path, help="Optional JSON report path")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    report = build_report(args.upload_root, args.result_root, args.repo_root)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
