"""
harness.schemas.decision
========================

Decision ledger record schema.

The DecisionRecord captures why a meaningful acceptance, rejection,
escalation, or state transition happened.  Every important runtime
judgment should have a corresponding decision entry.

Design rules
------------
- Events record what happened; decisions record why (see event.py).
- reason_codes must be typed strings so analytics can bucket them.
- Decisions that trigger state transitions must name the transition.
- This module must NOT import from harness.runtime, harness.families,
  harness.review, harness.persistence, or harness.reporting.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.harness.schemas._version import DECISION_SCHEMA_VERSION
from app.harness.schemas.enums import (
    ActorType,
    DecisionOutcomeStatus,
    FamilyBucket,
    JobState,
    TrustTier,
)


# ---------------------------------------------------------------------------
# 4.1  decision_identity
# ---------------------------------------------------------------------------

class DecisionIdentity(BaseModel):
    """Stable identifiers for the decision."""

    decision_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    job_id: str
    recorded_at: datetime = Field(default_factory=datetime.utcnow)
    decision_sequence: int  # monotonic within a job

    linked_event_id: str | None = None
    parent_decision_id: str | None = None


# ---------------------------------------------------------------------------
# 4.2  job_context (decision)
# ---------------------------------------------------------------------------

class DecisionJobContext(BaseModel):
    """Job and stage context at the time of the decision."""

    job_state_at_decision: JobState
    stage_id: str

    lane_id: str | None = None
    family_bucket: FamilyBucket | None = None
    roi_artifact_id: str | None = None
    finding_id: str | None = None
    review_packet_id: str | None = None


# ---------------------------------------------------------------------------
# 4.3  decision_type
# ---------------------------------------------------------------------------

class DecisionType(BaseModel):
    """Categorised decision name."""

    decision_category: str  # metadata_identity | existence_gate | severity_gate | etc.
    decision_name: str      # e.g. approve_existence | require_review_due_to_disagreement


# ---------------------------------------------------------------------------
# 4.4  decision_subject
# ---------------------------------------------------------------------------

class DecisionSubject(BaseModel):
    """The object the decision acted upon."""

    subject_type: str  # job | roi | family_lane | finding | review_packet | etc.
    subject_id: str


# ---------------------------------------------------------------------------
# 4.5  actor (decision)
# ---------------------------------------------------------------------------

class DecisionActor(BaseModel):
    """Who or what made the decision."""

    actor_type: ActorType
    actor_name: str

    model_name: str | None = None
    policy_version: str | None = None
    ruleset_version: str | None = None


# ---------------------------------------------------------------------------
# 4.6  rationale
# ---------------------------------------------------------------------------

class DecisionRationale(BaseModel):
    """Typed reason codes plus optional free-form notes."""

    reason_codes: list[str] = Field(default_factory=list)

    reason_summary: str | None = None
    freeform_notes: str | None = None
    disagreement_flags: list[str] | None = None


# ---------------------------------------------------------------------------
# 4.7  evidence_refs
# ---------------------------------------------------------------------------

class DecisionEvidenceRefs(BaseModel):
    """References to supporting evidence."""

    image_ids: list[str] = Field(default_factory=list)
    artifact_ids: list[str] = Field(default_factory=list)
    event_ids: list[str] = Field(default_factory=list)
    prior_decision_ids: list[str] = Field(default_factory=list)
    review_note_refs: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 4.8  policy_refs
# ---------------------------------------------------------------------------

class DecisionPolicyRefs(BaseModel):
    """Policy and ruleset version context for the decision."""

    policy_version: str | None = None
    ruleset_name: str | None = None
    ruleset_version: str | None = None
    threshold_profile: str | None = None


# ---------------------------------------------------------------------------
# 4.9  outcome
# ---------------------------------------------------------------------------

class DecisionOutcome(BaseModel):
    """The decision's outcome."""

    outcome_status: DecisionOutcomeStatus

    trust_tier: TrustTier | None = None
    state_transition_applied: str | None = None
    next_required_action: str | None = None


# ---------------------------------------------------------------------------
# 4.10  reviewability
# ---------------------------------------------------------------------------

class DecisionReviewability(BaseModel):
    """Whether this decision is eligible for human review."""

    human_review_eligible: bool = False

    review_required: bool = False
    review_reason_codes: list[str] = Field(default_factory=list)
    review_status: str | None = None


# ---------------------------------------------------------------------------
# 4.11  timing_cost
# ---------------------------------------------------------------------------

class DecisionTimingCost(BaseModel):
    """Optional cost and latency accounting."""

    latency_ms: int | None = None
    estimated_cost: float | None = None
    token_usage_summary: dict[str, int] | None = None


# ---------------------------------------------------------------------------
# Top-level DecisionRecord
# ---------------------------------------------------------------------------

class DecisionRecord(BaseModel):
    """Canonical decision ledger entry recording why a runtime judgment was made."""

    decision_identity: DecisionIdentity
    job_context: DecisionJobContext
    decision_type: DecisionType
    decision_subject: DecisionSubject
    actor: DecisionActor
    rationale: DecisionRationale
    evidence_refs: DecisionEvidenceRefs = Field(default_factory=DecisionEvidenceRefs)
    policy_refs: DecisionPolicyRefs = Field(default_factory=DecisionPolicyRefs)
    outcome: DecisionOutcome
    reviewability: DecisionReviewability = Field(default_factory=DecisionReviewability)
    timing_cost: DecisionTimingCost = Field(default_factory=DecisionTimingCost)

    schema_version: str = DECISION_SCHEMA_VERSION
