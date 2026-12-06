"""Annotation tool integration stubs for CVAT/Label Studio style workflows."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Dict, Iterable, List, Sequence

from app.core.annotation_schema import (
    DEFAULT_DATASET_VERSION,
    AnnotationEntry,
    BoundingBox,
    SegmentationMask,
)
from app.core.condition_deltas import build_condition_deltas
from app.core.grading_rules_loader import load_grading_rules

log = logging.getLogger(__name__)

LABEL_STUDIO_TEMPLATE = {
    "project": "comic-grader",
    "schema_version": 1,
}

CVAT_TEMPLATE = {
    "meta": {
        "name": "comic-grader",
        "version": "1.0",
    }
}


def _bbox_to_list(bbox: BoundingBox | None) -> List[float] | None:
    if not bbox:
        return None
    return [bbox.x_min, bbox.y_min, bbox.x_max, bbox.y_max]


def _normalize_mask(mask: SegmentationMask | None) -> dict | None:
    if not mask:
        return None
    payload = {"polygons": mask.polygons}
    if mask.bitmap_path:
        payload["bitmap_path"] = mask.bitmap_path
    return payload


def export_to_label_studio(
    entries: Iterable[AnnotationEntry], output_path: Path
) -> Path:
    """Serialize entries into a lightweight Label Studio-compatible JSON stub."""
    payload: List[dict] = []
    for idx, entry in enumerate(entries, start=1):
        payload.append(
            {
                "id": idx,
                "data": {
                    "image": entry.filename,
                    "comic_id": entry.comic_id,
                    "view": entry.view,
                    "defect_types": entry.defect_types,
                    "severity": entry.severity,
                    "bbox": _bbox_to_list(entry.bbox),
                    "mask": _normalize_mask(entry.mask),
                },
                "meta": {
                    "notes": entry.notes,
                    "dataset_version": entry.dataset_version,
                },
            }
        )

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as fp:
        json.dump({"template": LABEL_STUDIO_TEMPLATE, "tasks": payload}, fp, indent=2)

    log.info("Exported %s annotations to %s", len(payload), output_path)
    return output_path


def import_label_studio_stub(input_path: Path) -> List[AnnotationEntry]:
    """Best-effort import for the JSON emitted by export_to_label_studio."""
    input_path = Path(input_path)
    if not input_path.exists():
        raise FileNotFoundError(f"Label Studio file not found: {input_path}")

    with input_path.open("r", encoding="utf-8") as fp:
        payload = json.load(fp)

    entries = []
    for task in payload.get("tasks", []):
        data = task.get("data", {})
        bbox_values = data.get("bbox")
        mask_values = data.get("mask")
        entries.append(
            AnnotationEntry(
                comic_id=data.get("comic_id", ""),
                filename=data.get("image", ""),
                view=data.get("view", "front_cover"),
                defect_types=list(data.get("defect_types") or []),
                severity=data.get("severity"),
                bbox=(
                    BoundingBox(
                        x_min=bbox_values[0],
                        y_min=bbox_values[1],
                        x_max=bbox_values[2],
                        y_max=bbox_values[3],
                    )
                    if bbox_values
                    else None
                ),
                mask=(
                    SegmentationMask(**mask_values)
                    if isinstance(mask_values, dict)
                    else None
                ),
                notes=(task.get("meta") or {}).get("notes"),
                dataset_version=(task.get("meta") or {}).get(
                    "dataset_version",
                    AnnotationEntry.model_fields["dataset_version"].default,
                ),
            )
        )
    return entries


def export_to_cvat(entries: Iterable[AnnotationEntry], output_path: Path) -> Path:
    """Write a simplified CVAT-style JSON file for downstream tooling."""
    tasks: List[dict] = []
    for entry in entries:
        tasks.append(
            {
                "image": entry.filename,
                "attributes": {
                    "comic_id": entry.comic_id,
                    "view": entry.view,
                    "defect_types": entry.defect_types,
                    "severity": entry.severity,
                    "bbox": _bbox_to_list(entry.bbox),
                    "mask": _normalize_mask(entry.mask),
                },
            }
        )

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as fp:
        json.dump({"meta": CVAT_TEMPLATE, "tasks": tasks}, fp, indent=2)

    log.info("Exported %s CVAT tasks to %s", len(tasks), output_path)
    return output_path


def import_cvat_stub(input_path: Path) -> List[AnnotationEntry]:
    """Minimal parser for the export generated by export_to_cvat."""
    input_path = Path(input_path)
    if not input_path.exists():
        raise FileNotFoundError(f"CVAT file not found: {input_path}")

    with input_path.open("r", encoding="utf-8") as fp:
        payload = json.load(fp)

    entries: List[AnnotationEntry] = []
    for task in payload.get("tasks", []):
        attributes = task.get("attributes", {})
        bbox_values = attributes.get("bbox")
        mask_values = attributes.get("mask")
        entries.append(
            AnnotationEntry(
                comic_id=attributes.get("comic_id", ""),
                filename=task.get("image", ""),
                view=attributes.get("view", "front_cover"),
                defect_types=list(attributes.get("defect_types") or []),
                severity=attributes.get("severity"),
                bbox=(
                    BoundingBox(
                        x_min=bbox_values[0],
                        y_min=bbox_values[1],
                        x_max=bbox_values[2],
                        y_max=bbox_values[3],
                    )
                    if bbox_values
                    else None
                ),
                mask=(
                    SegmentationMask(**mask_values)
                    if isinstance(mask_values, dict)
                    else None
                ),
            )
        )
    return entries


def _sorted_categories(class_names: Sequence[str]) -> List[dict]:
    rules = load_grading_rules()
    cat_defs = rules.get("defects", {})
    categories = []
    for idx, name in enumerate(class_names, start=1):
        meta = cat_defs.get(name, {})
        categories.append(
            {
                "id": idx,
                "name": name,
                "supercategory": meta.get("category", "defect"),
            }
        )
    return categories


def export_to_coco(entries: Iterable[AnnotationEntry], output_path: Path) -> Path:
    """Serialize annotations into a COCO detection JSON file."""
    entries_list = list(entries)
    if not entries_list:
        raise ValueError("No annotations supplied for COCO export")

    class_names = sorted({cls for entry in entries_list for cls in entry.defect_types})
    if not class_names:
        class_names = sorted(load_grading_rules().get("defects", {}).keys())
    category_map: Dict[str, int] = {
        name: idx for idx, name in enumerate(class_names, start=1)
    }

    images = []
    annotations = []
    ann_id = 1
    for idx, entry in enumerate(entries_list, start=1):
        images.append(
            {
                "id": idx,
                "file_name": entry.filename,
                "width": (
                    entry.exif.get("width") if isinstance(entry.exif, dict) else None
                ),
                "height": (
                    entry.exif.get("height") if isinstance(entry.exif, dict) else None
                ),
                "comic_id": entry.comic_id,
                "view": entry.view,
            }
        )

        bbox = entry.bbox
        if not bbox and entry.location_roi and isinstance(entry.exif, dict):
            width = entry.exif.get("width")
            height = entry.exif.get("height")
            if width and height:
                bbox = BoundingBox(
                    x_min=entry.location_roi.x * width,
                    y_min=entry.location_roi.y * height,
                    x_max=(entry.location_roi.x + entry.location_roi.width) * width,
                    y_max=(entry.location_roi.y + entry.location_roi.height) * height,
                )

        if not bbox:
            continue

        coco_bbox = [
            bbox.x_min,
            bbox.y_min,
            bbox.x_max - bbox.x_min,
            bbox.y_max - bbox.y_min,
        ]
        area = coco_bbox[2] * coco_bbox[3]
        segmentation = entry.mask.polygons if entry.mask else []

        for defect in entry.defect_types:
            category_id = category_map.get(defect)
            if not category_id:
                continue
            annotations.append(
                {
                    "id": ann_id,
                    "image_id": idx,
                    "category_id": category_id,
                    "bbox": coco_bbox,
                    "area": area,
                    "iscrowd": 0,
                    "segmentation": segmentation,
                }
            )
            ann_id += 1

    payload = {
        "info": {
            "description": "GradeCast Detection Dataset",
            "version": entries_list[0].dataset_version,
        },
        "licenses": [],
        "categories": _sorted_categories(class_names),
        "images": images,
        "annotations": annotations,
    }

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as fp:
        json.dump(payload, fp, indent=2)

    log.info(
        "Exported %s annotations and %s images to %s",
        len(annotations),
        len(images),
        output_path,
    )
    return output_path


def import_coco_annotations(input_path: Path) -> List[AnnotationEntry]:
    """Convert a COCO detection JSON file into AnnotationEntry rows."""
    input_path = Path(input_path)
    if not input_path.exists():
        raise FileNotFoundError(f"COCO file not found: {input_path}")

    with input_path.open("r", encoding="utf-8") as fp:
        payload = json.load(fp)

    image_index = {image["id"]: image for image in payload.get("images", [])}
    category_index = {cat["id"]: cat["name"] for cat in payload.get("categories", [])}

    dataset_version = str(
        (payload.get("info") or {}).get("version", DEFAULT_DATASET_VERSION)
    )
    entries: List[AnnotationEntry] = []

    for annotation in payload.get("annotations", []):
        image = image_index.get(annotation.get("image_id"))
        if not image:
            continue
        category_name = category_index.get(annotation.get("category_id"))
        if not category_name:
            continue

        bbox_vals = annotation.get("bbox")
        bbox = None
        if bbox_vals and len(bbox_vals) >= 4:
            x, y, w, h = bbox_vals[:4]
            bbox = BoundingBox(
                x_min=float(x), y_min=float(y), x_max=float(x + w), y_max=float(y + h)
            )

        segmentation = annotation.get("segmentation")
        mask = None
        if isinstance(segmentation, list) and segmentation:
            polygons = [
                poly
                for poly in segmentation
                if isinstance(poly, list) and len(poly) >= 6
            ]
            if polygons:
                mask = SegmentationMask(polygons=polygons)

        image_width = image.get("width")
        image_height = image.get("height")
        image_size = None
        if image_width and image_height:
            image_size = (int(image_width), int(image_height))

        attributes = annotation.get("attributes") or {}
        severity = attributes.get("severity")

        entries.append(
            AnnotationEntry(
                comic_id=str(
                    image.get("comic_id") or Path(image.get("file_name", "")).stem
                ),
                filename=image.get("file_name", ""),
                view=image.get("view", "front_cover"),
                defect_types=[category_name],
                bbox=bbox,
                mask=mask,
                condition_deltas=(
                    build_condition_deltas(
                        category_name,
                        severity,
                        bbox,
                        image.get("view", "front_cover"),
                        image_size=image_size if image_size else None,
                        detection_id=(
                            str(annotation.get("id")) if annotation.get("id") else None
                        ),
                    )
                    if category_name
                    else []
                ),
                exif={
                    k: image.get(k)
                    for k in ("width", "height")
                    if image.get(k) is not None
                },
                dataset_version=dataset_version,
            )
        )
    return entries
