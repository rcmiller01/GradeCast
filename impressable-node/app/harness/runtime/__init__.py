"""
harness.runtime
===============

Top-level job graph and legal state transition ownership.

Responsibilities
----------------
- Job lifecycle orchestration
- Legal state transition rules and enforcement
- Stage execution coordination
- Checkpoint orchestration (interface ownership, not storage)
- Queueing and runtime scheduling hooks
- Retry and failure handling policy
- Review routing triggers
- Final stage readiness checks
- Subgraph invocation for family lanes

Non-responsibilities
--------------------
- Direct grading logic
- Direct valuation logic
- Raw DB implementation details
- Final report presentation logic

Design rule
-----------
The runtime owns the workflow backbone.
Agents and family lanes make bounded judgments inside runtime-owned stages.
No agent may unilaterally override runtime guardrails or legal state transitions.
"""

from app.harness.runtime.state_machine import (
    LEGAL_TRANSITIONS,
    PARTIAL_COMPLETE_REQUIRED_TAGS,
    PARTIAL_COMPLETE_REENTRY_STATES,
    TERMINAL_STATES,
    IllegalStateTransition,
    assert_legal_transition,
    get_allowed_transitions,
    is_partial_complete_reentry_eligible,
    is_terminal,
    is_valid_transition,
)
from app.harness.runtime.checkpoint import (
    CheckpointBoundary,
    CheckpointManager,
    CheckpointPayload,
    InMemoryCheckpointManager,
)
from app.harness.runtime.family_lane_runtime import (
    FamilyLaneRuntime,
    ViewLaneOutcome,
    family_bucket_for_class,
)

__all__ = [
    # State machine
    "LEGAL_TRANSITIONS",
    "TERMINAL_STATES",
    "PARTIAL_COMPLETE_REQUIRED_TAGS",
    "PARTIAL_COMPLETE_REENTRY_STATES",
    "IllegalStateTransition",
    "assert_legal_transition",
    "get_allowed_transitions",
    "is_valid_transition",
    "is_terminal",
    "is_partial_complete_reentry_eligible",
    # Checkpoint
    "CheckpointBoundary",
    "CheckpointPayload",
    "CheckpointManager",
    "InMemoryCheckpointManager",
    "FamilyLaneRuntime",
    "ViewLaneOutcome",
    "family_bucket_for_class",
]
