"""
Tests for Issue #27 — Scaffold Checkpoint Interfaces.

Validates:
1. CheckpointBoundary has all 8 required boundaries.
2. CheckpointPayload TypedDict defines expected fields.
3. CheckpointManager Protocol is runtime_checkable.
4. InMemoryCheckpointManager satisfies CheckpointManager Protocol.
5. create/load/list/restore operations work correctly.
6. Checkpoints for different jobs are isolated.
7. Non-existent checkpoint load returns None.
8. review flags (needs_human_review, reentry_allowed) round-trip in payload.
"""

from __future__ import annotations


# ---------------------------------------------------------------------------
# 1. CheckpointBoundary — 8 required boundaries
# ---------------------------------------------------------------------------

def test_checkpoint_boundary_has_8_values():
    from app.harness.runtime.checkpoint import CheckpointBoundary
    assert len(CheckpointBoundary) == 8


def test_checkpoint_boundary_required_names():
    from app.harness.runtime.checkpoint import CheckpointBoundary
    required = {
        "METADATA_RESOLVED",
        "SCOUTING_COMPLETE",
        "ROI_GENERATION_COMPLETE",
        "FAMILY_ANALYSIS_COMPLETE",
        "SEVERITY_COMPLETE",
        "ADJUDICATION_COMPLETE",
        "HUMAN_REVIEW_COMPLETE",
        "FINAL_PACKAGE_PERSISTED",
    }
    names = {b.name for b in CheckpointBoundary}
    assert required == names


# ---------------------------------------------------------------------------
# 2. CheckpointPayload — TypedDict shape
# ---------------------------------------------------------------------------

def test_checkpoint_payload_is_typeddict():
    from app.harness.runtime.checkpoint import CheckpointPayload
    # TypedDict creates a class; key fields should be in __annotations__
    annotations = CheckpointPayload.__annotations__
    expected_fields = {
        "job_state", "boundary",
        "scout_report_ids", "roi_artifact_ids",
        "family_result_ids", "severity_result_ids", "adjudication_result_ids",
        "stage_completion_markers", "retry_counters",
        "needs_human_review", "reentry_allowed",
        "model_tool_versions",
    }
    assert expected_fields.issubset(set(annotations.keys()))


# ---------------------------------------------------------------------------
# 3. CheckpointManager Protocol — runtime_checkable
# ---------------------------------------------------------------------------

def test_checkpoint_manager_is_runtime_checkable():
    from app.harness.runtime.checkpoint import CheckpointManager, InMemoryCheckpointManager
    mgr = InMemoryCheckpointManager()
    assert isinstance(mgr, CheckpointManager)


def test_checkpoint_manager_protocol_methods():
    from app.harness.runtime.checkpoint import CheckpointManager
    required_methods = {"create_checkpoint", "load_checkpoint", "list_checkpoints", "restore_runtime_state"}
    proto_methods = {
        name for name in dir(CheckpointManager)
        if not name.startswith("_")
    }
    assert required_methods.issubset(proto_methods)


# ---------------------------------------------------------------------------
# 4. InMemoryCheckpointManager — CRUD operations
# ---------------------------------------------------------------------------

def test_create_and_load_checkpoint():
    from app.harness.runtime.checkpoint import CheckpointBoundary, InMemoryCheckpointManager

    mgr = InMemoryCheckpointManager()
    ckpt_id = mgr.create_checkpoint(
        job_id="job_001",
        boundary=CheckpointBoundary.METADATA_RESOLVED.value,
        payload={"job_state": "metadata_resolved", "scout_report_ids": []},
    )
    assert ckpt_id.startswith("ckpt_")
    loaded = mgr.load_checkpoint(ckpt_id)
    assert loaded is not None
    assert loaded["job_id"] == "job_001"
    assert loaded["boundary"] == "metadata_resolved"
    assert loaded["job_state"] == "metadata_resolved"


def test_load_nonexistent_returns_none():
    from app.harness.runtime.checkpoint import InMemoryCheckpointManager

    mgr = InMemoryCheckpointManager()
    assert mgr.load_checkpoint("no_such_ckpt") is None


def test_list_checkpoints_ordered():
    from app.harness.runtime.checkpoint import CheckpointBoundary, InMemoryCheckpointManager

    mgr = InMemoryCheckpointManager()
    boundaries = [
        CheckpointBoundary.METADATA_RESOLVED,
        CheckpointBoundary.SCOUTING_COMPLETE,
        CheckpointBoundary.ROI_GENERATION_COMPLETE,
    ]
    for b in boundaries:
        mgr.create_checkpoint("job_002", b.value, {"job_state": b.value})

    checkpoints = mgr.list_checkpoints("job_002")
    assert len(checkpoints) == 3
    # order must match insertion
    assert checkpoints[0]["boundary"] == CheckpointBoundary.METADATA_RESOLVED.value
    assert checkpoints[1]["boundary"] == CheckpointBoundary.SCOUTING_COMPLETE.value
    assert checkpoints[2]["boundary"] == CheckpointBoundary.ROI_GENERATION_COMPLETE.value


def test_list_checkpoints_empty_for_unknown_job():
    from app.harness.runtime.checkpoint import InMemoryCheckpointManager

    mgr = InMemoryCheckpointManager()
    assert mgr.list_checkpoints("no_such_job") == []


# ---------------------------------------------------------------------------
# 5. Job isolation
# ---------------------------------------------------------------------------

def test_checkpoints_isolated_by_job():
    from app.harness.runtime.checkpoint import CheckpointBoundary, InMemoryCheckpointManager

    mgr = InMemoryCheckpointManager()
    mgr.create_checkpoint("job_A", CheckpointBoundary.SCOUTING_COMPLETE.value, {})
    mgr.create_checkpoint("job_A", CheckpointBoundary.ROI_GENERATION_COMPLETE.value, {})
    mgr.create_checkpoint("job_B", CheckpointBoundary.METADATA_RESOLVED.value, {})

    assert len(mgr.list_checkpoints("job_A")) == 2
    assert len(mgr.list_checkpoints("job_B")) == 1


# ---------------------------------------------------------------------------
# 6. restore_runtime_state
# ---------------------------------------------------------------------------

def test_restore_runtime_state_returns_payload():
    from app.harness.runtime.checkpoint import CheckpointBoundary, InMemoryCheckpointManager

    mgr = InMemoryCheckpointManager()
    ckpt_id = mgr.create_checkpoint(
        job_id="job_003",
        boundary=CheckpointBoundary.FAMILY_ANALYSIS_COMPLETE.value,
        payload={
            "job_state": "family_analysis_in_progress",
            "family_result_ids": ["fr_1", "fr_2"],
            "needs_human_review": False,
            "reentry_allowed": False,
        },
    )
    payload = mgr.restore_runtime_state(ckpt_id)
    assert payload is not None
    assert payload["family_result_ids"] == ["fr_1", "fr_2"]
    assert payload["needs_human_review"] is False


def test_restore_runtime_state_missing_returns_none():
    from app.harness.runtime.checkpoint import InMemoryCheckpointManager

    mgr = InMemoryCheckpointManager()
    assert mgr.restore_runtime_state("ghost_ckpt") is None


# ---------------------------------------------------------------------------
# 7. Review flags in payload
# ---------------------------------------------------------------------------

def test_review_flags_round_trip_in_payload():
    from app.harness.runtime.checkpoint import CheckpointBoundary, InMemoryCheckpointManager

    mgr = InMemoryCheckpointManager()
    ckpt_id = mgr.create_checkpoint(
        job_id="job_partial",
        boundary=CheckpointBoundary.ADJUDICATION_COMPLETE.value,
        payload={
            "job_state": "job_partial_completed",
            "needs_human_review": True,
            "reentry_allowed": True,
        },
    )
    payload = mgr.restore_runtime_state(ckpt_id)
    assert payload["needs_human_review"] is True
    assert payload["reentry_allowed"] is True


# ---------------------------------------------------------------------------
# 8. Unique checkpoint_ids
# ---------------------------------------------------------------------------

def test_unique_checkpoint_ids():
    from app.harness.runtime.checkpoint import CheckpointBoundary, InMemoryCheckpointManager

    mgr = InMemoryCheckpointManager()
    ids = [
        mgr.create_checkpoint("job_99", CheckpointBoundary.METADATA_RESOLVED.value, {})
        for _ in range(50)
    ]
    assert len(set(ids)) == 50, "checkpoint_ids must be unique"
