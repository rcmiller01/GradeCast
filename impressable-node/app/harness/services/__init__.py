"""
harness.services
================

Application service layer — the boundary between API routes/controllers and
harness packages.

Design rule
-----------
Routes and controllers should NEVER directly orchestrate harness internals.
Services call harness packages through clear use-case boundaries and return
plain data objects (TypedDicts) that routes can serialize.

Services defined here
---------------------
1. ``create_job``          — Job intake / creation
2. ``confirm_metadata``    — Metadata confirmation
3. ``resolve_review_packet`` — Review packet resolution
4. ``get_workspace_job``   — Workspace job read model

Each service accepts an optional ``persistence`` argument (defaults to a
new ``InMemoryPersistenceBundle`` stub) so they can be tested without
infrastructure.

This module is stdlib-only (no pydantic).
"""

from app.harness.services.job_intake_service import (
    JobIntakeRequest,
    JobIntakeResult,
    create_job,
)
from app.harness.services.metadata_confirmation_service import (
    MetadataConfirmationRequest,
    MetadataConfirmationResult,
    confirm_metadata,
)
from app.harness.services.review_resolution_service import (
    ReviewResolutionRequest,
    ReviewResolutionResult,
    resolve_review_packet,
)
from app.harness.services.workspace_read_service import (
    WorkspaceJobReadModel,
    get_workspace_job,
)

__all__ = [
    # Job intake
    "create_job",
    "JobIntakeRequest",
    "JobIntakeResult",
    # Metadata confirmation
    "confirm_metadata",
    "MetadataConfirmationRequest",
    "MetadataConfirmationResult",
    # Review resolution
    "resolve_review_packet",
    "ReviewResolutionRequest",
    "ReviewResolutionResult",
    # Workspace read
    "get_workspace_job",
    "WorkspaceJobReadModel",
]
