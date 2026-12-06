"""
harness.schemas.event
=====================

Event log record schema.

The EventRecord captures what occurred in the runtime — stage starts,
tool invocations, checkpoint writes, review openings, and more.

Design rules
------------
- Events record what happened; decisions record why (see decision.py).
- event_sequence must be monotonically increasing within a job.
- Tool call summaries are compact; full traces live in tool_trace.py.
- This module must NOT import from harness.runtime, harness.families,
  harness.review, harness.persistence, or harness.reporting.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.harness.schemas._version import EVENT_SCHEMA_VERSION
from app.harness.schemas.enums import ActorType, EventResultStatus, FamilyBucket, JobState


# ---------------------------------------------------------------------------
# 3.1  event_identity
# ---------------------------------------------------------------------------

class EventIdentity(BaseModel):
    """Stable identifiers for the event."""

    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    job_id: str
    occurred_at: datetime = Field(default_factory=datetime.utcnow)
    event_sequence: int  # monotonic within a job

    parent_event_id: str | None = None
    correlation_id: str | None = None
    idempotency_key: str | None = None


# ---------------------------------------------------------------------------
# 3.2  job_context (event)
# ---------------------------------------------------------------------------

class EventJobContext(BaseModel):
    """Job and stage context at the time of the event."""

    job_state_at_event: JobState
    stage_id: str

    lane_id: str | None = None
    family_bucket: FamilyBucket | None = None
    checkpoint_id: str | None = None
    review_packet_id: str | None = None


# ---------------------------------------------------------------------------
# 3.3  actor
# ---------------------------------------------------------------------------

class EventActor(BaseModel):
    """Who or what produced the event."""

    actor_type: ActorType
    actor_name: str

    actor_version: str | None = None
    model_name: str | None = None
    policy_version: str | None = None
    ruleset_version: str | None = None


# ---------------------------------------------------------------------------
# 3.4  event_type
# ---------------------------------------------------------------------------

class EventType(BaseModel):
    """Categorised event name."""

    event_name: str
    event_category: str  # see enums suggestions: job_lifecycle, scouting, etc.


# ---------------------------------------------------------------------------
# 3.5  input_refs
# ---------------------------------------------------------------------------

class EventInputRefs(BaseModel):
    """References to inputs consumed by this event."""

    image_ids: list[str] = Field(default_factory=list)
    artifact_ids: list[str] = Field(default_factory=list)
    prior_event_ids: list[str] = Field(default_factory=list)
    decision_ids: list[str] = Field(default_factory=list)
    metadata_snapshot_ref: str | None = None


# ---------------------------------------------------------------------------
# 3.6  output_refs
# ---------------------------------------------------------------------------

class EventOutputRefs(BaseModel):
    """References to artifacts or decisions produced by this event."""

    created_artifact_ids: list[str] = Field(default_factory=list)
    updated_artifact_ids: list[str] = Field(default_factory=list)
    decision_ids_created: list[str] = Field(default_factory=list)
    next_checkpoint_id: str | None = None


# ---------------------------------------------------------------------------
# 3.7  tooling
# ---------------------------------------------------------------------------

class ToolCallSummary(BaseModel):
    """Compact per-tool-call summary embedded in an event."""

    tool_name: str
    tool_action: str
    tool_status: str
    tool_latency_ms: int | None = None


class EventTooling(BaseModel):
    """Compact tooling summary for the event."""

    tool_calls: list[ToolCallSummary] = Field(default_factory=list)
    tool_count: int = 0
    tool_failures: int = 0


# ---------------------------------------------------------------------------
# 3.8  timing
# ---------------------------------------------------------------------------

class EventTiming(BaseModel):
    """Timing information for the event."""

    started_at: datetime
    completed_at: datetime
    latency_ms: int

    queue_wait_ms: int | None = None
    compute_ms: int | None = None


# ---------------------------------------------------------------------------
# 3.9  status
# ---------------------------------------------------------------------------

class EventStatus(BaseModel):
    """Outcome status for the event."""

    result_status: EventResultStatus

    error_code: str | None = None
    error_message: str | None = None
    retry_count: int = 0


# ---------------------------------------------------------------------------
# 3.10  metadata
# ---------------------------------------------------------------------------

class EventMetadata(BaseModel):
    """Optional display and tagging metadata."""

    notes: str | None = None
    ui_visibility: str | None = None  # hidden_internal | workspace_visible | review_visible
    tags: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Top-level EventRecord
# ---------------------------------------------------------------------------

class EventRecord(BaseModel):
    """Canonical event log entry recording what occurred in the runtime."""

    event_identity: EventIdentity
    job_context: EventJobContext
    actor: EventActor
    event_type: EventType
    input_refs: EventInputRefs = Field(default_factory=EventInputRefs)
    output_refs: EventOutputRefs = Field(default_factory=EventOutputRefs)
    tooling: EventTooling = Field(default_factory=EventTooling)
    timing: EventTiming
    status: EventStatus
    metadata: EventMetadata = Field(default_factory=EventMetadata)

    schema_version: str = EVENT_SCHEMA_VERSION
