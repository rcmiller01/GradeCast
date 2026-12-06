"""
Smoke tests for Issue #22 — Implement Event Schema Models.

Validates the EventRecord schema:
1. All 10 top-level sections are modeled.
2. event_sequence is a required integer.
3. actor_type uses the ActorType enum.
4. event_category supports all required categories.
5. Tool calls are compact summaries, not raw traces.
6. ui_visibility tags work correctly.
7. Representative event types validate cleanly.
8. Events do NOT embed full tool trace payloads.
"""

from __future__ import annotations

import pytest

from tests.fixtures import (
    family_detector_completed_event_dict,
    job_checkpoint_written_event_dict,
    job_completed_event_dict,
    job_created_event_dict,
    review_required_event_dict,
)

# Skip entire module when pydantic not installed
pydantic = pytest.importorskip(
    "pydantic",
    reason="pydantic not installed — skipping EventRecord validation tests",
)


# ---------------------------------------------------------------------------
# 1. Core model structure
# ---------------------------------------------------------------------------

def test_event_record_has_all_10_sections():
    from app.harness.schemas.event import EventRecord

    expected_sections = {
        "event_identity",
        "job_context",
        "actor",
        "event_type",
        "input_refs",
        "output_refs",
        "tooling",
        "timing",
        "status",
        "metadata",
        "schema_version",  # top-level versioning field
    }
    fields = set(EventRecord.model_fields.keys())
    core_sections = {
        "event_identity", "job_context", "actor", "event_type",
        "input_refs", "output_refs", "tooling", "timing", "status", "metadata",
    }
    assert core_sections.issubset(fields), (
        f"Missing sections: {core_sections - fields}"
    )


# ---------------------------------------------------------------------------
# 2. Required fields
# ---------------------------------------------------------------------------

def test_event_record_requires_event_sequence():
    """event_sequence must be provided — monotonic per job for replay."""
    from pydantic import ValidationError

    from app.harness.schemas.event import EventIdentity

    with pytest.raises(ValidationError):
        EventIdentity(
            event_id="evt_001",
            job_id="job_001",
            occurred_at="2024-01-15T10:00:00",
            # event_sequence missing
        )


def test_event_record_requires_timing():
    """EventRecord without timing must raise ValidationError."""
    from pydantic import ValidationError

    from app.harness.schemas.event import (
        EventActor,
        EventIdentity,
        EventJobContext,
        EventRecord,
        EventStatus,
        EventType,
    )
    from app.harness.schemas.enums import ActorType, EventResultStatus, JobState

    with pytest.raises(ValidationError):
        EventRecord(
            event_identity=EventIdentity(
                job_id="job_001",
                event_sequence=1,
            ),
            job_context=EventJobContext(
                job_state_at_event=JobState.JOB_CREATED,
                stage_id="job_lifecycle",
            ),
            actor=EventActor(actor_type=ActorType.RUNTIME, actor_name="runtime"),
            event_type=EventType(event_name="job_created", event_category="job_lifecycle"),
            # timing missing
            status=EventStatus(result_status=EventResultStatus.COMPLETED),
        )


# ---------------------------------------------------------------------------
# 3. Representative event type round-trips
# ---------------------------------------------------------------------------

def test_job_created_event_validates():
    from app.harness.schemas.event import EventRecord
    from app.harness.schemas.enums import EventResultStatus, JobState

    data = job_created_event_dict()
    event = EventRecord(**data)
    assert event.event_identity.event_sequence == 1
    assert event.event_type.event_name == "job_created"
    assert event.event_type.event_category == "job_lifecycle"
    assert event.status.result_status == EventResultStatus.COMPLETED
    assert event.job_context.job_state_at_event == JobState.JOB_CREATED


def test_family_detector_completed_event_validates():
    from app.harness.schemas.event import EventRecord
    from app.harness.schemas.enums import ActorType, FamilyBucket

    data = family_detector_completed_event_dict()
    event = EventRecord(**data)
    assert event.job_context.family_bucket == FamilyBucket.SPINE_DEFECTS
    assert event.actor.actor_type == ActorType.AGENT
    assert event.actor.model_name == "claude-sonnet-4-6"
    assert event.tooling.tool_count == 1
    assert event.tooling.tool_failures == 0
    assert len(event.tooling.tool_calls) == 1
    assert event.tooling.tool_calls[0].tool_name == "spine_detector"


def test_review_required_event_validates():
    from app.harness.schemas.event import EventRecord
    from app.harness.schemas.enums import EventResultStatus

    data = review_required_event_dict()
    event = EventRecord(**data)
    assert event.event_type.event_category == "review"
    assert event.status.result_status == EventResultStatus.ESCALATED
    assert event.metadata.ui_visibility == "workspace_visible"


def test_checkpoint_event_validates():
    from app.harness.schemas.event import EventRecord

    data = job_checkpoint_written_event_dict()
    event = EventRecord(**data)
    assert event.output_refs.next_checkpoint_id == "ckpt_002"
    assert event.event_type.event_category == "checkpoint"


def test_job_completed_event_validates():
    from app.harness.schemas.event import EventRecord
    from app.harness.schemas.enums import JobState

    data = job_completed_event_dict()
    event = EventRecord(**data)
    assert event.job_context.job_state_at_event == JobState.JOB_COMPLETED
    assert event.event_identity.event_sequence == 999


# ---------------------------------------------------------------------------
# 4. Monotonic sequencing — sequence is an integer, not a string
# ---------------------------------------------------------------------------

def test_event_sequence_is_integer():
    from app.harness.schemas.event import EventRecord

    data = job_created_event_dict()
    event = EventRecord(**data)
    assert isinstance(event.event_identity.event_sequence, int)


# ---------------------------------------------------------------------------
# 5. Tool calls are compact — no raw trace payload embedded
# ---------------------------------------------------------------------------

def test_tool_call_summary_has_no_raw_payload():
    from app.harness.schemas.event import EventRecord, ToolCallSummary

    data = family_detector_completed_event_dict()
    event = EventRecord(**data)
    call = event.tooling.tool_calls[0]
    assert not hasattr(call, "input_payload"), (
        "ToolCallSummary must not embed raw input_payload — use ToolTrace for that"
    )
    assert not hasattr(call, "output_payload"), (
        "ToolCallSummary must not embed raw output_payload — use ToolTrace for that"
    )


# ---------------------------------------------------------------------------
# 6. Schema round-trip
# ---------------------------------------------------------------------------

def test_event_record_round_trip():
    from app.harness.schemas.event import EventRecord

    data = family_detector_completed_event_dict()
    event = EventRecord(**data)
    serialized = event.model_dump(mode="json")
    event2 = EventRecord(**serialized)
    assert event2.event_identity.event_id == event.event_identity.event_id
    assert event2.event_identity.event_sequence == event.event_identity.event_sequence
