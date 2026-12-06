"""
Tests for Issue #38 — Implement Review Canonicalization Helper Skeleton.

Validates:
1. Machine-only (no review): canonical_source = machine_result, is_pending=False.
2. Completed approved_as_is → human_review_resolution.
3. Completed corrected → human_review_resolution.
4. Completed rejected → human_review_resolution.
5. better_image_requested → is_pending=True, canonical_source=None.
6. unresolved → is_pending=True, canonical_source=None.
7. Machine family_result_id is preserved in all cases.
8. better_image_requested must NOT silently canonicalize the machine result.
9. build_canonicalization_from_packet convenience wrapper.
10. canonicalized_at is set for resolved cases, None for pending.
"""

from __future__ import annotations

import pytest

from app.harness.review.canonicalization import (
    CANONICAL_HUMAN,
    CANONICAL_MACHINE,
    CanonicalSourceRecord,
    build_canonicalization_from_packet,
    resolve_canonicalization,
)


MACHINE_RESULT_ID = "fr-machine-001"
REVIEWED_RESULT_ID = "fr-reviewed-001"


# ---------------------------------------------------------------------------
# 1. Machine-only (no review performed)
# ---------------------------------------------------------------------------

def test_machine_only_gives_machine_canonical():
    record = resolve_canonicalization(
        resolution_status=None,
        machine_family_result_id=MACHINE_RESULT_ID,
    )
    assert record["canonical_source"] == CANONICAL_MACHINE
    assert record["is_pending"] is False


def test_machine_only_uses_machine_family_result_id():
    record = resolve_canonicalization(
        resolution_status=None,
        machine_family_result_id=MACHINE_RESULT_ID,
    )
    assert record["canonical_family_result_id"] == MACHINE_RESULT_ID


def test_machine_only_has_canonicalized_at():
    record = resolve_canonicalization(resolution_status=None)
    assert record["canonicalized_at"] is not None


# ---------------------------------------------------------------------------
# 2. Completed review — approved_as_is
# ---------------------------------------------------------------------------

def test_approved_as_is_gives_human_canonical():
    record = resolve_canonicalization(
        resolution_status="approved_as_is",
        machine_family_result_id=MACHINE_RESULT_ID,
        reviewed_family_result_id=REVIEWED_RESULT_ID,
    )
    assert record["canonical_source"] == CANONICAL_HUMAN
    assert record["is_pending"] is False


def test_approved_as_is_uses_reviewed_id():
    record = resolve_canonicalization(
        resolution_status="approved_as_is",
        machine_family_result_id=MACHINE_RESULT_ID,
        reviewed_family_result_id=REVIEWED_RESULT_ID,
    )
    assert record["canonical_family_result_id"] == REVIEWED_RESULT_ID


# ---------------------------------------------------------------------------
# 3. Completed review — corrected
# ---------------------------------------------------------------------------

def test_corrected_gives_human_canonical():
    record = resolve_canonicalization(
        resolution_status="corrected",
        machine_family_result_id=MACHINE_RESULT_ID,
        reviewed_family_result_id=REVIEWED_RESULT_ID,
    )
    assert record["canonical_source"] == CANONICAL_HUMAN
    assert record["is_pending"] is False
    assert record["canonical_family_result_id"] == REVIEWED_RESULT_ID


# ---------------------------------------------------------------------------
# 4. Completed review — rejected
# ---------------------------------------------------------------------------

def test_rejected_gives_human_canonical():
    record = resolve_canonicalization(
        resolution_status="rejected",
        machine_family_result_id=MACHINE_RESULT_ID,
    )
    assert record["canonical_source"] == CANONICAL_HUMAN
    assert record["is_pending"] is False


# ---------------------------------------------------------------------------
# 5. better_image_requested — must NOT silently canonicalize machine result
# ---------------------------------------------------------------------------

def test_better_image_requested_is_pending():
    record = resolve_canonicalization(
        resolution_status="better_image_requested",
        machine_family_result_id=MACHINE_RESULT_ID,
    )
    assert record["is_pending"] is True


def test_better_image_requested_canonical_source_is_none():
    """v1 design rule: better_image_requested must NOT silently canonicalize machine."""
    record = resolve_canonicalization(
        resolution_status="better_image_requested",
        machine_family_result_id=MACHINE_RESULT_ID,
    )
    assert record["canonical_source"] is None


def test_better_image_requested_no_canonicalized_at():
    record = resolve_canonicalization(
        resolution_status="better_image_requested",
        machine_family_result_id=MACHINE_RESULT_ID,
    )
    assert record["canonicalized_at"] is None


def test_better_image_requested_no_canonical_family_result_id():
    record = resolve_canonicalization(
        resolution_status="better_image_requested",
        machine_family_result_id=MACHINE_RESULT_ID,
    )
    assert record["canonical_family_result_id"] is None


# ---------------------------------------------------------------------------
# 6. Unresolved
# ---------------------------------------------------------------------------

def test_unresolved_is_pending():
    record = resolve_canonicalization(
        resolution_status="unresolved",
        machine_family_result_id=MACHINE_RESULT_ID,
    )
    assert record["is_pending"] is True
    assert record["canonical_source"] is None


# ---------------------------------------------------------------------------
# 7. resolution_status_used tracked for audit trail
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("status,expected_src,expected_pending", [
    (None, CANONICAL_MACHINE, False),
    ("approved_as_is", CANONICAL_HUMAN, False),
    ("corrected", CANONICAL_HUMAN, False),
    ("rejected", CANONICAL_HUMAN, False),
    ("better_image_requested", None, True),
    ("unresolved", None, True),
])
def test_resolution_status_used_recorded(status, expected_src, expected_pending):
    record = resolve_canonicalization(
        resolution_status=status,
        machine_family_result_id=MACHINE_RESULT_ID,
    )
    assert record["resolution_status_used"] == status
    assert record["canonical_source"] == expected_src
    assert record["is_pending"] == expected_pending


# ---------------------------------------------------------------------------
# 8. Notes propagation
# ---------------------------------------------------------------------------

def test_caller_notes_included():
    record = resolve_canonicalization(
        resolution_status=None,
        notes="manual audit override",
    )
    assert "manual audit override" in (record.get("canonicalization_notes") or "")


# ---------------------------------------------------------------------------
# 9. build_canonicalization_from_packet convenience wrapper
# ---------------------------------------------------------------------------

def test_build_from_packet_machine_only():
    packet = {
        "review_resolution": {"resolution_status": None},
        "machine_result_refs": {"family_result_id": MACHINE_RESULT_ID},
    }
    record = build_canonicalization_from_packet(packet)
    assert record["canonical_source"] == CANONICAL_MACHINE
    assert record["canonical_family_result_id"] == MACHINE_RESULT_ID


def test_build_from_packet_corrected():
    packet = {
        "review_resolution": {
            "resolution_status": "corrected",
            "reviewed_family_result_id": REVIEWED_RESULT_ID,
        },
        "machine_result_refs": {"family_result_id": MACHINE_RESULT_ID},
    }
    record = build_canonicalization_from_packet(packet)
    assert record["canonical_source"] == CANONICAL_HUMAN
    assert record["canonical_family_result_id"] == REVIEWED_RESULT_ID


def test_build_from_packet_better_image_requested():
    packet = {
        "review_resolution": {"resolution_status": "better_image_requested"},
        "machine_result_refs": {"family_result_id": MACHINE_RESULT_ID},
    }
    record = build_canonicalization_from_packet(packet)
    assert record["is_pending"] is True
    assert record["canonical_source"] is None


def test_build_from_packet_empty_packet():
    """Empty packet defaults to machine canonical (no review)."""
    record = build_canonicalization_from_packet({})
    assert record["canonical_source"] == CANONICAL_MACHINE
