"""
harness.persistence.stub_adapters
===================================

In-memory stub implementations of all persistence interfaces.

These stubs are intended for:
- unit tests (swap in a stub instead of a real DB connection)
- early integration scaffolding before DB tables exist
- replay and simulation scenarios

Design rules
------------
- Stubs are pure-Python; no DB, no ORM, no Pydantic required.
- Each stub fully satisfies its interface using dict-based in-memory stores.
- Stubs raise clear errors for missing records so tests get useful failures.
- This module must NOT be used in production code.
"""

from __future__ import annotations

from typing import Any


class InMemoryJobRepository:
    """In-memory stub for JobRepository."""

    def __init__(self) -> None:
        self._store: dict[str, Any] = {}

    def create_job(self, job: Any) -> str:
        job_id = _get_id(job, "job_id", "job_identity")
        self._store[job_id] = job
        return job_id

    def get_job_by_id(self, job_id: str) -> Any | None:
        return self._store.get(job_id)

    def update_job_state(self, job_id: str, new_state: str, **fields: Any) -> None:
        if job_id not in self._store:
            raise KeyError(f"Job {job_id!r} not found in stub store")
        # For dict records, update nested state; for Pydantic objects, store as-is label
        record = self._store[job_id]
        if isinstance(record, dict):
            record.setdefault("job_status", {})["state"] = new_state
            record["job_status"].update(fields)
        # Pydantic models are immutable; caller must rebuild and re-store.

    def list_jobs_by_state(self, state: str, limit: int = 50) -> list[Any]:
        results = []
        for record in self._store.values():
            if isinstance(record, dict):
                job_state = record.get("job_status", {}).get("state")
            else:
                job_state = getattr(getattr(record, "job_status", None), "state", None)
                if hasattr(job_state, "value"):
                    job_state = job_state.value
            if job_state == state:
                results.append(record)
            if len(results) >= limit:
                break
        return results


class InMemoryEventRepository:
    """In-memory stub for EventRepository."""

    def __init__(self) -> None:
        self._store: dict[str, Any] = {}  # event_id → record
        self._job_index: dict[str, list[str]] = {}  # job_id → [event_ids ordered]

    def append_event(self, event: Any) -> str:
        event_id, job_id = _get_event_keys(event)
        self._store[event_id] = event
        self._job_index.setdefault(job_id, []).append(event_id)
        return event_id

    def list_events_by_job(self, job_id: str, *, limit: int = 200) -> list[Any]:
        ids = self._job_index.get(job_id, [])[:limit]
        return [self._store[eid] for eid in ids if eid in self._store]


class InMemoryDecisionRepository:
    """In-memory stub for DecisionRepository."""

    def __init__(self) -> None:
        self._store: dict[str, Any] = {}
        self._job_index: dict[str, list[str]] = {}

    def append_decision(self, decision: Any) -> str:
        dec_id = _get_nested_field(decision, "decision_id", "decision_identity")
        job_id = _get_nested_field(decision, "job_id", "decision_identity")
        self._store[dec_id] = decision
        self._job_index.setdefault(job_id, []).append(dec_id)
        return dec_id

    def list_decisions_by_job(self, job_id: str, *, limit: int = 200) -> list[Any]:
        ids = self._job_index.get(job_id, [])[:limit]
        return [self._store[did] for did in ids if did in self._store]

    def list_decisions_by_subject(self, job_id: str, subject_id: str) -> list[Any]:
        results = []
        for decision in self.list_decisions_by_job(job_id):
            if isinstance(decision, dict):
                sid = decision.get("decision_subject", {}).get("subject_id")
            else:
                sid = getattr(getattr(decision, "decision_subject", None), "subject_id", None)
            if sid == subject_id:
                results.append(decision)
        return results


class InMemoryToolTraceRepository:
    """In-memory stub for ToolTraceRepository."""

    def __init__(self) -> None:
        self._store: dict[str, Any] = {}
        self._event_index: dict[str, list[str]] = {}

    def write_trace(self, trace: Any) -> str:
        trace_id = _get_id(trace, "tool_trace_id")
        event_id = _get_optional_field(trace, "event_id")
        self._store[trace_id] = trace
        if event_id:
            self._event_index.setdefault(event_id, []).append(trace_id)
        return trace_id

    def list_traces_by_event(self, event_id: str) -> list[Any]:
        ids = self._event_index.get(event_id, [])
        return [self._store[tid] for tid in ids if tid in self._store]

    def list_traces_by_decision(self, decision_id: str) -> list[Any]:
        # Stub: scan for decision_id match in stored traces
        results = []
        for trace in self._store.values():
            trace_decision = _get_optional_field(trace, "decision_id")
            if trace_decision == decision_id:
                results.append(trace)
        return results


class InMemoryFamilyResultRepository:
    """In-memory stub for FamilyResultRepository."""

    def __init__(self) -> None:
        self._store: dict[str, Any] = {}
        self._job_index: dict[str, list[str]] = {}

    def write_result(self, result: Any) -> str:
        result_id = _get_nested_field(result, "family_result_id", "result_identity")
        job_id = _get_nested_field(result, "job_id", "result_identity")
        self._store[result_id] = result
        self._job_index.setdefault(job_id, []).append(result_id)
        return result_id

    def get_result_by_id(self, family_result_id: str) -> Any | None:
        return self._store.get(family_result_id)

    def list_results_by_job(self, job_id: str) -> list[Any]:
        ids = self._job_index.get(job_id, [])
        return [self._store[rid] for rid in ids if rid in self._store]

    def list_results_by_job_and_family(self, job_id: str, family_bucket: str) -> list[Any]:
        results = []
        for result in self.list_results_by_job(job_id):
            if isinstance(result, dict):
                bucket = result.get("family_scope", {}).get("family_bucket")
            else:
                scope = getattr(result, "family_scope", None)
                bucket = getattr(scope, "family_bucket", None)
                if hasattr(bucket, "value"):
                    bucket = bucket.value
            if bucket == family_bucket:
                results.append(result)
        return results


class InMemoryReviewPacketRepository:
    """In-memory stub for ReviewPacketRepository."""

    def __init__(self) -> None:
        self._store: dict[str, Any] = {}
        self._job_index: dict[str, list[str]] = {}

    def create_packet(self, packet: Any) -> str:
        packet_id = _get_nested_field(packet, "review_packet_id", "review_packet_identity")
        job_id = _get_nested_field(packet, "job_id", "review_packet_identity")
        self._store[packet_id] = packet
        self._job_index.setdefault(job_id, []).append(packet_id)
        return packet_id

    def get_packet_by_id(self, review_packet_id: str) -> Any | None:
        return self._store.get(review_packet_id)

    def update_packet_status(
        self,
        review_packet_id: str,
        new_status: str,
        **fields: Any,
    ) -> None:
        if review_packet_id not in self._store:
            raise KeyError(f"ReviewPacket {review_packet_id!r} not found")
        record = self._store[review_packet_id]
        if isinstance(record, dict):
            record.setdefault("review_workflow", {})["review_status"] = new_status
            record["review_workflow"].update(fields)

    def list_packets_by_job(self, job_id: str) -> list[Any]:
        ids = self._job_index.get(job_id, [])
        return [self._store[pid] for pid in ids if pid in self._store]


class InMemoryCheckpointRepository:
    """In-memory stub for CheckpointRepository."""

    def __init__(self) -> None:
        self._store: dict[str, dict] = {}          # checkpoint_id → payload
        self._job_index: dict[str, list[str]] = {}  # job_id → [checkpoint_ids]

    def create_checkpoint(self, job_id: str, checkpoint_id: str, payload: dict) -> str:
        entry = {"job_id": job_id, "checkpoint_id": checkpoint_id, **payload}
        self._store[checkpoint_id] = entry
        self._job_index.setdefault(job_id, []).append(checkpoint_id)
        return checkpoint_id

    def get_latest_checkpoint(self, job_id: str) -> dict | None:
        ids = self._job_index.get(job_id, [])
        if not ids:
            return None
        return self._store.get(ids[-1])

    def list_checkpoints_for_job(self, job_id: str) -> list[dict]:
        ids = self._job_index.get(job_id, [])
        return [self._store[cid] for cid in ids if cid in self._store]


# ---------------------------------------------------------------------------
# Convenience container
# ---------------------------------------------------------------------------

class InMemoryPersistenceBundle:
    """All 7 in-memory repositories bundled for test injection."""

    def __init__(self) -> None:
        self.jobs = InMemoryJobRepository()
        self.events = InMemoryEventRepository()
        self.decisions = InMemoryDecisionRepository()
        self.tool_traces = InMemoryToolTraceRepository()
        self.family_results = InMemoryFamilyResultRepository()
        self.review_packets = InMemoryReviewPacketRepository()
        self.checkpoints = InMemoryCheckpointRepository()


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _get_id(obj: Any, field: str, nested: str | None = None) -> str:
    if isinstance(obj, dict):
        if nested:
            return str(obj[nested][field])
        return str(obj[field])
    if nested:
        return str(getattr(getattr(obj, nested), field))
    return str(getattr(obj, field))


def _get_nested_field(obj: Any, field: str, nested: str) -> str:
    return _get_id(obj, field, nested)


def _get_optional_field(obj: Any, field: str) -> str | None:
    if isinstance(obj, dict):
        return obj.get(field)
    return getattr(obj, field, None)


def _get_event_keys(event: Any) -> tuple[str, str]:
    event_id = _get_nested_field(event, "event_id", "event_identity")
    job_id = _get_nested_field(event, "job_id", "event_identity")
    return event_id, job_id
