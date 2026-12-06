"""
harness.schemas.dtos
====================

Shared workspace and reporting Data Transfer Objects (DTOs).

These lightweight read models decouple the workspace/reporting layer
from the full canonical job and artifact records.  They are used for:
- workspace progress views,
- API response shaping,
- job summary cards,
- lane summary overlays.

Design rules
------------
- DTOs are read-only projections; they are never persisted as primary
  records.
- This module must NOT import from harness.runtime, harness.families,
  harness.review, harness.persistence, or harness.reporting.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from app.harness.schemas.enums import (
    FamilyBucket,
    JobState,
    ReviewStatus,
    SeverityLabel,
    TrustTier,
)


# ---------------------------------------------------------------------------
# Job-level summary DTOs
# ---------------------------------------------------------------------------

class JobSummaryDTO(BaseModel):
    """Lightweight job status card for workspace listing views."""

    job_id: str
    state: JobState
    display_title: str | None = None
    issue_number: str | None = None
    needs_human_review: bool = False
    created_at: datetime | None = None
    updated_at: datetime | None = None


class JobProgressDTO(BaseModel):
    """Current stage and lane completion summary for workspace progress bars."""

    job_id: str
    state: JobState
    current_stage: str | None = None
    completed_lane_count: int = 0
    total_lane_count: int = 0
    review_status: ReviewStatus | None = None


# ---------------------------------------------------------------------------
# Family lane summary DTOs
# ---------------------------------------------------------------------------

class FamilyLaneProgressDTO(BaseModel):
    """Per-lane progress row for the workspace analysis view."""

    lane_id: str
    family_bucket: FamilyBucket
    lane_state: str | None = None
    approved_finding_count: int = 0
    review_required: bool = False
    highest_trust_tier: TrustTier | None = None


# ---------------------------------------------------------------------------
# Finding summary DTOs
# ---------------------------------------------------------------------------

class FindingSummaryDTO(BaseModel):
    """Compact finding card for workspace review queues."""

    family_result_id: str
    family_bucket: FamilyBucket
    severity_label: SeverityLabel | None = None
    trust_tier: TrustTier | None = None
    review_required: bool = False
    review_packet_id: str | None = None
    defect_notes: str | None = None


# ---------------------------------------------------------------------------
# Review queue DTOs
# ---------------------------------------------------------------------------

class ReviewQueueItemDTO(BaseModel):
    """Single item in the reviewer's work queue."""

    review_packet_id: str
    job_id: str
    family_bucket: FamilyBucket | None = None
    review_status: ReviewStatus
    priority: str | None = None
    assigned_reviewer_id: str | None = None
    created_at: datetime | None = None
