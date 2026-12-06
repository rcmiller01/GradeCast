from typing import Any, Dict, List, Optional

from pydantic import BaseModel, model_validator

# Import AtomicDefect for use in AnalysisResult
from app.core.annotation_schema import AtomicDefect as AtomicDefectSchema
from app.core.type_guards import FloatNotBool, IntNotBool


class Defect(BaseModel):
    id: str
    type: str
    description: Optional[str] = None
    color_break: bool = False
    pressability: str = "none"
    fix_method_category: str = "none"
    safety_level: str = "medium"
    expected_grade_delta_min: FloatNotBool = 0.0
    expected_grade_delta_max: FloatNotBool = 0.0
    bbox: List[FloatNotBool]
    confidence: FloatNotBool
    severity: Optional[str] = None
    roi_region: Optional[str] = None
    source: Optional[str] = None
    depth_assessment: Optional[str] = None
    pressing_difficulty: Optional[str] = None
    # Resolved subtype (from app.core.subtype_resolver). The detector emits
    # the coarse YOLO `type` (e.g. "spine_stress"); these fields hold the
    # specific subtype (e.g. "spine_tick", "crushed_spine") with its own
    # pressability and severity, derived from the VLM description.
    subtype: Optional[str] = None
    subtype_name: Optional[str] = None
    pressable: Optional[bool] = None


class ComicIdentity(BaseModel):
    id: str  # GCD ID if available
    name: str  # e.g. "Spider-Man #1 (Gold Edition)"
    image_url: Optional[str] = None
    year: Optional[str] = None
    publisher: Optional[str] = None


class AnalysisResult(BaseModel):
    issue_id: Optional[str] = None
    candidates: Optional[List[ComicIdentity]] = None
    variant_detected: bool = False
    current_grade: str
    potential_grade: str
    defects: List[Defect]
    defect_count: IntNotBool = 0

    # Atomic defects (enriched format for training/analysis)
    atomic_defects: List[AtomicDefectSchema] = []

    # Identity (from cover text)
    comic_name: Optional[str] = None
    issue_number: Optional[str] = None
    publication_year: Optional[str] = None
    publisher: Optional[str] = None
    variant_type: Optional[str] = None  # e.g. "virgin", "facsimile", "reprint"

    page_quality: Optional[str] = None
    roi: Optional[Dict[str, Any]] = None
    mode: str
    model_version: str
    grading_meta: Optional[Dict[str, Any]] = None  # Trace logic for gating/caps

    # Confidence metrics (CIL)
    confidence_score: FloatNotBool = 1.0
    grade_range: Optional[List[FloatNotBool]] = None  # [min, max]
    confidence_display: Optional[str] = None  # "8.0-8.5 (85% confidence)"

    # Dimension scores (CIL - 0.0=perfect, 1.0=destroyed)
    dimension_scores: Optional[Dict[str, FloatNotBool]] = None

    # Fair Market Value (FMV) - pricing context
    fmv_current: Optional[FloatNotBool] = None  # Price at current grade
    fmv_potential: Optional[FloatNotBool] = None  # Price at potential grade
    fmv_source: Optional[str] = None  # "live", "static", "mixed"
    fmv_last_updated: Optional[str] = None  # ISO datetime
    fmv_locked: bool = False  # True if user doesn't have PRICING_FULL
    fmv_upgrade_message: Optional[str] = None  # "Unlock Pro for full pricing data"

    @model_validator(mode="after")
    def ensure_defect_count(self) -> "AnalysisResult":
        self.defect_count = len(self.defects or [])
        return self


class FinalizeRequest(BaseModel):
    comic_id: str
    view: str
    defects: List[Defect]
    notes: Optional[str] = ""


class CombineGradeRequest(BaseModel):
    """Request to compute a combined CIL grade from defects across multiple views."""

    front_defects: List[Defect] = []
    back_defects: List[Defect] = []
    comic_name: Optional[str] = None


class CombineGradeResponse(BaseModel):
    """Combined CIL grade computed from all defects across views."""

    current_grade: str
    potential_grade: str
    confidence_score: float = 1.0
    grade_range: Optional[List[float]] = None
    confidence_display: Optional[str] = None
    dimension_scores: Optional[Dict[str, float]] = None
    deduction_breakdown: Optional[Dict[str, float]] = None
    total_deduction: Optional[float] = None
    caps_applied: Optional[List[str]] = None
    notes: Optional[List[str]] = None
    total_defect_count: int = 0
    front_defect_count: int = 0
    back_defect_count: int = 0
    roi: Optional[Dict[str, Any]] = None
