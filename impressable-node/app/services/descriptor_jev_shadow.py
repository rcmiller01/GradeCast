"""Give Jev the same structured Qwen8 cues as the code policy, in shadow.

Jev is a routing comparator, not visual ground truth or a grade judge. The
caller records both outputs and preserves every conflict for human review.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.services.descriptor_triage_policy import POLICY_VERSION, route_description


JEV_SHADOW_VERSION = "descriptor_jev_shadow.v1"


def jev_packet(*, family: str, view: str, description: Mapping[str, Any]) -> dict[str, Any]:
    """Build Jev state from structured cues only; no detector score proxy."""
    return {
        "state": {
            "family": family,
            "view": view,
            "visibility": description.get("visibility"),
            "physical_cues": description.get("physical_cues"),
            "impostor_cues": description.get("impostor_cues"),
            "distinct_instance_count": description.get("distinct_instance_count"),
            "description_policy": POLICY_VERSION,
        },
        "questions": {
            "route": {
                "type": "choice",
                "instructions": (
                    "Route only from the supplied visual descriptor fields. "
                    "Choose review for missing, ambiguous, or conflicting evidence. "
                    "Do not infer unseen image content or confirm grade eligibility."
                ),
                "criteria": {
                    "defer": "Clear impostor cue and no physical damage cue.",
                    "forward": "Clear physical damage cue without contradictory impostor cue.",
                    "review": "Visibility or cues are ambiguous, conflicting, or incomplete.",
                },
            }
        },
    }


def compare_shadow(
    *, family: str, view: str, description: Mapping[str, Any],
    jev_response: Mapping[str, Any] | None,
) -> dict[str, Any]:
    code = route_description(description)
    answer = (jev_response or {}).get("answers")
    route = answer.get("route") if isinstance(answer, Mapping) else None
    jev_action = route.get("choice") if isinstance(route, Mapping) else route
    if jev_action not in {"defer", "forward", "review"}:
        jev_action = "unresolved"
    normalized_code = "defer" if code["action"] == "proposed_defer" else code["action"]
    return {
        "policy": JEV_SHADOW_VERSION,
        "family": family, "view": view,
        "code_action": code["action"], "code_reason": code["reason"],
        "jev_action": jev_action,
        "agreement": jev_action != "unresolved" and jev_action == normalized_code,
        "routing_action": "review" if jev_action != normalized_code else code["action"],
        "shadow_only": True,
    }
