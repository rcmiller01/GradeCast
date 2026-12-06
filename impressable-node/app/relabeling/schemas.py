from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Optional

from pydantic import BaseModel, Field


class FamilyCandidate(BaseModel):
    source_name: str
    source_path: str
    source_kind: str
    image_name: str
    image_path: Optional[str] = None
    original_size: Optional[List[int]] = None
    normalized_size: Optional[List[int]] = None
    scale_factor: Optional[float] = None
    family: str
    defect_class: str
    class_id: Optional[int] = None
    subtype_hint: Optional[str] = None
    confidence: float
    confidence_bucket: str
    bbox_xyxy: List[float]
    bbox_normalized_xyxy: Optional[List[float]] = None
    candidate_rank_within_image: Optional[int] = None
    candidate_rank_within_family: Optional[int] = None
    metadata: Dict[str, object] = Field(default_factory=dict)


class FamilyBootstrapSummary(BaseModel):
    family: str
    total_candidates: int = 0
    unique_images: int = 0
    high_count: int = 0
    medium_count: int = 0
    low_count: int = 0
    selected_count: int = 0


class FamilyBootstrapManifest(BaseModel):
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    pipeline_version: str = "family-bootstrap-v1"
    strategy: str
    requested_per_family: int
    sources: List[str]
    family_summaries: List[FamilyBootstrapSummary] = Field(default_factory=list)
    selections: Dict[str, List[FamilyCandidate]] = Field(default_factory=dict)
    skipped_classes: Dict[str, int] = Field(default_factory=dict)


class SourceInventoryEntry(BaseModel):
    source_path: str
    source_name: str
    schema_kind: Optional[str] = None
    loadable: bool = False
    candidate_count: int = 0
    unique_images: int = 0
    family_counts: Dict[str, int] = Field(default_factory=dict)
    skipped_classes: Dict[str, int] = Field(default_factory=dict)
    error: Optional[str] = None


class SourceInventoryReport(BaseModel):
    generated_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    roots: List[str] = Field(default_factory=list)
    total_files_seen: int = 0
    inventory: List[SourceInventoryEntry] = Field(default_factory=list)


class ReviewValidationIssue(BaseModel):
    severity: str
    code: str
    message: str
    record_index: Optional[int] = None
    image_name: Optional[str] = None


class ReviewValidationReport(BaseModel):
    family: str
    batch_name: str
    generated_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    total_records: int = 0
    reviewed_records: int = 0
    completed_records: int = 0
    completion_rate: float = 0.0
    issues: List[ReviewValidationIssue] = Field(default_factory=list)


class MergeConflict(BaseModel):
    image_name: str
    record_key: str
    message: str
    batch_paths: List[str] = Field(default_factory=list)


class ReviewMergeReport(BaseModel):
    family: str
    batch_name: str
    generated_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    source_batches: List[str] = Field(default_factory=list)
    merged_record_count: int = 0
    completed_record_count: int = 0
    conflicts: List[MergeConflict] = Field(default_factory=list)


class FamilyReviewAnnotation(BaseModel):
    family: str
    type: str
    visual_pattern: str
    location: str
    severity: int = Field(ge=1, le=3)
    confidence_in_label: str
    canonicality: str
    review_action: str
    notes_freeform: str
    color_break: Optional[str] = None
    orientation: Optional[str] = None
    clustered: Optional[str] = None
    surface_reflection: Optional[str] = None
    paper_tone: Optional[str] = None
    edge_side: Optional[str] = None
    corner: Optional[str] = None
    penetrates_paper: Optional[str] = None
    media_type: Optional[str] = None
    removable_by_pressing: Optional[str] = None
    spans_front_back: Optional[str] = None


class FamilyReviewRecord(BaseModel):
    candidate: FamilyCandidate
    corrected_bbox_xyxy: Optional[List[float]] = None
    added_instances: List[FamilyReviewAnnotation] = Field(default_factory=list)
    final_annotation: Optional[FamilyReviewAnnotation] = None
    reviewer: Optional[str] = None
    reviewed_at: Optional[str] = None


class FamilyReviewBatch(BaseModel):
    family: str
    batch_name: str
    iteration: int
    sampling_strategy: str
    records: List[FamilyReviewRecord] = Field(default_factory=list)


class QaReport(BaseModel):
    family: str
    batch_name: str
    generated_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    total_records: int = 0
    accepted_proposals: int = 0
    corrected_boxes: int = 0
    removed_false_positives: int = 0
    added_missing: int = 0
    relabeled: int = 0
    kept: int = 0
    severity_distribution: Dict[str, int] = Field(default_factory=dict)
    canonicality_distribution: Dict[str, int] = Field(default_factory=dict)
    confidence_bucket_distribution: Dict[str, int] = Field(default_factory=dict)
    subtype_distribution: Dict[str, int] = Field(default_factory=dict)


class ReviewReadinessEntry(BaseModel):
    family: str
    requested_count: int
    selected_count: int
    total_candidates: int
    unique_images: int
    state: str
    status: str


class ReviewReadinessReport(BaseModel):
    generated_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    manifest_path: Optional[str] = None
    ready_families: List[ReviewReadinessEntry] = Field(default_factory=list)
    seed_families: List[ReviewReadinessEntry] = Field(default_factory=list)
    blocked_families: List[ReviewReadinessEntry] = Field(default_factory=list)
