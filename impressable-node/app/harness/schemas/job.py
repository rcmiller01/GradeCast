"""
harness.schemas.job
===================

Canonical top-level job record schema.

The JobRecord is the persistent, queryable representation of a single
grading job.  It contains 13 top-level sections as defined in the
canonical job schema spec.

Design rules
------------
- All sub-section models are defined here alongside JobRecord.
- Sections reference artifacts by id rather than embedding payloads.
- Raw user input is always preserved alongside parsed/resolved fields.
- This module must NOT import from harness.runtime, harness.families,
  harness.review, harness.persistence, or harness.reporting.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.harness.schemas._version import JOB_SCHEMA_VERSION
from app.harness.schemas.enums import (
    CanonicalSource,
    FamilyBucket,
    InputMode,
    JobState,
    ReviewStatus,
    TrustTier,
    VerificationState,
)


# ---------------------------------------------------------------------------
# 3.1  job_identity
# ---------------------------------------------------------------------------

class JobIdentity(BaseModel):
    """Stable identifiers and ownership context."""

    job_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    created_by_user_id: str

    workspace_id: str | None = None
    source_channel: str | None = None
    external_reference_id: str | None = None


# ---------------------------------------------------------------------------
# 3.2  job_status
# ---------------------------------------------------------------------------

class JobStatus(BaseModel):
    """Top-level lifecycle state and coarse status flags."""

    state: JobState = JobState.JOB_CREATED
    is_terminal: bool = False
    needs_human_review: bool = False
    reentry_allowed: bool = False

    status_reason_code: str | None = None
    status_note: str | None = None
    last_successful_stage: str | None = None


# ---------------------------------------------------------------------------
# 3.3  intake
# ---------------------------------------------------------------------------

class Intake(BaseModel):
    """Original user-provided metadata input and parse outputs."""

    input_mode: InputMode = InputMode.NLP_TEXT
    raw_user_description: str
    metadata_confirmed: bool = False

    parsed_title: str | None = None
    parsed_issue_number: str | None = None
    parsed_series_year: str | None = None
    parsed_variant_text: str | None = None
    parsed_special_edition_text: str | None = None
    parsed_store_variant_text: str | None = None
    parsed_mark_jewelers_text: str | None = None
    parsed_printing_text: str | None = None
    parsed_notes: str | None = None

    parse_confidence: float | None = None
    parse_version: str | None = None
    intake_notes: str | None = None


# ---------------------------------------------------------------------------
# 3.4  comic_identity
# ---------------------------------------------------------------------------

class ComicIdentity(BaseModel):
    """Current working identity accepted for the job."""

    display_title: str
    issue_number: str
    identity_confirmed_by_user: bool = False

    series_year: str | None = None
    volume: str | None = None
    variant_description: str | None = None
    special_edition_description: str | None = None
    store_variant_description: str | None = None
    mark_jewelers_variant: str | None = None
    printing_description: str | None = None
    publisher: str | None = None
    cover_date: str | None = None
    identity_notes: str | None = None


# ---------------------------------------------------------------------------
# 3.5  verification
# ---------------------------------------------------------------------------

class Verification(BaseModel):
    """External and internal confidence in comic identity."""

    verification_state: VerificationState = VerificationState.USER_DECLARED_UNVERIFIED
    gcd_confirmed: bool = False

    gcd_match_id: str | None = None
    gcd_match_title: str | None = None
    gcd_match_issue: str | None = None
    gcd_match_variant_notes: str | None = None
    verification_notes: str | None = None
    last_verification_attempt_at: datetime | None = None
    next_recheck_at: datetime | None = None
    verification_source_versions: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# 3.6  image_set
# ---------------------------------------------------------------------------

class ImageSet(BaseModel):
    """Image assets attached to the job."""

    image_ids: list[str] = Field(default_factory=list)
    image_count: int = 0
    primary_image_id: str | None = None

    image_roles: dict[str, str] | None = None  # image_id -> role string
    capture_notes: str | None = None
    image_quality_summary: str | None = None
    missing_expected_views: list[str] | None = None


# ---------------------------------------------------------------------------
# 3.7  runtime
# ---------------------------------------------------------------------------

class RuntimeSection(BaseModel):
    """Runtime execution summary and checkpoint references."""

    current_stage: str | None = None
    checkpoint_ids: list[str] = Field(default_factory=list)
    active_lane_ids: list[str] = Field(default_factory=list)
    completed_lane_ids: list[str] = Field(default_factory=list)
    failed_lane_ids: list[str] = Field(default_factory=list)

    runtime_version: str | None = None
    graph_version: str | None = None
    policy_version: str | None = None
    retry_counters: dict[str, int] | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    last_checkpoint_at: datetime | None = None


# ---------------------------------------------------------------------------
# 3.8  artifacts
# ---------------------------------------------------------------------------

class Artifacts(BaseModel):
    """References to all major generated artifact groups."""

    scout_report_ids: list[str] = Field(default_factory=list)
    roi_artifact_ids: list[str] = Field(default_factory=list)
    family_result_ids: list[str] = Field(default_factory=list)
    review_packet_ids: list[str] = Field(default_factory=list)
    report_package_id: str | None = None
    grading_input_package_id: str | None = None
    valuation_input_package_id: str | None = None


# ---------------------------------------------------------------------------
# 3.9  family_lanes
# ---------------------------------------------------------------------------

class FamilyLaneSummary(BaseModel):
    """Per-family lane summary held at job level."""

    family_bucket: FamilyBucket
    lane_id: str
    lane_state: str | None = None
    approved_finding_count: int = 0
    review_required: bool = False
    highest_trust_tier: TrustTier | None = None
    result_ids: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 3.10  review (job-level)
# ---------------------------------------------------------------------------

class ReviewSection(BaseModel):
    """Human-review requirements and outcome at job level."""

    needs_human_review: bool = False
    review_reason_codes: list[str] = Field(default_factory=list)

    review_status: ReviewStatus | None = None
    assigned_reviewer_id: str | None = None
    review_started_at: datetime | None = None
    review_completed_at: datetime | None = None
    review_notes: str | None = None
    review_outcome: str | None = None


# ---------------------------------------------------------------------------
# 3.11  grading
# ---------------------------------------------------------------------------

class Grading(BaseModel):
    """Downstream grading outcome references."""

    grade_status: str | None = None
    final_grade: str | None = None
    grade_band: str | None = None
    grading_confidence: float | None = None
    grade_driver_notes: str | None = None
    grading_completed_at: datetime | None = None
    grading_rules_version: str | None = None


# ---------------------------------------------------------------------------
# 3.12  valuation
# ---------------------------------------------------------------------------

class Valuation(BaseModel):
    """Downstream value-calculation outcome references."""

    valuation_status: str | None = None
    estimated_value: float | None = None
    value_range_low: float | None = None
    value_range_high: float | None = None
    pricing_provider_status: str | None = None
    valuation_completed_at: datetime | None = None
    valuation_notes: str | None = None


# ---------------------------------------------------------------------------
# 3.13  audit
# ---------------------------------------------------------------------------

class Audit(BaseModel):
    """Coarse audit references and versioning context."""

    decision_ledger_id: str | None = None
    event_log_id: str | None = None
    schema_version: str = JOB_SCHEMA_VERSION
    created_with_app_version: str | None = None
    last_modified_by_actor: str | None = None


# ---------------------------------------------------------------------------
# Top-level JobRecord
# ---------------------------------------------------------------------------

class JobRecord(BaseModel):
    """Canonical persistent record for one grading job.

    Contains 13 top-level sections.  Sections reference artifacts by id
    rather than embedding large payloads.
    """

    job_identity: JobIdentity
    job_status: JobStatus = Field(default_factory=JobStatus.model_construct)
    intake: Intake
    comic_identity: ComicIdentity | None = None
    verification: Verification | None = None
    image_set: ImageSet = Field(default_factory=ImageSet.model_construct)
    runtime: RuntimeSection = Field(default_factory=RuntimeSection.model_construct)
    artifacts: Artifacts = Field(default_factory=Artifacts)
    family_lanes: list[FamilyLaneSummary] = Field(default_factory=list)
    review: ReviewSection = Field(default_factory=ReviewSection)
    grading: Grading = Field(default_factory=Grading)
    valuation: Valuation = Field(default_factory=Valuation)
    audit: Audit = Field(default_factory=Audit)
