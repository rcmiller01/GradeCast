"""
harness.schemas.family_result
=============================

Family result schema — the structured output emitted by one defect-
family lane after detector, optional refiner, challenger, and severity
stages have run.

The family result is the handoff point between:
- family analysis lanes,
- runtime adjudication,
- human review,
- report compilation,
- grading logic,
- future training-data capture.

Design rules
------------
- One result per family bucket per lane per cluster.
- Fine-grained defect nuance lives in defect_detail, not the family taxonomy.
- Severity may only be populated for approved existence outcomes.
- This module must NOT import from harness.runtime, harness.families,
  harness.review, harness.persistence, or harness.reporting.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.harness.schemas._version import FAMILY_RESULT_SCHEMA_VERSION
from app.harness.schemas.enums import (
    ChallengerStatus,
    DetectorStatus,
    ExistenceStatus,
    FamilyBucket,
    JobState,
    LocalizationStatus,
    ReviewStatus,
    SeverityLabel,
    SeverityState,
    TrustTier,
)


# ---------------------------------------------------------------------------
# 3.1  result_identity
# ---------------------------------------------------------------------------

class ResultIdentity(BaseModel):
    """Stable identifiers for the family result."""

    family_result_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    job_id: str
    lane_id: str
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)

    finding_cluster_id: str | None = None
    parent_result_id: str | None = None
    schema_version: str = FAMILY_RESULT_SCHEMA_VERSION


# ---------------------------------------------------------------------------
# 3.2  job_context (family_result)
# ---------------------------------------------------------------------------

class FamilyResultJobContext(BaseModel):
    """Job and stage context at the time the result was emitted."""

    job_state_at_emit: JobState
    stage_id: str

    roi_artifact_id: str | None = None
    source_image_id: str | None = None
    checkpoint_id: str | None = None


# ---------------------------------------------------------------------------
# 3.3  family_scope
# ---------------------------------------------------------------------------

class FamilyScope(BaseModel):
    """Which family lane produced this result."""

    family_bucket: FamilyBucket
    family_ruleset_version: str

    family_subtype_hint: str | None = None
    family_notes: str | None = None


# ---------------------------------------------------------------------------
# 3.4  existence_outcome
# ---------------------------------------------------------------------------

class ExistenceOutcome(BaseModel):
    """Whether the lane concluded that an in-family defect exists."""

    existence_status: ExistenceStatus
    detector_status: DetectorStatus
    challenger_status: ChallengerStatus

    existence_confidence: float | None = None
    existence_reason_codes: list[str] = Field(default_factory=list)
    existence_notes: str | None = None


# ---------------------------------------------------------------------------
# 3.5  localization
# ---------------------------------------------------------------------------

class Localization(BaseModel):
    """Geometry and localization quality for the finding."""

    localization_status: LocalizationStatus

    normalized_box: list[float] | None = None  # [x_min, y_min, x_max, y_max] 0–1
    refined_box: list[float] | None = None
    localization_reason_codes: list[str] = Field(default_factory=list)
    overlap_summary: str | None = None
    geometry_notes: str | None = None


# ---------------------------------------------------------------------------
# 3.6  challenge_outcome
# ---------------------------------------------------------------------------

class ChallengeOutcome(BaseModel):
    """Explicit challenger behavior summary."""

    challenge_final_state: str  # accepted_after_challenge | rejected_by_challenge | etc.

    challenge_reason_codes: list[str] = Field(default_factory=list)
    challenge_notes: str | None = None
    impostor_hypothesis: str | None = None


# ---------------------------------------------------------------------------
# 3.7  severity_outcome
# ---------------------------------------------------------------------------

class SeverityOutcome(BaseModel):
    """Family-specific severity judgment.

    Must remain empty (severity_state = NOT_RUN) when existence is not approved.
    """

    severity_state: SeverityState = SeverityState.NOT_RUN

    severity_label: SeverityLabel | None = None
    severity_score_1_to_10: float | None = None  # normalised 1–10 score
    severity_detector_label: SeverityLabel | None = None
    severity_challenger_label: SeverityLabel | None = None
    severity_reason_codes: list[str] = Field(default_factory=list)
    severity_notes: str | None = None


# ---------------------------------------------------------------------------
# 3.8  defect_detail
# ---------------------------------------------------------------------------

class DefectDetail(BaseModel):
    """Fine-grained defect nuance beyond the family bucket label."""

    defect_notes: str | None = None
    subtype_notes: str | None = None
    collector_facing_notes: str | None = None
    grading_relevance_notes: str | None = None
    training_annotation_notes: str | None = None


# ---------------------------------------------------------------------------
# 3.9  evidence_refs (family_result)
# ---------------------------------------------------------------------------

class FamilyResultEvidenceRefs(BaseModel):
    """References to supporting evidence."""

    source_image_ids: list[str] = Field(default_factory=list)
    crop_artifact_ids: list[str] = Field(default_factory=list)
    scout_report_ids: list[str] = Field(default_factory=list)
    detector_artifact_ids: list[str] = Field(default_factory=list)
    challenge_artifact_ids: list[str] = Field(default_factory=list)
    severity_artifact_ids: list[str] = Field(default_factory=list)
    related_event_ids: list[str] = Field(default_factory=list)
    related_decision_ids: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 3.10  trust_review
# ---------------------------------------------------------------------------

class TrustReview(BaseModel):
    """Trust tier and review requirements for this result."""

    trust_tier: TrustTier
    human_review_eligible: bool
    review_required: bool

    review_reason_codes: list[str] = Field(default_factory=list)
    review_packet_id: str | None = None
    review_status: ReviewStatus | None = None


# ---------------------------------------------------------------------------
# 3.11  audit_refs (family_result)
# ---------------------------------------------------------------------------

class FamilyResultAuditRefs(BaseModel):
    """Links the result back to the audit systems."""

    decision_ids: list[str] = Field(default_factory=list)
    event_ids: list[str] = Field(default_factory=list)
    tool_trace_ids: list[str] = Field(default_factory=list)
    last_review_decision_id: str | None = None


# ---------------------------------------------------------------------------
# Top-level FamilyResult
# ---------------------------------------------------------------------------

class FamilyResult(BaseModel):
    """Canonical family-lane result emitted after full lane processing."""

    result_identity: ResultIdentity
    job_context: FamilyResultJobContext
    family_scope: FamilyScope
    existence_outcome: ExistenceOutcome
    localization: Localization
    challenge_outcome: ChallengeOutcome
    severity_outcome: SeverityOutcome = Field(default_factory=SeverityOutcome)
    defect_detail: DefectDetail = Field(default_factory=DefectDetail)
    evidence_refs: FamilyResultEvidenceRefs = Field(default_factory=FamilyResultEvidenceRefs)
    trust_review: TrustReview
    audit_refs: FamilyResultAuditRefs = Field(default_factory=FamilyResultAuditRefs)
