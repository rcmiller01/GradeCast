"""
harness.persistence
===================

Persistence adapters and repository boundaries.

Responsibilities
----------------
- Job repositories
- Event repositories
- Decision ledger repositories
- Tool-trace repositories
- Family result repositories
- Review packet repositories
- Checkpoint storage adapters
- Artifact reference persistence helpers

Design rule
-----------
Runtime logic must NOT talk directly to raw tables.
It must call persistence interfaces and adapters defined here.

This improves: testability, replayability, migration safety, and operational clarity.
"""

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
    InMemoryPersistenceBundle,
    InMemoryReviewPacketRepository,
    InMemoryToolTraceRepository,
)

__all__ = [
    # Interfaces
    "JobRepository",
    "EventRepository",
    "DecisionRepository",
    "ToolTraceRepository",
    "FamilyResultRepository",
    "ReviewPacketRepository",
    "CheckpointRepository",
    # Stubs
    "InMemoryJobRepository",
    "InMemoryEventRepository",
    "InMemoryDecisionRepository",
    "InMemoryToolTraceRepository",
    "InMemoryFamilyResultRepository",
    "InMemoryReviewPacketRepository",
    "InMemoryCheckpointRepository",
    "InMemoryPersistenceBundle",
]
