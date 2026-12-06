"""
harness.persistence.interfaces
================================

Repository/adapter Protocol interfaces for the harness persistence layer.

The runtime depends on these interfaces, never on raw table or ORM code.
This inversion gives us:
- testability (swap in stub adapters)
- replayability (multiple backends possible)
- migration safety (table schema changes isolated behind the interface)
- operational clarity (all persistence reads/writes named and typed)

All method signatures use canonical schema types as contracts so
the interfaces form a typed boundary between the runtime and storage.

Design rules
------------
- Use Protocol (structural subtyping) so implementations only need to
  match the method signatures — no forced inheritance.
- Every method signature must be explicit with typed parameters and
  return types.
- Each interface must be narrow: only the operations the runtime
  actually needs for early scaffolding are included.
- This module must NOT import from harness.runtime, harness.families,
  harness.review, or harness.reporting.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


# ---------------------------------------------------------------------------
# JobRepository
# ---------------------------------------------------------------------------

@runtime_checkable
class JobRepository(Protocol):
    """Persistence interface for canonical job records.

    Methods cover the lifecycle path: create → read → state update → list.
    """

    def create_job(self, job: object) -> str:
        """Persist a new job record and return its job_id.

        Parameters
        ----------
        job:
            A JobRecord instance.

        Returns
        -------
        str
            The persisted job_id.
        """
        ...

    def get_job_by_id(self, job_id: str) -> object | None:
        """Return the JobRecord for job_id, or None if not found."""
        ...

    def update_job_state(self, job_id: str, new_state: str, **fields: object) -> None:
        """Update the top-level state (and optional extra fields) of a job."""
        ...

    def list_jobs_by_state(self, state: str, limit: int = 50) -> list[object]:
        """Return a list of JobRecord objects currently in the given state."""
        ...


# ---------------------------------------------------------------------------
# EventRepository
# ---------------------------------------------------------------------------

@runtime_checkable
class EventRepository(Protocol):
    """Persistence interface for the event log."""

    def append_event(self, event: object) -> str:
        """Persist an event record and return its event_id."""
        ...

    def list_events_by_job(
        self,
        job_id: str,
        *,
        limit: int = 200,
    ) -> list[object]:
        """Return EventRecords for a job, ordered by event_sequence ascending."""
        ...


# ---------------------------------------------------------------------------
# DecisionRepository
# ---------------------------------------------------------------------------

@runtime_checkable
class DecisionRepository(Protocol):
    """Persistence interface for the decision ledger."""

    def append_decision(self, decision: object) -> str:
        """Persist a decision record and return its decision_id."""
        ...

    def list_decisions_by_job(
        self,
        job_id: str,
        *,
        limit: int = 200,
    ) -> list[object]:
        """Return DecisionRecords for a job, ordered by decision_sequence ascending."""
        ...

    def list_decisions_by_subject(
        self,
        job_id: str,
        subject_id: str,
    ) -> list[object]:
        """Return DecisionRecords that acted on the given subject_id."""
        ...


# ---------------------------------------------------------------------------
# ToolTraceRepository
# ---------------------------------------------------------------------------

@runtime_checkable
class ToolTraceRepository(Protocol):
    """Persistence interface for full tool trace records."""

    def write_trace(self, trace: object) -> str:
        """Persist a ToolTrace and return its tool_trace_id."""
        ...

    def list_traces_by_event(self, event_id: str) -> list[object]:
        """Return all ToolTrace records linked to the given event_id."""
        ...

    def list_traces_by_decision(self, decision_id: str) -> list[object]:
        """Return all ToolTrace records linked to the given decision_id."""
        ...


# ---------------------------------------------------------------------------
# FamilyResultRepository
# ---------------------------------------------------------------------------

@runtime_checkable
class FamilyResultRepository(Protocol):
    """Persistence interface for family lane result records."""

    def write_result(self, result: object) -> str:
        """Persist a FamilyResult and return its family_result_id."""
        ...

    def get_result_by_id(self, family_result_id: str) -> object | None:
        """Return a FamilyResult by its id, or None if not found."""
        ...

    def list_results_by_job(self, job_id: str) -> list[object]:
        """Return all FamilyResult records for a job."""
        ...

    def list_results_by_job_and_family(
        self,
        job_id: str,
        family_bucket: str,
    ) -> list[object]:
        """Return FamilyResult records for a job filtered by family_bucket."""
        ...


# ---------------------------------------------------------------------------
# ReviewPacketRepository
# ---------------------------------------------------------------------------

@runtime_checkable
class ReviewPacketRepository(Protocol):
    """Persistence interface for review packet records."""

    def create_packet(self, packet: object) -> str:
        """Persist a ReviewPacket and return its review_packet_id."""
        ...

    def get_packet_by_id(self, review_packet_id: str) -> object | None:
        """Return a ReviewPacket by its id, or None if not found."""
        ...

    def update_packet_status(
        self,
        review_packet_id: str,
        new_status: str,
        **fields: object,
    ) -> None:
        """Update the review_status (and optional extra fields) of a packet."""
        ...

    def list_packets_by_job(self, job_id: str) -> list[object]:
        """Return all ReviewPacket records for a job."""
        ...


# ---------------------------------------------------------------------------
# CheckpointRepository
# ---------------------------------------------------------------------------

@runtime_checkable
class CheckpointRepository(Protocol):
    """Persistence interface for job checkpoint records.

    A checkpoint is an opaque key→payload mapping.  The runtime stores
    what it needs in the payload; the repository only knows about identity
    and ordering.
    """

    def create_checkpoint(
        self,
        job_id: str,
        checkpoint_id: str,
        payload: dict,
    ) -> str:
        """Persist a checkpoint and return its checkpoint_id."""
        ...

    def get_latest_checkpoint(self, job_id: str) -> dict | None:
        """Return the most recent checkpoint payload for a job, or None."""
        ...

    def list_checkpoints_for_job(self, job_id: str) -> list[dict]:
        """Return all checkpoint payloads for a job, ordered by creation."""
        ...
