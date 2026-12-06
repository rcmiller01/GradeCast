"""
harness.schemas.tool_trace
==========================

Tool trace schema — detailed records of individual tool invocations.

ToolTrace records live separately from events so that the event log
remains compact.  They are referenced by id from EventTooling and
persist for debugging, evaluation, and cost analysis.

Design rules
------------
- Compact summaries belong in EventTooling (see event.py).
- Full raw payloads live here when needed.
- This module must NOT import from harness.runtime, harness.families,
  harness.review, harness.persistence, or harness.reporting.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.harness.schemas._version import TOOL_TRACE_SCHEMA_VERSION


class ToolTrace(BaseModel):
    """Full record of a single tool invocation.

    Referenced by id from EventTooling.tool_calls when detailed
    tracing is required.
    """

    tool_trace_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    job_id: str
    event_id: str | None = None  # back-link to the parent event

    tool_name: str
    tool_action: str
    tool_version: str | None = None

    input_payload: dict[str, Any] | None = None
    output_payload: dict[str, Any] | None = None

    status: str  # completed | failed | timeout | cancelled
    error_code: str | None = None
    error_message: str | None = None

    started_at: datetime = Field(default_factory=datetime.utcnow)
    completed_at: datetime | None = None
    latency_ms: int | None = None

    model_name: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    estimated_cost: float | None = None

    schema_version: str = TOOL_TRACE_SCHEMA_VERSION
