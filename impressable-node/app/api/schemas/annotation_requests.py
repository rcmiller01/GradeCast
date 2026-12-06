"""Pydantic request models for annotation creation API."""

from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field
from app.core.type_guards import FloatNotBool


class AnnotationCreate(BaseModel):
    """
    UI-facing model for creating a single annotation.

    Bbox format: [x1, y1, x2, y2] in 0-1000 virtual canvas space
    (not normalized, not screen pixels).

    Accepts both camelCase (from frontend) and snake_case field names.
    """

    model_config = ConfigDict(populate_by_name=True)

    comic_id: str = Field(
        ..., alias="comicId", min_length=1, description="Comic identifier"
    )
    filename: str = Field(..., min_length=1, description="Source image filename")
    view: str = Field(
        ..., min_length=1, description="View identifier (e.g., front_cover)"
    )
    defect_type: str = Field(
        ..., alias="defectType", min_length=1, description="Single defect type"
    )
    bbox: List[FloatNotBool] = Field(
        ...,
        min_length=4,
        max_length=4,
        description="Bounding box [x1, y1, x2, y2] in 0-1000 virtual canvas space",
    )
    severity: Optional[str] = Field(None, description="Defect severity")
    notes: Optional[str] = Field(None, description="Optional annotation notes")


class AnnotationsCreateRequest(BaseModel):
    """Batch request for creating multiple annotations."""

    annotations: List[AnnotationCreate] = Field(
        ..., min_length=1, description="List of annotations to create"
    )
