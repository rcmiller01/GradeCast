"""Slot-plan API routes (wo20260822A).

Serves the named, versioned capture plans from app/config/slot_plans.json so
neither native app compiles them. Mounted under /grading-pipeline (canonical)
ONLY - never /premium-grading (mobile/CLAUDE.md hard constraint).

Plan MUTATION (switch-plan) is authenticated and ownership-checked
(external-audit fix): a session's plan may only be changed by its owner, or
by a dev-fallback identity in local development.
"""

from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel

from app.core.auth import get_current_user_optional
from app.core.guide_strings import get_guide_string, list_guide_strings
from app.core.slot_plans import (
    SlotPlanNotFound,
    capture_submission_required_slots,
    get_slot_plan,
    list_slot_plans,
)

router = APIRouter(tags=["Slot Plans"])


def _slot_with_guide(slot: dict) -> dict:
    """Attach the resolved guide object to a slot dict (wo20260822G).

    Missing catalog entries fall back to key-as-title/empty-body so plan
    serving never breaks; guide_strings.py logs the warning.
    """
    entry = get_guide_string(slot.get("guide_text_key", ""))
    if entry is None:
        return {
            **slot,
            "guide": {
                "key": slot.get("guide_text_key"),
                "title": slot.get("guide_text_key") or "",
                "body": "",
            },
        }
    guide = {"key": slot.get("guide_text_key"), **entry}
    return {**slot, "guide": guide}


@router.get("/slot-plans", summary="List available slot plans")
async def list_plans() -> dict:
    """Full definitions of all named slot plans.

    Includes each plan's complete slots array (id, archetype, order,
    requiredness, guide key) per the wo20260822A contract, so clients can
    render capture checklists from this single call. Each slot carries its
    resolved guide text (wo20260822G). Deprecated plans are included but
    flagged.
    """
    plans = []
    for plan in list_slot_plans(full=True):
        plans.append(
            {
                **plan,
                "slots": [_slot_with_guide(s) for s in plan.get("slots", [])],
            }
        )
    return {"plans": plans}


@router.get("/slot-plans/{name}", summary="Get a full slot plan")
async def get_plan(name: str) -> dict:
    """Full plan definition: slots, archetypes, requiredness, guide text."""
    try:
        plan = get_slot_plan(name)
    except SlotPlanNotFound:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "unknown_slot_plan",
                "message": f"Unknown slot plan '{name}'.",
            },
        )
    return {
        "name": name,
        **plan,
        **({"capture_submission_required_slots": sorted(capture_submission_required_slots(name))}
           if plan.get("capture_api_enabled", False) else {}),
        "slots": [_slot_with_guide(s) for s in plan.get("slots", [])],
    }


@router.get(
    "/guide-strings",
    summary="Full guide-string catalog (prefetch once per session)",
)
async def guide_strings() -> dict:
    """The whole catalog with its version, per wo20260822G."""
    return {
        "catalog_version": list_guide_strings()["catalog_version"],
        "strings": list_guide_strings()["strings"],
    }


class SwitchPlanRequest(BaseModel):
    to: str


def _resolve_switch_user_id(
    user: Optional[dict],
    x_user_id: Optional[str],
) -> str:
    """Resolve the acting identity for a plan switch.

    Mirrors routes_premium_jobs._resolve_user_id semantics: JWT claim first,
    then X-User-Id when dev fallbacks allow it, then anonymous dev identity.
    """
    from app.core.auth_policy import dev_auth_fallbacks_allowed, x_user_id_allowed

    if user:
        user_id = user.get("sub") or user.get("user_id")
        if user_id:
            return str(user_id)
    if x_user_id and x_user_id_allowed():
        return x_user_id
    if dev_auth_fallbacks_allowed():
        return "anonymous"
    raise HTTPException(
        status_code=401,
        detail={
            "code": "authentication_required",
            "message": "Authentication required to switch a session plan.",
        },
    )


@router.post(
    "/sessions/{comic_id}/switch-plan",
    summary="Switch a session's plan (controlled slab switch only)",
)
async def switch_plan(
    comic_id: str,
    body: SwitchPlanRequest,
    user: Optional[dict] = Depends(get_current_user_optional),
    x_user_id: Optional[str] = Header(None, alias="X-User-Id"),
) -> dict:
    """One-way raw -> slab plan switch per the session's slab_switches_to.

    Ownership rule (external-audit fix): only the session OWNER may switch
    its plan. Sessions record the user_id of their creator; an unauthenticated
    or foreign caller gets 401/404 rather than a mutation. In local dev
    (auth fallbacks enabled) the anonymous/X-User-Id identity is honored so
    the flow stays testable without Cognito.
    Slab DETECTION is out of scope (later WO); this is the controlled
    mechanism it will call.

    Session-squatting fix (wo20260822D): switch-plan operates on EXISTING
    sessions only — a plan switch for a nonexistent session is meaningless.
    The in-memory session API is gated first. Lab keeps the existing
    auth-then-404 probe behavior; beta/production 404 the mutation unless
    PREMIUM_SESSION_API_ENABLED is explicitly true.
    """
    from app.core.auth_policy import require_session_grading_api
    from app.services.premium_pipeline import SlotPlanConflict

    require_session_grading_api()
    actor = _resolve_switch_user_id(user, x_user_id)
    pipeline = premium_pipeline_service()
    session = pipeline.get_session_if_exists(comic_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")

    owner = str(session.get("user_id") or "")
    if not owner or owner != actor:
        # 404 rather than 403: do not reveal other users' sessions exist.
        raise HTTPException(status_code=404, detail="Session not found")

    try:
        return pipeline.switch_session_plan(session, body.to)
    except SlotPlanNotFound:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "unknown_slot_plan",
                "message": f"Unknown slot plan '{body.to}'.",
            },
        )
    except SlotPlanConflict as conflict:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "plan_switch_not_allowed",
                "message": str(conflict),
                "declared": conflict.declared,
                "session": conflict.session,
            },
        )


def premium_pipeline_service():
    """Late import to avoid a circular import at module load."""
    from app.services.harness_pipeline import harness_pipeline

    return harness_pipeline
