from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from app.core.annotation_schema import AtomicDefect, ConditionDelta, LocationROI

from .analysis import AnalysisResult
from app.core.type_guards import FloatNotBool


class FullGradingSession(BaseModel):
    session_id: str
    front: Optional[AnalysisResult] = None
    back: Optional[AnalysisResult] = None
    interior: Optional[AnalysisResult] = None
    staples: Optional[AnalysisResult] = None

    final_grade: str
    final_potential_grade: Optional[str] = None
    page_quality: Optional[str] = None
    notes: List[str] = Field(default_factory=list)
    deduction_breakdown: dict[str, float] = Field(default_factory=dict)
    caps_applied: List[str] = Field(default_factory=list)

    defect_count_total: int = 0
    defect_count_by_view: dict[str, int] = Field(default_factory=dict)
    defect_count_by_type: dict[str, int] = Field(default_factory=dict)
    defect_count_by_severity: dict[str, int] = Field(default_factory=dict)
    defect_count_by_pressability: dict[str, int] = Field(default_factory=dict)
    defect_risk_tags: List[str] = Field(default_factory=list)

    # Atomic defects from all views (for detailed analysis)
    atomic_defects: List[AtomicDefect] = Field(default_factory=list)

    # Overall condition delta (pressing recommendation)
    condition_delta: Optional[ConditionDelta] = None


class FullGradeRequest(BaseModel):
    front: Optional[AnalysisResult] = None
    back: Optional[AnalysisResult] = None
    interior: Optional[AnalysisResult] = None
    staples: Optional[AnalysisResult] = None


class FinalizeDefect(BaseModel):
    id: str
    type: str
    severity: Optional[str] = None
    bbox: Optional[List[FloatNotBool]] = None
    location_roi: Optional[LocationROI] = None
    notes: Optional[str] = None


class FinalizeViewPayload(BaseModel):
    view: str
    filename: str
    defects: List[FinalizeDefect] = Field(default_factory=list)
    source_image: Optional[str] = None
    notes: Optional[str] = None
    exif: Dict[str, Any] = Field(default_factory=dict)


class FinalizeRequest(BaseModel):
    session_id: str
    comic_id: str
    dataset_version: Optional[str] = None
    operator: Optional[str] = None
    notes: Optional[str] = None
    views: List[FinalizeViewPayload] = Field(default_factory=list)
    correction_stats: Optional[Dict[str, Any]] = None


class FinalizeResponse(BaseModel):
    session_id: str
    annotations_written: int
    dataset_version: str
