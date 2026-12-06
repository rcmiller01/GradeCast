"""
harness.runtime.state_machine
==============================

Legal state transitions for the GradeCast agent harness job lifecycle.

The runtime graph owns which transitions are allowed. Agents make bounded
local judgments inside stages but do NOT own the overall job lifecycle.
Illegal transitions are rejected by ``assert_legal_transition``.

Design rules
------------
- The transition map is a plain dict — easy to inspect, test, and serialise.
- ``job_partial_completed`` is NOT a terminal state; it is review-eligible
  and reentry-allowed (it may resume at ``awaiting_human_review``).
- ``job_failed`` is always a legal successor from any non-terminal state.
- This module must NOT import from harness.persistence, harness.review, or
  harness.families.
"""

from __future__ import annotations

from app.harness.schemas.enums import JobState

# ---------------------------------------------------------------------------
# Legal transition map
# ---------------------------------------------------------------------------
# Each key maps to the set of states that are legal successors.
# job_failed is always legal from any non-terminal state (handled at runtime).

_J = JobState  # short alias

LEGAL_TRANSITIONS: dict[JobState, frozenset[JobState]] = {
    _J.JOB_CREATED: frozenset({
        _J.AWAITING_METADATA_CONFIRMATION,
        _J.JOB_FAILED,
    }),
    _J.AWAITING_METADATA_CONFIRMATION: frozenset({
        _J.METADATA_RESOLVED,
        _J.JOB_FAILED,
    }),
    _J.METADATA_RESOLVED: frozenset({
        _J.SCOUTING_IN_PROGRESS,
        _J.JOB_FAILED,
    }),
    _J.SCOUTING_IN_PROGRESS: frozenset({
        _J.ROI_GENERATION_IN_PROGRESS,
        _J.JOB_FAILED,
    }),
    _J.ROI_GENERATION_IN_PROGRESS: frozenset({
        _J.FAMILY_ROUTING_IN_PROGRESS,
        _J.JOB_FAILED,
    }),
    _J.FAMILY_ROUTING_IN_PROGRESS: frozenset({
        _J.FAMILY_ANALYSIS_IN_PROGRESS,
        _J.JOB_FAILED,
    }),
    _J.FAMILY_ANALYSIS_IN_PROGRESS: frozenset({
        # conditional: ≥1 approved existence → severity analysis
        _J.SEVERITY_ANALYSIS_IN_PROGRESS,
        # no severity-eligible findings → skip severity, go straight to adjudication
        _J.ADJUDICATION_IN_PROGRESS,
        _J.JOB_FAILED,
        _J.JOB_PARTIAL_COMPLETED,
    }),
    _J.SEVERITY_ANALYSIS_IN_PROGRESS: frozenset({
        _J.ADJUDICATION_IN_PROGRESS,
        _J.JOB_FAILED,
        _J.JOB_PARTIAL_COMPLETED,
    }),
    _J.ADJUDICATION_IN_PROGRESS: frozenset({
        _J.REPORT_COMPILATION_IN_PROGRESS,
        _J.JOB_FAILED,
        _J.JOB_PARTIAL_COMPLETED,
    }),
    _J.REPORT_COMPILATION_IN_PROGRESS: frozenset({
        # review triggers present → human review
        _J.AWAITING_HUMAN_REVIEW,
        # no review blockers → straight to grade calculation
        _J.GRADE_CALCULATION_IN_PROGRESS,
        _J.JOB_FAILED,
        _J.JOB_PARTIAL_COMPLETED,
    }),
    _J.AWAITING_HUMAN_REVIEW: frozenset({
        _J.GRADE_CALCULATION_IN_PROGRESS,
        _J.JOB_FAILED,
        _J.JOB_PARTIAL_COMPLETED,
    }),
    _J.GRADE_CALCULATION_IN_PROGRESS: frozenset({
        _J.VALUE_CALCULATION_IN_PROGRESS,
        _J.JOB_FAILED,
        _J.JOB_PARTIAL_COMPLETED,
    }),
    _J.VALUE_CALCULATION_IN_PROGRESS: frozenset({
        _J.JOB_COMPLETED,
        _J.JOB_FAILED,
        _J.JOB_PARTIAL_COMPLETED,
    }),
    # Terminal states — no successors
    _J.JOB_COMPLETED: frozenset(),
    _J.JOB_FAILED: frozenset(),
    # Partial-complete is NOT terminal: review reentry is allowed
    _J.JOB_PARTIAL_COMPLETED: frozenset({
        _J.AWAITING_HUMAN_REVIEW,
        _J.JOB_FAILED,
    }),
}

# ---------------------------------------------------------------------------
# State categories
# ---------------------------------------------------------------------------

TERMINAL_STATES: frozenset[JobState] = frozenset({
    _J.JOB_COMPLETED,
    _J.JOB_FAILED,
})

#: States from which no forward progress is possible without human input
REVIEW_ELIGIBLE_STATES: frozenset[JobState] = frozenset({
    _J.AWAITING_HUMAN_REVIEW,
    _J.JOB_PARTIAL_COMPLETED,
})

#: job_partial_completed may re-enter the active workflow via human review
PARTIAL_COMPLETE_REENTRY_STATES: frozenset[JobState] = frozenset({
    _J.AWAITING_HUMAN_REVIEW,
})

#: Required metadata tags that MUST be set when a job enters JOB_PARTIAL_COMPLETED
PARTIAL_COMPLETE_REQUIRED_TAGS: dict[str, bool] = {
    "needs_human_review": True,
    "reentry_allowed": True,
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class IllegalStateTransition(ValueError):
    """Raised when a requested state transition is not in LEGAL_TRANSITIONS."""

    def __init__(self, from_state: JobState, to_state: JobState) -> None:
        allowed = {s.value for s in LEGAL_TRANSITIONS.get(from_state, frozenset())}
        super().__init__(
            f"Illegal transition: {from_state.value!r} → {to_state.value!r}. "
            f"Allowed successors: {sorted(allowed) or '(none — terminal state)'}"
        )
        self.from_state = from_state
        self.to_state = to_state


def get_allowed_transitions(state: JobState) -> frozenset[JobState]:
    """Return the set of legal successor states for *state*."""
    return LEGAL_TRANSITIONS.get(state, frozenset())


def is_valid_transition(from_state: JobState, to_state: JobState) -> bool:
    """Return True if *from_state* → *to_state* is a legal transition."""
    return to_state in LEGAL_TRANSITIONS.get(from_state, frozenset())


def assert_legal_transition(from_state: JobState, to_state: JobState) -> None:
    """Raise ``IllegalStateTransition`` if the transition is not legal.

    Parameters
    ----------
    from_state:
        Current job state.
    to_state:
        Requested next state.

    Raises
    ------
    IllegalStateTransition
        If the transition is not in ``LEGAL_TRANSITIONS``.
    """
    if not is_valid_transition(from_state, to_state):
        raise IllegalStateTransition(from_state, to_state)


def is_terminal(state: JobState) -> bool:
    """Return True if *state* is a terminal state (no successors)."""
    return state in TERMINAL_STATES


def is_partial_complete_reentry_eligible(state: JobState) -> bool:
    """Return True if *state* may re-enter the workflow from JOB_PARTIAL_COMPLETED."""
    return state in PARTIAL_COMPLETE_REENTRY_STATES
