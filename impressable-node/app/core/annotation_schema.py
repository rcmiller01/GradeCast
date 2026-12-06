"""Shared annotation metadata schemas used across tooling and services."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping

from pydantic import BaseModel, Field, field_validator, model_validator
from app.core.type_guards import FloatNotBool

DEFAULT_DATASET_VERSION = "v0.1_phase0"


class LocationROI(BaseModel):
    """Normalized region-of-interest with coordinates expressed in [0, 1]."""

    x: FloatNotBool = Field(ge=0.0, le=1.0)
    y: FloatNotBool = Field(ge=0.0, le=1.0)
    width: FloatNotBool = Field(gt=0.0, le=1.0)
    height: FloatNotBool = Field(gt=0.0, le=1.0)

    @model_validator(mode="after")
    def validate_bounds(self) -> "LocationROI":
        if self.x + self.width > 1.0 or self.y + self.height > 1.0:
            raise ValueError("ROI extends outside normalized bounds")
        return self


class BoundingBox(BaseModel):
    """Absolute pixel-space bounding box."""

    x_min: FloatNotBool = Field(ge=0.0)
    y_min: FloatNotBool = Field(ge=0.0)
    x_max: FloatNotBool = Field(gt=0.0)
    y_max: FloatNotBool = Field(gt=0.0)

    @model_validator(mode="after")
    def validate_bounds(self) -> "BoundingBox":
        if self.x_max <= self.x_min or self.y_max <= self.y_min:
            raise ValueError("Bounding box max must be greater than min coordinates")
        return self


class SegmentationMask(BaseModel):
    """Polygon or bitmap-backed segmentation mask."""

    polygons: List[List[float]] = Field(
        default_factory=list,
        description="List of COCO-style flattened [x1,y1,...] polygons",
    )
    bitmap_path: str | None = Field(
        default=None,
        description="Optional path to a bitmap mask for high-detail annotations",
    )


class AtomicDefect(BaseModel):
    """Individual defect detection with full metadata for training and ROI calculation."""

    id: str = Field(description="Unique defect identifier")
    type: str = Field(description="Defect type (e.g., 'corner_crease', 'spine_stress')")
    severity: str | None = Field(
        default=None, description="Severity level: minor, moderate, major, critical"
    )
    confidence: FloatNotBool = Field(ge=0.0, le=1.0, description="Detection confidence score")

    # Spatial information
    bbox: BoundingBox | None = Field(
        default=None, description="Absolute pixel-space bounding box"
    )
    location_roi: LocationROI | None = Field(
        default=None, description="Normalized ROI coordinates"
    )
    roi_region: str | None = Field(
        default=None, description="ROI region label (e.g., 'cover_top_left')"
    )

    # Pressing and ROI metadata
    pressability: str = Field(
        default="unknown",
        description="Pressability rating: high, medium, low, none, unknown",
    )
    color_break: bool = Field(
        default=False, description="Whether defect involves color break"
    )
    fix_method_category: str | None = Field(
        default=None, description="Fix method category"
    )
    safety_level: str | None = Field(
        default=None,
        description="Safety level for pressing: low, medium, high, professional_only",
    )
    expected_grade_delta_min: FloatNotBool = Field(
        default=0.0, description="Minimum expected grade improvement"
    )
    expected_grade_delta_max: FloatNotBool = Field(
        default=0.0, description="Maximum expected grade improvement"
    )

    # Source tracking
    source: str | None = Field(
        default=None, description="Detection source: yolo, vlm, baseline, manual"
    )
    model_version: str | None = Field(
        default=None, description="Model version that detected this defect"
    )


class ConditionDelta(BaseModel):
    """Grade change information for pressing/restoration tracking."""

    grade_before: str = Field(description="Grade before pressing/restoration")
    grade_after: str | None = Field(
        default=None, description="Grade after pressing/restoration (if known)"
    )
    pressability_assessment: str | None = Field(
        default=None,
        description="Overall pressability: recommended, possible, not_recommended",
    )
    estimated_cost: float | None = Field(
        default=None, description="Estimated pressing cost"
    )
    estimated_value_gain: float | None = Field(
        default=None, description="Estimated market value gain"
    )
    roi_recommendation: str | None = Field(
        default=None,
        description="ROI recommendation: slab_candidate, list_raw, bulk_bin",
    )
    notes: str | None = Field(
        default=None, description="Additional notes about condition assessment"
    )


class AnnotationEntry(BaseModel):
    """Canonical representation of a single annotated image."""

    comic_id: str
    filename: str
    view: str

    # Legacy fields (for backward compatibility)
    defect_types: List[str] = Field(default_factory=list)
    severity: str | None = None
    location_roi: LocationROI | None = None
    bbox: BoundingBox | None = None
    mask: SegmentationMask | None = None
    condition_deltas: List[Dict[str, Any]] = Field(default_factory=list)

    # New atomic defects field (stores all individual detections)
    atomic_defects: List[AtomicDefect] = Field(
        default_factory=list,
        description="List of individual defect detections with full metadata",
    )

    # Condition delta tracking
    condition_delta: ConditionDelta | None = Field(
        default=None,
        description="Grade change information for pressing/restoration tracking",
    )
    notes: str | None = None
    exif: Dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    source_image: str | None = None
    dataset_version: str = DEFAULT_DATASET_VERSION

    CSV_HEADERS: ClassVar[List[str]] = [
        "comic_id",
        "filename",
        "view",
        "defect_types",
        "severity",
        "location_roi",
        "bbox",
        "mask",
        "condition_deltas",
        "atomic_defects",
        "condition_delta",
        "notes",
        "exif",
        "created_at",
        "source_image",
        "dataset_version",
    ]

    @field_validator("comic_id", "filename", "view")
    @classmethod
    def non_empty(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("Fields comic_id, filename, and view cannot be empty")
        return value.strip()

    def to_csv_row(self) -> Dict[str, str]:
        """Serialize the entry into a CSV-friendly mapping."""
        roi_str = (
            json.dumps(self.location_roi.model_dump()) if self.location_roi else ""
        )
        bbox_str = json.dumps(self.bbox.model_dump()) if self.bbox else ""
        mask_str = json.dumps(self.mask.model_dump()) if self.mask else ""
        condition_deltas_str = (
            json.dumps(self.condition_deltas) if self.condition_deltas else ""
        )
        exif_str = json.dumps(self.exif) if self.exif else ""

        # Serialize atomic defects
        atomic_defects_str = ""
        if self.atomic_defects:
            atomic_defects_str = json.dumps(
                [d.model_dump() for d in self.atomic_defects]
            )

        # Serialize condition delta
        condition_delta_str = ""
        if self.condition_delta:
            condition_delta_str = json.dumps(self.condition_delta.model_dump())

        return {
            "comic_id": self.comic_id,
            "filename": self.filename,
            "view": self.view,
            "defect_types": "|".join(self.defect_types),
            "severity": self.severity or "",
            "location_roi": roi_str,
            "bbox": bbox_str,
            "mask": mask_str,
            "condition_deltas": condition_deltas_str,
            "condition_deltas": condition_deltas_str,
            "atomic_defects": atomic_defects_str,
            "condition_delta": condition_delta_str,
            "notes": self.notes or "",
            "exif": exif_str,
            "created_at": self.created_at.isoformat(),
            "source_image": self.source_image or "",
            "dataset_version": self.dataset_version,
        }

    @classmethod
    def from_csv_row(cls, row: Mapping[str, str]) -> "AnnotationEntry":
        roi_payload = row.get("location_roi") or ""
        roi = LocationROI(**json.loads(roi_payload)) if roi_payload else None
        bbox_payload = row.get("bbox") or ""
        bbox = BoundingBox(**json.loads(bbox_payload)) if bbox_payload else None
        mask_payload = row.get("mask") or ""
        mask = SegmentationMask(**json.loads(mask_payload)) if mask_payload else None
        condition_payload = row.get("condition_deltas") or ""
        condition_deltas = json.loads(condition_payload) if condition_payload else []
        exif_payload = row.get("exif") or ""
        exif = json.loads(exif_payload) if exif_payload else {}
        defect_types = row.get("defect_types") or ""

        # Parse atomic defects
        atomic_defects = []
        atomic_defects_payload = row.get("atomic_defects") or ""
        if atomic_defects_payload:
            try:
                atomic_defects_data = json.loads(atomic_defects_payload)
                atomic_defects = [AtomicDefect(**d) for d in atomic_defects_data]
            except (json.JSONDecodeError, ValueError):
                pass  # Gracefully handle missing or malformed data

        # Parse condition delta
        condition_delta = None
        condition_delta_payload = row.get("condition_delta") or ""
        if condition_delta_payload:
            try:
                condition_delta = ConditionDelta(**json.loads(condition_delta_payload))
            except (json.JSONDecodeError, ValueError):
                pass

        try:
            created_at = (
                datetime.fromisoformat(row["created_at"])
                if row.get("created_at")
                else datetime.utcnow()
            )
        except ValueError:
            created_at = datetime.utcnow()

        return cls(
            comic_id=row.get("comic_id", ""),
            filename=row.get("filename", ""),
            view=row.get("view", ""),
            defect_types=[item for item in defect_types.split("|") if item],
            severity=row.get("severity") or None,
            location_roi=roi,
            bbox=bbox,
            mask=mask,
            condition_deltas=condition_deltas,
            atomic_defects=atomic_defects,
            condition_delta=condition_delta,
            notes=row.get("notes") or None,
            exif=exif,
            created_at=created_at,
            source_image=row.get("source_image") or None,
            dataset_version=row.get("dataset_version") or DEFAULT_DATASET_VERSION,
        )

    @classmethod
    def csv_headers(cls) -> List[str]:
        return cls.CSV_HEADERS

    def to_json_entry(self) -> str:
        """Serialize the entry into a JSON line."""
        return self.model_dump_json()

    @classmethod
    def from_json_entry(cls, line: str) -> "AnnotationEntry":
        """Deserialize a JSON line into an entry."""
        return cls.model_validate_json(line)


def annotations_path(root: Path) -> Path:
    """Return the canonical annotations CSV path under the data directory."""
    annotations_dir = root / "data" / "annotations"
    annotations_dir.mkdir(parents=True, exist_ok=True)
    return annotations_dir / "annotations.csv"
