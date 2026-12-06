"""Helpers for mapping defects to condition deltas for AnnotationEntry storage."""

from __future__ import annotations

import uuid
from typing import Dict, List, Optional, Tuple

from app.core.annotation_schema import BoundingBox
from app.core.condition_profile import ConditionProfile
from app.core.defect_mapper import SAHIDetection, get_defect_mapper
from app.core.type_guards import is_strict_number

DEFAULT_IMAGE_SIZE: Tuple[int, int] = (1000, 1000)

SEVERITY_MAP: Dict[str, float] = {
    "minor": 2.0,
    "light": 3.0,
    "moderate": 5.0,
    "medium": 5.0,
    "major": 8.0,
    "heavy": 9.0,
    "severe": 10.0,
}


def normalize_severity_input(severity: Optional[str | float]) -> float:
    if severity is None:
        return 5.0
    if is_strict_number(severity):
        return float(severity)
    token = str(severity).strip().lower()
    if token in SEVERITY_MAP:
        return SEVERITY_MAP[token]
    try:
        return float(token)
    except ValueError:
        return 5.0


def bbox_to_coco(bbox: Optional[BoundingBox]) -> List[float]:
    if not bbox:
        return [0.0, 0.0, 0.0, 0.0]
    width = max(0.0, bbox.x_max - bbox.x_min)
    height = max(0.0, bbox.y_max - bbox.y_min)
    return [bbox.x_min, bbox.y_min, width, height]


def build_condition_deltas(
    defect_type: Optional[str],
    severity: Optional[str | float],
    bbox: Optional[BoundingBox],
    view: Optional[str],
    *,
    confidence: Optional[float] = None,
    image_size: Optional[Tuple[int, int]] = None,
    detection_id: Optional[str] = None,
) -> List[Dict[str, object]]:
    if not defect_type:
        return []

    mapper = get_defect_mapper()
    detection = SAHIDetection(
        id=detection_id or str(uuid.uuid4()),
        defect_type=defect_type,
        bbox=bbox_to_coco(bbox),
        severity=normalize_severity_input(severity),
        confidence=confidence,
    )

    profile = ConditionProfile(raw_detection_count=1)
    evidence_items = mapper.map_detection(
        detection,
        profile,
        image_size=image_size or DEFAULT_IMAGE_SIZE,
    )
    for item in evidence_items:
        item.source_view = view

    return [item.to_dict() for item in evidence_items]
