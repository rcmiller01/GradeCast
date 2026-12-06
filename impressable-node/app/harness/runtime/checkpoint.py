"""
harness.runtime.checkpoint
===========================

Checkpoint contract owned by the harness runtime layer.

Runtime defines *what* a checkpoint captures; persistence provides storage.
This module contains:

- ``CheckpointBoundary`` — 8 required checkpoint moments in the job lifecycle
- ``CheckpointPayload`` — TypedDict describing the structured checkpoint payload
- ``CheckpointManager`` — ``@runtime_checkable`` Protocol that runtime callers
  depend on (implementations live in persistence or test stubs)
- ``InMemoryCheckpointManager`` — lightweight in-memory implementation for
  unit tests and early integration scaffolding

Design rules
------------
- This module must NOT import from harness.persistence (reversed dependency).
  Persistence adapters implement ``CheckpointManager``, not the other way.
- ``CheckpointPayload`` uses TypedDict (stdlib) to stay pydantic-free and
  still give type-checker support.
- ``restore_runtime_state`` returns the raw payload dict; full resume engine
  orchestration is out of scope for this module.
- This module must NOT be used to persist to real storage in production;
  use a persistence adapter that satisfies ``CheckpointManager``.
"""

from __future__ import annotations

import uuid
from enum import Enum
from typing import Protocol, TypedDict, runtime_checkable


# ---------------------------------------------------------------------------
# CheckpointBoundary — 8 required checkpoint moments
# ---------------------------------------------------------------------------

class CheckpointBoundary(str, Enum):
    """Required checkpoint boundaries as defined by the runtime state-graph spec.

    A checkpoint MUST be written after each of these boundary transitions.
    """

    METADATA_RESOLVED = "metadata_resolved"
    SCOUTING_COMPLETE = "scouting_complete"
    ROI_GENERATION_COMPLETE = "roi_generation_complete"
    FAMILY_ANALYSIS_COMPLETE = "family_analysis_complete"
    SEVERITY_COMPLETE = "severity_complete"
    ADJUDICATION_COMPLETE = "adjudication_complete"
    HUMAN_REVIEW_COMPLETE = "human_review_complete"
    FINAL_PACKAGE_PERSISTED = "final_package_persisted"


# ---------------------------------------------------------------------------
# CheckpointPayload — typed payload shape
# ---------------------------------------------------------------------------

class CheckpointPayload(TypedDict, total=False):
    """Structured payload stored inside a checkpoint record.

    All fields are optional (total=False) so callers may build payloads
    incrementally; at runtime, the fields present at each boundary are
    documented in the runtime state-graph spec.
    """

    # Job state at checkpoint creation time (``JobState.value`` string)
    job_state: str

    # Which boundary this checkpoint captures
    boundary: str

    # Artifact references captured at this boundary
    scout_report_ids: list[str]
    roi_artifact_ids: list[str]
    family_result_ids: list[str]
    severity_result_ids: list[str]
    adjudication_result_ids: list[str]

    # Stage completion markers — stage_name → completed (True/False)
    stage_completion_markers: dict[str, bool]

    # Retry counters — stage_name → attempt_count
    retry_counters: dict[str, int]

    # Review flags
    needs_human_review: bool
    reentry_allowed: bool

    # Model and tool versions recorded at checkpoint time — tool_name → version
    model_tool_versions: dict[str, str]


# ---------------------------------------------------------------------------
# CheckpointManager Protocol
# ---------------------------------------------------------------------------

@runtime_checkable
class CheckpointManager(Protocol):
    """Runtime-owned contract for checkpoint creation and restoration.

    Persistence adapters must implement this interface; runtime callers
    depend only on this protocol and never on concrete storage classes.
    """

    def create_checkpoint(
        self,
        job_id: str,
        boundary: str,
        payload: dict,
    ) -> str:
        """Persist a new checkpoint and return its checkpoint_id.

        Parameters
        ----------
        job_id:
            ID of the job this checkpoint belongs to.
        boundary:
            The checkpoint boundary label (use ``CheckpointBoundary.value``
            or a plain string for flexibility).
        payload:
            Structured checkpoint payload — should conform to
            ``CheckpointPayload`` shape.

        Returns
        -------
        str
            The newly assigned checkpoint_id.
        """
        ...

    def load_checkpoint(self, checkpoint_id: str) -> dict | None:
        """Return the checkpoint entry for *checkpoint_id*, or None if not found."""
        ...

    def list_checkpoints(self, job_id: str) -> list[dict]:
        """Return all checkpoints for *job_id*, ordered by creation time."""
        ...

    def restore_runtime_state(self, checkpoint_id: str) -> dict | None:
        """Return the checkpoint payload to restore runtime state from.

        Returns None if the checkpoint_id is not found.  The full resume
        orchestration is NOT implemented here — callers use the returned
        dict to reinitialise their runtime context.
        """
        ...


# ---------------------------------------------------------------------------
# InMemoryCheckpointManager — test/scaffold stub
# ---------------------------------------------------------------------------

class InMemoryCheckpointManager:
    """In-memory implementation of CheckpointManager for tests and scaffolding.

    NOT for production use.
    """

    def __init__(self) -> None:
        # checkpoint_id → full entry dict
        self._store: dict[str, dict] = {}
        # job_id → ordered list of checkpoint_ids
        self._job_index: dict[str, list[str]] = {}

    def create_checkpoint(
        self,
        job_id: str,
        boundary: str,
        payload: dict,
    ) -> str:
        checkpoint_id = f"ckpt_{uuid.uuid4().hex[:12]}"
        entry: dict = {
            "checkpoint_id": checkpoint_id,
            "job_id": job_id,
            "boundary": boundary,
            **payload,
        }
        self._store[checkpoint_id] = entry
        self._job_index.setdefault(job_id, []).append(checkpoint_id)
        return checkpoint_id

    def load_checkpoint(self, checkpoint_id: str) -> dict | None:
        return self._store.get(checkpoint_id)

    def list_checkpoints(self, job_id: str) -> list[dict]:
        ids = self._job_index.get(job_id, [])
        return [self._store[cid] for cid in ids if cid in self._store]

    def restore_runtime_state(self, checkpoint_id: str) -> dict | None:
        """Return the checkpoint payload (full resume engine is out of scope)."""
        return self._store.get(checkpoint_id)
