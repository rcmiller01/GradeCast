"""
harness.schemas.review_packet
==============================

Review packet schema — the unit of work sent to a human reviewer.

A review packet is created when the runtime determines that a finding
cannot be safely finalized without manual intervention.  V1 uses one
packet per family result.

Design rules
------------
- The original machine result is preserved; review appends a layer.
- When review completes with a usable resolution, it becomes canonical.
- Training-export state is a separate downstream concern.
- This module must NOT import from harness.runtime, harness.families,
  harness.review, harness.persistence, or harness.reporting.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.harness.schemas._version import REVIEW_PACKET_SCHEMA_VERSION
from app.harness.schemas.enums import (
    CanonicalSource,
    FamilyBucket,
    JobState,
    ResolutionStatus,
    ReviewPriority,
    ReviewStatus,
    SeverityLabel,
)


# ---------------------------------------------------------------------------
# 3.1  review_packet_identity
# ---------------------------------------------------------------------------

class ReviewPacketIdentity(BaseModel):
    """Stable identifiers and queue identity for the packet."""

    review_packet_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    job_id: str
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)

    schema_version: str = REVIEW_PACKET_SCHEMA_VERSION
    parent_review_packet_id: str | None = None
    packet_group_id: str | None = None


# ---------------------------------------------------------------------------
# 3.2  job_context (review_packet)
# ---------------------------------------------------------------------------

class ReviewPacketJobContext(BaseModel):
    """Job and stage context when the packet was created."""

    job_state_at_create: JobState
    stage_id: str

    lane_id: str | None = None
    family_bucket: FamilyBucket | None = None
    roi_artifact_id: str | None = None
    source_image_id: str | None = None
    checkpoint_id: str | None = None


# ---------------------------------------------------------------------------
# 3.3  subject
# ---------------------------------------------------------------------------

class ReviewSubject(BaseModel):
    """What is being reviewed."""

    subject_type: str  # family_result | multi_result_location_tied_cluster
    subject_id: str

    subject_summary: str | None = None
    related_family_result_ids: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 3.4  machine_result_refs
# ---------------------------------------------------------------------------

class MachineResultRefs(BaseModel):
    """References to the original machine outputs under review."""

    primary_family_result_id: str

    related_family_result_ids: list[str] = Field(default_factory=list)
    related_decision_ids: list[str] = Field(default_factory=list)
    related_event_ids: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 3.5  evidence_bundle
# ---------------------------------------------------------------------------

class EvidenceBundle(BaseModel):
    """Evidence the reviewer needs to inspect the finding."""

    source_image_ids: list[str] = Field(default_factory=list)
    tight_crop_artifact_ids: list[str] = Field(default_factory=list)
    context_crop_artifact_ids: list[str] = Field(default_factory=list)
    overlay_artifact_ids: list[str] = Field(default_factory=list)
    family_bucket_labels: list[str] = Field(default_factory=list)
    review_trigger_reason_codes: list[str] = Field(default_factory=list)

    severity_proposals: list[str] | None = None
    defect_notes: str | None = None
    challenger_notes: str | None = None
    impostor_hypothesis: str | None = None
    additional_evidence_artifact_ids: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 3.6  review_trigger
# ---------------------------------------------------------------------------

class ReviewTrigger(BaseModel):
    """Why the packet was created."""

    review_reason_codes: list[str] = Field(default_factory=list)
    review_priority: ReviewPriority = ReviewPriority.NORMAL

    trigger_summary: str | None = None
    trigger_notes: str | None = None


# ---------------------------------------------------------------------------
# 3.7  review_workflow
# ---------------------------------------------------------------------------

class ReviewWorkflow(BaseModel):
    """Assignment and workflow progress tracking."""

    review_status: ReviewStatus = ReviewStatus.REQUIRED_UNASSIGNED

    assigned_reviewer_id: str | None = None
    assigned_at: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None


# ---------------------------------------------------------------------------
# 3.8  review_resolution
# ---------------------------------------------------------------------------

class ReviewResolution(BaseModel):
    """Human reviewer actions and corrected outputs."""

    resolution_status: ResolutionStatus | None = None

    reviewed_family_bucket: FamilyBucket | None = None
    reviewed_localization_box: list[float] | None = None
    reviewed_severity_label: SeverityLabel | None = None
    reviewed_severity_score_1_to_10: float | None = None
    reviewed_notes: str | None = None
    review_resolution_reason_codes: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 3.9  canonicalization
# ---------------------------------------------------------------------------

class Canonicalization(BaseModel):
    """Which result downstream systems should trust."""

    canonical_source: CanonicalSource = CanonicalSource.MACHINE_RESULT

    canonical_family_result_id: str | None = None
    canonicalized_at: datetime | None = None
    canonicalization_notes: str | None = None


# ---------------------------------------------------------------------------
# 3.10  training_export_refs
# ---------------------------------------------------------------------------

class TrainingExportRefs(BaseModel):
    """Links to training workflows without mixing training state into the packet."""

    training_export_candidate: bool = False
    training_export_batch_id: str | None = None
    negative_example_candidate: bool = False
    reviewed_correction_candidate: bool = False


# ---------------------------------------------------------------------------
# 3.11  audit_refs (review_packet)
# ---------------------------------------------------------------------------

class ReviewPacketAuditRefs(BaseModel):
    """Links the packet to runtime audit systems."""

    decision_ids: list[str] = Field(default_factory=list)
    event_ids: list[str] = Field(default_factory=list)
    tool_trace_ids: list[str] = Field(default_factory=list)
    reviewer_actor_id: str | None = None


# ---------------------------------------------------------------------------
# Top-level ReviewPacket
# ---------------------------------------------------------------------------

class ReviewPacket(BaseModel):
    """Canonical review packet for one family result.

    Bridges machine-emitted family results to the reviewer workspace
    and canonical post-review outputs.
    """

    review_packet_identity: ReviewPacketIdentity
    job_context: ReviewPacketJobContext
    subject: ReviewSubject
    machine_result_refs: MachineResultRefs
    evidence_bundle: EvidenceBundle = Field(default_factory=EvidenceBundle)
    review_trigger: ReviewTrigger = Field(default_factory=ReviewTrigger)
    review_workflow: ReviewWorkflow = Field(default_factory=ReviewWorkflow)
    review_resolution: ReviewResolution = Field(default_factory=ReviewResolution)
    canonicalization: Canonicalization = Field(default_factory=Canonicalization)
    training_export_refs: TrainingExportRefs = Field(default_factory=TrainingExportRefs)
    audit_refs: ReviewPacketAuditRefs = Field(default_factory=ReviewPacketAuditRefs)
