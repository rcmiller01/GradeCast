"""
Tests for Issue #24 — Implement Tool Trace Schema and Storage Contract.

Validates the ToolTrace model:
1. Core structure (trace_id, job_id, event_id, tool_name, status, etc.).
2. Debug-only cost/token fields are optional.
3. Tool traces are separate from event rows (design boundary check).
4. Linkable from events by event_id.
5. Representative tool types validate.
6. Failed trace with error fields works correctly.
"""

from __future__ import annotations

import pytest

from tests.fixtures import (
    failed_tool_trace_dict,
    gcd_lookup_tool_trace_dict,
    vision_model_tool_trace_dict,
)

# Skip when pydantic not installed
pydantic = pytest.importorskip(
    "pydantic",
    reason="pydantic not installed — skipping ToolTrace validation tests",
)


# ---------------------------------------------------------------------------
# 1. Core structure
# ---------------------------------------------------------------------------

def test_tool_trace_has_core_fields():
    from app.harness.schemas.tool_trace import ToolTrace

    required = {
        "tool_trace_id", "job_id", "tool_name", "tool_action", "status",
        "started_at",
    }
    fields = set(ToolTrace.model_fields.keys())
    assert required.issubset(fields), f"Missing core fields: {required - fields}"


def test_tool_trace_debug_fields_are_optional():
    """Cost/token fields are optional — production trace does not require them."""
    from app.harness.schemas.tool_trace import ToolTrace

    optional_debug = {"prompt_tokens", "completion_tokens", "estimated_cost",
                      "input_payload", "output_payload", "model_name"}
    for field_name in optional_debug:
        field = ToolTrace.model_fields.get(field_name)
        assert field is not None, f"Field {field_name!r} missing from ToolTrace"
        assert field.is_required() is False, (
            f"Field {field_name!r} should be optional (debug/dev use only)"
        )


# ---------------------------------------------------------------------------
# 2. Representative tool types
# ---------------------------------------------------------------------------

def test_vision_model_trace_validates():
    from app.harness.schemas.tool_trace import ToolTrace

    data = vision_model_tool_trace_dict()
    trace = ToolTrace(**data)
    assert trace.tool_trace_id == "tt_001"
    assert trace.event_id == "evt_042"
    assert trace.tool_name == "spine_detector"
    assert trace.status == "completed"
    assert trace.latency_ms == 850
    # Debug fields populated
    assert trace.prompt_tokens == 420
    assert trace.estimated_cost == pytest.approx(0.0023)


def test_gcd_lookup_trace_validates():
    """Non-model tool trace — no token usage fields populated."""
    from app.harness.schemas.tool_trace import ToolTrace

    data = gcd_lookup_tool_trace_dict()
    trace = ToolTrace(**data)
    assert trace.tool_name == "gcd_lookup"
    assert trace.status == "completed"
    assert trace.prompt_tokens is None
    assert trace.estimated_cost is None


def test_failed_trace_validates():
    """Failed trace carries error_code and error_message."""
    from app.harness.schemas.tool_trace import ToolTrace

    data = failed_tool_trace_dict()
    trace = ToolTrace(**data)
    assert trace.status == "failed"
    assert trace.error_code == "ARTIFACT_GENERATION_TIMEOUT"
    assert trace.error_message is not None


# ---------------------------------------------------------------------------
# 3. Linkage — trace is separate from EventRecord
# ---------------------------------------------------------------------------

def test_tool_trace_does_not_appear_in_event_record_fields():
    """EventRecord must NOT embed full ToolTrace — only compact summaries."""
    from app.harness.schemas.event import EventRecord

    fields = set(EventRecord.model_fields.keys())
    assert "tool_traces" not in fields, (
        "EventRecord must not embed full ToolTrace objects"
    )
    assert "raw_tool_traces" not in fields


def test_event_tooling_has_no_raw_payload():
    """EventTooling only holds compact ToolCallSummary, not full traces."""
    from app.harness.schemas.event import EventTooling, ToolCallSummary

    tooling_fields = set(EventTooling.model_fields.keys())
    assert "input_payload" not in tooling_fields
    summary_fields = set(ToolCallSummary.model_fields.keys())
    assert "input_payload" not in summary_fields


# ---------------------------------------------------------------------------
# 4. Round-trip
# ---------------------------------------------------------------------------

def test_tool_trace_round_trip():
    from app.harness.schemas.tool_trace import ToolTrace

    data = vision_model_tool_trace_dict()
    trace = ToolTrace(**data)
    serialized = trace.model_dump(mode="json")
    trace2 = ToolTrace(**serialized)
    assert trace2.tool_trace_id == trace.tool_trace_id
    assert trace2.event_id == trace.event_id
    assert trace2.latency_ms == trace.latency_ms
