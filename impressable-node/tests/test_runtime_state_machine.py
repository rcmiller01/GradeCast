"""
Tests for Issue #26 — Scaffold Runtime State Machine Types.

Validates:
1. All 16 JobState values are present in the transition map.
2. Legal transitions match the architecture specification.
3. Illegal transitions are rejected with a clear error.
4. Terminal states have no successors.
5. job_partial_completed is NOT terminal and supports review reentry.
6. Helper functions behave correctly.
"""

from __future__ import annotations

import pytest

from app.harness.schemas.enums import JobState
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

_J = JobState


# ---------------------------------------------------------------------------
# 1. Coverage — all 16 states in the map
# ---------------------------------------------------------------------------

def test_all_16_states_in_transition_map():
    assert len(LEGAL_TRANSITIONS) == 16
    for state in JobState:
        assert state in LEGAL_TRANSITIONS, f"Missing state in transition map: {state}"


# ---------------------------------------------------------------------------
# 2. Legal forward-path transitions
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("from_state,to_state", [
    (_J.JOB_CREATED,                         _J.AWAITING_METADATA_CONFIRMATION),
    (_J.AWAITING_METADATA_CONFIRMATION,       _J.METADATA_RESOLVED),
    (_J.METADATA_RESOLVED,                    _J.SCOUTING_IN_PROGRESS),
    (_J.SCOUTING_IN_PROGRESS,                 _J.ROI_GENERATION_IN_PROGRESS),
    (_J.ROI_GENERATION_IN_PROGRESS,           _J.FAMILY_ROUTING_IN_PROGRESS),
    (_J.FAMILY_ROUTING_IN_PROGRESS,           _J.FAMILY_ANALYSIS_IN_PROGRESS),
    # severity path
    (_J.FAMILY_ANALYSIS_IN_PROGRESS,          _J.SEVERITY_ANALYSIS_IN_PROGRESS),
    # skip-severity path
    (_J.FAMILY_ANALYSIS_IN_PROGRESS,          _J.ADJUDICATION_IN_PROGRESS),
    (_J.SEVERITY_ANALYSIS_IN_PROGRESS,        _J.ADJUDICATION_IN_PROGRESS),
    (_J.ADJUDICATION_IN_PROGRESS,             _J.REPORT_COMPILATION_IN_PROGRESS),
    # review-trigger path
    (_J.REPORT_COMPILATION_IN_PROGRESS,       _J.AWAITING_HUMAN_REVIEW),
    # no-review path
    (_J.REPORT_COMPILATION_IN_PROGRESS,       _J.GRADE_CALCULATION_IN_PROGRESS),
    (_J.AWAITING_HUMAN_REVIEW,                _J.GRADE_CALCULATION_IN_PROGRESS),
    (_J.GRADE_CALCULATION_IN_PROGRESS,        _J.VALUE_CALCULATION_IN_PROGRESS),
    (_J.VALUE_CALCULATION_IN_PROGRESS,        _J.JOB_COMPLETED),
])
def test_legal_forward_path_transition(from_state, to_state):
    assert is_valid_transition(from_state, to_state), (
        f"Expected legal: {from_state.value} → {to_state.value}"
    )


# ---------------------------------------------------------------------------
# 3. job_failed always legal from non-terminal states
# ---------------------------------------------------------------------------

def test_job_failed_always_reachable_from_non_terminal_states():
    non_terminal_non_failed = [
        s for s in JobState
        if s not in TERMINAL_STATES and s != _J.JOB_FAILED
    ]
    for state in non_terminal_non_failed:
        assert is_valid_transition(state, _J.JOB_FAILED), (
            f"job_failed should be reachable from {state.value}"
        )


# ---------------------------------------------------------------------------
# 4. Terminal states have no successors
# ---------------------------------------------------------------------------

def test_terminal_states_have_no_successors():
    for state in TERMINAL_STATES:
        allowed = get_allowed_transitions(state)
        assert len(allowed) == 0, (
            f"Terminal state {state.value} should have no successors, "
            f"but has: {[s.value for s in allowed]}"
        )


def test_job_completed_is_terminal():
    assert is_terminal(_J.JOB_COMPLETED)


def test_job_failed_is_terminal():
    assert is_terminal(_J.JOB_FAILED)


# ---------------------------------------------------------------------------
# 5. job_partial_completed — NOT terminal, review-eligible, reentry-allowed
# ---------------------------------------------------------------------------

def test_job_partial_completed_is_not_terminal():
    assert not is_terminal(_J.JOB_PARTIAL_COMPLETED)


def test_job_partial_completed_can_reenter_via_human_review():
    assert is_valid_transition(_J.JOB_PARTIAL_COMPLETED, _J.AWAITING_HUMAN_REVIEW)


def test_partial_complete_required_tags_present():
    assert PARTIAL_COMPLETE_REQUIRED_TAGS["needs_human_review"] is True
    assert PARTIAL_COMPLETE_REQUIRED_TAGS["reentry_allowed"] is True


def test_awaiting_human_review_is_reentry_eligible():
    assert is_partial_complete_reentry_eligible(_J.AWAITING_HUMAN_REVIEW)


def test_partial_complete_reentry_states_not_empty():
    assert len(PARTIAL_COMPLETE_REENTRY_STATES) > 0


# ---------------------------------------------------------------------------
# 6. assert_legal_transition raises on illegal transitions
# ---------------------------------------------------------------------------

def test_assert_legal_transition_allows_valid():
    assert_legal_transition(_J.JOB_CREATED, _J.AWAITING_METADATA_CONFIRMATION)  # no raise


def test_assert_legal_transition_rejects_backward_skip():
    """Can't jump from job_created straight to family_analysis."""
    with pytest.raises(IllegalStateTransition):
        assert_legal_transition(_J.JOB_CREATED, _J.FAMILY_ANALYSIS_IN_PROGRESS)


def test_assert_legal_transition_rejects_from_terminal():
    """No transitions out of job_completed."""
    with pytest.raises(IllegalStateTransition):
        assert_legal_transition(_J.JOB_COMPLETED, _J.JOB_CREATED)


def test_illegal_transition_error_message_contains_state_names():
    try:
        assert_legal_transition(_J.JOB_CREATED, _J.JOB_COMPLETED)
    except IllegalStateTransition as exc:
        assert "job_created" in str(exc)
        assert "job_completed" in str(exc)


# ---------------------------------------------------------------------------
# 7. get_allowed_transitions returns correct frozenset
# ---------------------------------------------------------------------------

def test_get_allowed_transitions_for_report_compilation():
    allowed = get_allowed_transitions(_J.REPORT_COMPILATION_IN_PROGRESS)
    assert _J.AWAITING_HUMAN_REVIEW in allowed
    assert _J.GRADE_CALCULATION_IN_PROGRESS in allowed
    assert _J.JOB_FAILED in allowed


def test_get_allowed_transitions_for_terminal_is_empty():
    assert get_allowed_transitions(_J.JOB_COMPLETED) == frozenset()
    assert get_allowed_transitions(_J.JOB_FAILED) == frozenset()
