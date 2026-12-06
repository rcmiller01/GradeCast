"""
Lightweight annotation view model for UI / API usage.

Note:
    The canonical dataset schema lives in `app.core.annotation_schema.AnnotationEntry`.
    Use that for CSV I/O and internal tooling. This model is intended for
    front-end / IDE flows and should be converted into AnnotationEntry before persistence.
"""

from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field


class Annotation(BaseModel):
    """
    Represents a single annotation entry for a comic book defect.
    """

    comic_id: str = Field(..., description="Unique identifier for the comic book")
    filename: str = Field(
        ..., description="Filename of the image (relative to comic folder or absolute)"
    )
    defect_types: List[str] = Field(
        ..., description="List of defect taxonomy keys identified"
    )
    severity: Optional[str] = Field(
        None, description="Severity of the defect (e.g., minor, moderate, severe)"
    )
    location_roi: Optional[Tuple[float, float, float, float]] = Field(
        None,
        description="Region of Interest (x, y, width, height) normalized or in pixels",
    )
    notes: Optional[str] = Field(None, description="Annotator notes")
    exif: Optional[Dict[str, Any]] = Field(
        None, description="EXIF metadata from the original image"
    )
