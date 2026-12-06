"""
Tests for Issue #25 — Create Persistence Interface Layer.

Validates:
1. All 7 Protocol interfaces are importable and runtime-checkable.
2. All 7 InMemory stubs satisfy their respective Protocol.
3. InMemoryPersistenceBundle bundles all 7.
4. Core CRUD operations work on stub adapters (dict records).
5. Stubs raise clear errors for missing records.
"""

from __future__ import annotations


# ---------------------------------------------------------------------------
# 1. Interface imports
# ---------------------------------------------------------------------------

def test_all_7_interfaces_importable():
    from app.harness.persistence.interfaces import (
        CheckpointRepository,
        DecisionRepository,
        EventRepository,
        FamilyResultRepository,
        JobRepository,
        ReviewPacketRepository,
        ToolTraceRepository,
    )
    interfaces = [
        JobRepository, EventRepository, DecisionRepository,
        ToolTraceRepository, FamilyResultRepository,
        ReviewPacketRepository, CheckpointRepository,
    ]
    assert len(interfaces) == 7


# ---------------------------------------------------------------------------
# 2. Stubs satisfy their Protocols
# ---------------------------------------------------------------------------

def test_stub_adapters_satisfy_protocols():
    from app.harness.persistence.interfaces import (
        CheckpointRepository,
        DecisionRepository,
        EventRepository,
        FamilyResultRepository,
        JobRepository,
        ReviewPacketRepository,
        ToolTraceRepository,
    )
    from app.harness.persistence.stub_adapters import (
        InMemoryCheckpointRepository,
        InMemoryDecisionRepository,
        InMemoryEventRepository,
        InMemoryFamilyResultRepository,
        InMemoryJobRepository,
        InMemoryReviewPacketRepository,
        InMemoryToolTraceRepository,
    )

    pairs = [
        (InMemoryJobRepository(), JobRepository),
        (InMemoryEventRepository(), EventRepository),
        (InMemoryDecisionRepository(), DecisionRepository),
        (InMemoryToolTraceRepository(), ToolTraceRepository),
        (InMemoryFamilyResultRepository(), FamilyResultRepository),
        (InMemoryReviewPacketRepository(), ReviewPacketRepository),
        (InMemoryCheckpointRepository(), CheckpointRepository),
    ]
    for stub, protocol in pairs:
        assert isinstance(stub, protocol), (
            f"{type(stub).__name__} does not satisfy {protocol.__name__}"
        )


# ---------------------------------------------------------------------------
# 3. Bundle
# ---------------------------------------------------------------------------

def test_persistence_bundle_has_all_7_repos():
    from app.harness.persistence.stub_adapters import InMemoryPersistenceBundle

    bundle = InMemoryPersistenceBundle()
    assert hasattr(bundle, "jobs")
    assert hasattr(bundle, "events")
    assert hasattr(bundle, "decisions")
    assert hasattr(bundle, "tool_traces")
    assert hasattr(bundle, "family_results")
    assert hasattr(bundle, "review_packets")
    assert hasattr(bundle, "checkpoints")


# ---------------------------------------------------------------------------
# 4. JobRepository stub CRUD
# ---------------------------------------------------------------------------

def test_job_repo_create_and_get():
    from app.harness.persistence.stub_adapters import InMemoryJobRepository

    repo = InMemoryJobRepository()
    job = {"job_identity": {"job_id": "job_001"}, "job_status": {"state": "job_created"}}
    returned_id = repo.create_job(job)
    assert returned_id == "job_001"
    fetched = repo.get_job_by_id("job_001")
    assert fetched is job


def test_job_repo_get_missing_returns_none():
    from app.harness.persistence.stub_adapters import InMemoryJobRepository

    repo = InMemoryJobRepository()
    assert repo.get_job_by_id("no_such_job") is None


def test_job_repo_update_state():
    from app.harness.persistence.stub_adapters import InMemoryJobRepository

    repo = InMemoryJobRepository()
    job = {"job_identity": {"job_id": "job_002"}, "job_status": {"state": "job_created"}}
    repo.create_job(job)
    repo.update_job_state("job_002", "families_started")
    fetched = repo.get_job_by_id("job_002")
    assert fetched["job_status"]["state"] == "families_started"


def test_job_repo_update_missing_raises():
    from app.harness.persistence.stub_adapters import InMemoryJobRepository

    repo = InMemoryJobRepository()
    try:
        repo.update_job_state("ghost_job", "families_started")
        assert False, "Expected KeyError"
    except KeyError:
        pass


def test_job_repo_list_by_state():
    from app.harness.persistence.stub_adapters import InMemoryJobRepository

    repo = InMemoryJobRepository()
    for i in range(3):
        repo.create_job({
            "job_identity": {"job_id": f"job_{i}"},
            "job_status": {"state": "families_started"},
        })
    repo.create_job({
        "job_identity": {"job_id": "job_done"},
        "job_status": {"state": "job_completed"},
    })
    started = repo.list_jobs_by_state("families_started")
    assert len(started) == 3
    completed = repo.list_jobs_by_state("job_completed")
    assert len(completed) == 1


# ---------------------------------------------------------------------------
# 5. EventRepository stub
# ---------------------------------------------------------------------------

def test_event_repo_append_and_list():
    from app.harness.persistence.stub_adapters import InMemoryEventRepository

    repo = InMemoryEventRepository()
    for i in range(3):
        repo.append_event({
            "event_identity": {"event_id": f"evt_{i}", "job_id": "job_A"},
        })
    events = repo.list_events_by_job("job_A")
    assert len(events) == 3


def test_event_repo_list_empty_for_unknown_job():
    from app.harness.persistence.stub_adapters import InMemoryEventRepository

    repo = InMemoryEventRepository()
    assert repo.list_events_by_job("no_such_job") == []


# ---------------------------------------------------------------------------
# 6. DecisionRepository stub
# ---------------------------------------------------------------------------

def test_decision_repo_append_and_list():
    from app.harness.persistence.stub_adapters import InMemoryDecisionRepository

    repo = InMemoryDecisionRepository()
    repo.append_decision({
        "decision_identity": {"decision_id": "dec_001", "job_id": "job_X"},
        "decision_subject": {"subject_id": "page_1"},
    })
    decisions = repo.list_decisions_by_job("job_X")
    assert len(decisions) == 1


def test_decision_repo_filter_by_subject():
    from app.harness.persistence.stub_adapters import InMemoryDecisionRepository

    repo = InMemoryDecisionRepository()
    for page in ["page_1", "page_2", "page_1"]:
        import uuid
        repo.append_decision({
            "decision_identity": {"decision_id": str(uuid.uuid4()), "job_id": "job_Y"},
            "decision_subject": {"subject_id": page},
        })
    page1_decisions = repo.list_decisions_by_subject("job_Y", "page_1")
    assert len(page1_decisions) == 2


# ---------------------------------------------------------------------------
# 7. CheckpointRepository stub
# ---------------------------------------------------------------------------

def test_checkpoint_repo_create_and_get_latest():
    from app.harness.persistence.stub_adapters import InMemoryCheckpointRepository

    repo = InMemoryCheckpointRepository()
    repo.create_checkpoint("job_Z", "ckpt_1", {"step": "families_started"})
    repo.create_checkpoint("job_Z", "ckpt_2", {"step": "families_complete"})
    latest = repo.get_latest_checkpoint("job_Z")
    assert latest is not None
    assert latest["step"] == "families_complete"


def test_checkpoint_repo_list_returns_ordered():
    from app.harness.persistence.stub_adapters import InMemoryCheckpointRepository

    repo = InMemoryCheckpointRepository()
    for i in range(4):
        repo.create_checkpoint("job_W", f"ckpt_{i}", {"seq": i})
    checkpoints = repo.list_checkpoints_for_job("job_W")
    assert len(checkpoints) == 4
    seqs = [c["seq"] for c in checkpoints]
    assert seqs == sorted(seqs)


def test_checkpoint_repo_no_checkpoints_returns_none():
    from app.harness.persistence.stub_adapters import InMemoryCheckpointRepository

    repo = InMemoryCheckpointRepository()
    assert repo.get_latest_checkpoint("nonexistent_job") is None


# ---------------------------------------------------------------------------
# 8. ToolTraceRepository stub
# ---------------------------------------------------------------------------

def test_tool_trace_repo_write_and_list_by_event():
    from app.harness.persistence.stub_adapters import InMemoryToolTraceRepository

    repo = InMemoryToolTraceRepository()
    repo.write_trace({"tool_trace_id": "tt_1", "event_id": "evt_10"})
    repo.write_trace({"tool_trace_id": "tt_2", "event_id": "evt_10"})
    repo.write_trace({"tool_trace_id": "tt_3", "event_id": "evt_99"})
    traces = repo.list_traces_by_event("evt_10")
    assert len(traces) == 2


# ---------------------------------------------------------------------------
# 9. ReviewPacketRepository stub
# ---------------------------------------------------------------------------

def test_review_packet_repo_create_and_update_status():
    from app.harness.persistence.stub_adapters import InMemoryReviewPacketRepository

    repo = InMemoryReviewPacketRepository()
    packet = {
        "review_packet_identity": {"review_packet_id": "rp_1", "job_id": "job_R"},
        "review_workflow": {"review_status": "pending"},
    }
    repo.create_packet(packet)
    repo.update_packet_status("rp_1", "under_review")
    fetched = repo.get_packet_by_id("rp_1")
    assert fetched["review_workflow"]["review_status"] == "under_review"


def test_review_packet_repo_update_missing_raises():
    from app.harness.persistence.stub_adapters import InMemoryReviewPacketRepository

    repo = InMemoryReviewPacketRepository()
    try:
        repo.update_packet_status("ghost_packet", "under_review")
        assert False, "Expected KeyError"
    except KeyError:
        pass
