"""
harness.review
==============

Human-review packet handling and post-review canonicalization.

Responsibilities
----------------
- Review packet creation helpers
- Review queue preparation
- Review status transitions
- Reviewer assignment helpers
- Canonical reviewed-layer handling
- Better-image-request flow support
- Review-to-canonical result projection

Design rule
-----------
This package preserves the separation between:
- original machine result     (never overwritten)
- reviewed resolution         (appended by human reviewer)
- canonical downstream source (determined after review completes)

Machine results may later be useful for negative-example or error-analysis workflows.
"""

from app.harness.review.canonicalization import (
    BLOCKING_RESOLUTIONS,
    CANONICAL_HUMAN,
    CANONICAL_MACHINE,
    USABLE_REVIEW_RESOLUTIONS,
    CanonicalSourceRecord,
    build_canonicalization_from_packet,
    resolve_canonicalization,
)
from app.harness.review.packet_creator import (
    PacketCreationRequest,
    create_review_packet,
)

__all__ = [
    # Canonicalization
    "resolve_canonicalization",
    "build_canonicalization_from_packet",
    "CanonicalSourceRecord",
    "CANONICAL_MACHINE",
    "CANONICAL_HUMAN",
    "USABLE_REVIEW_RESOLUTIONS",
    "BLOCKING_RESOLUTIONS",
    # Packet creation
    "create_review_packet",
    "PacketCreationRequest",
]
