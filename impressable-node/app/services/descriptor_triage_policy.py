"""Versioned routing of visual descriptions; never confirms grade eligibility."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


POLICY_VERSION = "descriptor_triage.v1"
VISIBILITIES = frozenset({"clear", "ambiguous", "not_visible"})


def route_description(description: Mapping[str, Any] | None) -> dict[str, str]:
    """Use image-derived cues to propose defer/forward/review.

    This pure policy can be compared with Jev on identical structured input.
    The caller must keep proposed deferrals in shadow until human validation.
    """
    base = {"action": "review", "reason": "invalid_description", "policy": POLICY_VERSION}
    if not isinstance(description, Mapping):
        return base
    visibility = description.get("visibility")
    physical = description.get("physical_cues")
    impostor = description.get("impostor_cues")
    if (visibility not in VISIBILITIES or not isinstance(physical, list)
            or not isinstance(impostor, list)
            or any(not isinstance(item, str) or not item.strip()
                   for item in [*physical, *impostor])):
        return base
    if visibility != "clear":
        return {**base, "reason": "visual_evidence_uncertain"}
    if physical and impostor:
        return {**base, "reason": "conflicting_visual_cues"}
    if physical:
        return {"action": "forward", "reason": "physical_cue_present", "policy": POLICY_VERSION}
    if impostor:
        return {"action": "proposed_defer", "reason": "impostor_without_physical_cue",
                "policy": POLICY_VERSION}
    return {**base, "reason": "no_specific_visual_cue"}
