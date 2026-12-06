"""Convert UI annotation models to canonical AnnotationEntry."""

from datetime import datetime
from typing import List

from app.api.schemas.annotation_requests import AnnotationCreate
from app.core.annotation_schema import (
    DEFAULT_DATASET_VERSION,
    AnnotationEntry,
    BoundingBox,
    LocationROI,
)
from app.core.bbox import (
    VIRTUAL_CANVAS_SIZE as MODEL_SIZE,  # Canonical virtual canvas size (1000)
)
from app.core.condition_deltas import build_condition_deltas


def ui_annotation_to_entry(ui: AnnotationCreate) -> AnnotationEntry:
    """
    Convert a UI annotation to canonical AnnotationEntry.

    Args:
        ui: UI annotation with bbox in 640×640 model space [x1, y1, x2, y2]

    Returns:
        AnnotationEntry with both LocationROI (normalized 0-1) and BoundingBox (pixels)

    Raises:
        ValueError: If bbox is invalid or out of bounds
    """
    if len(ui.bbox) != 4:
        raise ValueError(f"bbox must have exactly 4 elements, got {len(ui.bbox)}")

    x1, y1, x2, y2 = ui.bbox

    # Validate bbox ordering
    if x2 <= x1 or y2 <= y1:
        raise ValueError(
            f"Invalid bbox: max must be > min (got [{x1}, {y1}, {x2}, {y2}])"
        )

    # Validate bbox is within model space
    if x1 < 0 or y1 < 0 or x2 > MODEL_SIZE or y2 > MODEL_SIZE:
        raise ValueError(
            f"bbox coordinates must be within [0, {MODEL_SIZE}] "
            f"(got [{x1}, {y1}, {x2}, {y2}])"
        )

    # Create absolute pixel-space BoundingBox (model coordinates)
    bbox_model = BoundingBox(
        x_min=x1,
        y_min=y1,
        x_max=x2,
        y_max=y2,
    )

    # Create normalized LocationROI (0-1 range)
    # This will be validated by LocationROI's own validators
    location_roi = LocationROI(
        x=x1 / MODEL_SIZE,
        y=y1 / MODEL_SIZE,
        width=(x2 - x1) / MODEL_SIZE,
        height=(y2 - y1) / MODEL_SIZE,
    )

    return AnnotationEntry(
        comic_id=ui.comic_id,
        filename=ui.filename,
        view=ui.view,
        defect_types=[ui.defect_type],  # Convert single defect to list
        severity=ui.severity,
        location_roi=location_roi,
        bbox=bbox_model,
        condition_deltas=build_condition_deltas(
            ui.defect_type,
            ui.severity,
            bbox_model,
            ui.view,
        ),
        notes=ui.notes,
        created_at=datetime.utcnow(),
        source_image="ui",  # Mark as UI-created for tracking
        dataset_version=DEFAULT_DATASET_VERSION,
    )


def ui_annotations_to_entries(uis: List[AnnotationCreate]) -> List[AnnotationEntry]:
    """
    Convert a batch of UI annotations to canonical entries.

    Args:
        uis: List of UI annotations

    Returns:
        List of AnnotationEntry objects

    Raises:
        ValueError: If any annotation is invalid
    """
    return [ui_annotation_to_entry(ui) for ui in uis]
