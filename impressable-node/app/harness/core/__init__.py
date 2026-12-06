"""
harness.core
============

Shared primitives and domain-neutral harness concepts.

Responsibilities
----------------
- Runtime interfaces and abstract base types
- Common enums not owned by schema contracts
  (JobState, StageId, FamilyBucket, TrustTier, ActorType, etc.)
- Shared guardrail helpers
- Checkpoint helper interfaces
- Result status helper logic
- Package-wide constants and shared utility functions

Non-responsibilities
--------------------
- Direct DB access
- API route ownership
- Family-specific defect rules
- Frontend rendering logic

Design note
-----------
harness.core should stay small and boring.
It is the shared skeleton, not the whole runtime.
"""

__all__: list[str] = []
