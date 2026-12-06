"""Slot plan loader - named, versioned capture plans served from config.

wo20260822A. Plans are data, not code: the slot list, order, archetypes,
requiredness, and slab-switch target all live in slot_plans.json so neither
native app compiles them (capture ADR Decision 5).
"""

import json
import os
import threading
from typing import Any, Dict, List, Optional

from app.core.guide_strings import (
    GuideStringValidationError,
    check_plan_coverage,
)
from app.core.type_guards import is_strict_int

_SLOT_PLANS_PATH = os.path.join(
    os.path.dirname(__file__), "..", "config", "slot_plans.json"
)

_VALID_ARCHETYPES = {"flat", "angled", "spine", "centerfold"}

_cache: Optional[Dict[str, Any]] = None
_lock = threading.Lock()


class SlotPlanNotFound(KeyError):
    """Raised when a plan name is not present in slot_plans.json."""


class SlotPlanValidationError(ValueError):
    """Raised when slot_plans.json fails schema validation."""


def _load() -> Dict[str, Any]:
    with open(_SLOT_PLANS_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def validate_slot_plans(plans: Dict[str, Any], check_catalog: bool = True) -> None:
    """Validate the full plans document. Raises SlotPlanValidationError.

    wo20260822G re-audit fix: the guide-catalog cross-check is a boot-time
    boundary concern. Callers doing request-path validation in tests with
    sparse fixtures may pass check_catalog=False to skip coverage lookup;
    boot code (reload, startup) uses the default and fails on missing keys.
    """
    body = (plans or {}).get("plans")
    if not isinstance(body, dict) or not body:
        raise SlotPlanValidationError("slot_plans: 'plans' must be a non-empty object")

    default_submission_required = (plans or {}).get(
        "capture_submission_default_required_slots"
    )
    if (
        not isinstance(default_submission_required, list)
        or not default_submission_required
        or any(not isinstance(slot_id, str) or not slot_id for slot_id in default_submission_required)
        or len(set(default_submission_required)) != len(default_submission_required)
    ):
        raise SlotPlanValidationError(
            "slot_plans: capture_submission_default_required_slots must be a "
            "non-empty list of unique slot ids"
        )

    guide_keys = set()
    for name, plan in body.items():
        if not isinstance(plan, dict):
            raise SlotPlanValidationError(f"slot_plans: plan '{name}' must be an object")
        slots = plan.get("slots")
        if not isinstance(slots, list) or not slots:
            raise SlotPlanValidationError(
                f"slot_plans: plan '{name}' must have a non-empty slots list"
            )
        if not isinstance(plan.get("capture_api_enabled", False), bool):
            raise SlotPlanValidationError(
                f"slot_plans: plan '{name}' capture_api_enabled must be boolean"
            )
        seen_ids = set()
        orders = []
        for slot in slots:
            if not isinstance(slot, dict):
                raise SlotPlanValidationError(
                    f"slot_plans: plan '{name}' slot must be an object"
                )
            sid = slot.get("id")
            if not sid or not isinstance(sid, str):
                raise SlotPlanValidationError(
                    f"slot_plans: plan '{name}' slot missing string id"
                )
            if sid in seen_ids:
                raise SlotPlanValidationError(
                    f"slot_plans: plan '{name}' duplicate slot id '{sid}'"
                )
            seen_ids.add(sid)
            if slot.get("archetype") not in _VALID_ARCHETYPES:
                raise SlotPlanValidationError(
                    f"slot_plans: plan '{name}' slot '{sid}' has invalid "
                    f"archetype {slot.get('archetype')!r}"
                )
            for flag in ("required_for_capture", "required_for_finalization"):
                if not isinstance(slot.get(flag), bool):
                    raise SlotPlanValidationError(
                        f"slot_plans: plan '{name}' slot '{sid}' missing "
                        f"boolean {flag}"
                    )
            if not slot.get("guide_text_key"):
                raise SlotPlanValidationError(
                    f"slot_plans: plan '{name}' slot '{sid}' missing "
                    f"guide_text_key"
                )
            guide_keys.add(slot["guide_text_key"])
            order = slot.get("order")
            if not is_strict_int(order):
                raise SlotPlanValidationError(
                    f"slot_plans: plan '{name}' slot '{sid}' order must be int"
                )
            orders.append(order)
        if sorted(orders) != list(range(1, len(slots) + 1)):
            raise SlotPlanValidationError(
                f"slot_plans: plan '{name}' orders must be contiguous from 1"
            )
        capture_submission_required = plan.get(
            "capture_submission_required_slots"
        )
        if capture_submission_required is not None:
            if (
                not isinstance(capture_submission_required, list)
                or not capture_submission_required
                or any(
                    not isinstance(slot_id, str) or not slot_id
                    for slot_id in capture_submission_required
                )
                or len(set(capture_submission_required))
                != len(capture_submission_required)
                or not set(capture_submission_required).issubset(seen_ids)
            ):
                raise SlotPlanValidationError(
                    f"slot_plans: plan '{name}' "
                    "capture_submission_required_slots must be a non-empty "
                    "unique subset of the plan's slot ids"
                )
        elif plan.get("capture_api_enabled", False):
            missing_default_submission_slots = (
                set(default_submission_required) - seen_ids
            )
            if missing_default_submission_slots:
                raise SlotPlanValidationError(
                    f"slot_plans: capture-api-enabled plan '{name}' must "
                    "contain every capture_submission_default_required_slots "
                    f"id; missing {sorted(missing_default_submission_slots)}"
                )
        switch = plan.get("slab_switches_to")
        if switch is not None and switch not in body:
            raise SlotPlanValidationError(
                f"slot_plans: plan '{name}' slab_switches_to references "
                f"unknown plan '{switch}'"
            )

    if not check_catalog:
        return

    # wo20260822G: catalog cross-check. Every guide_text_key referenced by a
    # plan must exist in guide_strings.json - a key referenced but missing
    # from the catalog is a startup validation ERROR, while a catalog entry
    # no plan ever references is only a warning (logged inside
    # check_plan_coverage) so strings can ship ahead of their slots.
    try:
        check_plan_coverage(guide_keys)
    except GuideStringValidationError as exc:
        raise SlotPlanValidationError(str(exc)) from exc


def _get() -> Dict[str, Any]:
    global _cache
    with _lock:
        if _cache is None:
            _cache = _load()
            validate_slot_plans(_cache)
        return _cache


def reload_slot_plans() -> None:
    """Clear the cache so tests/config edits are observed.

    Request-path reload stays queryable-safe: lazy _get validates on the
    next access. Boot-time eager load+validate lives in
    validate_boot_slot_plans (called by startup_event).
    """
    global _cache
    with _lock:
        _cache = None


def validate_boot_slot_plans() -> None:
    """wo20260822G re-audit fix: eager load+validate for boot callers.

    main.py startup_event calls this; a broken plan file fails the process.
    Coverage cross-check runs here (catalog defaults to check_catalog=True).
    """
    global _cache
    with _lock:
        _cache = _load()
        validate_slot_plans(_cache)


def get_slot_plan(name: str) -> Dict[str, Any]:
    """Return the named plan (deep copy safe: json-derived). Raises
    SlotPlanNotFound on unknown name."""
    plans = _get().get("plans") or {}
    if name not in plans:
        raise SlotPlanNotFound(name)
    return plans[name]


def list_slot_plans(full: bool = False) -> List[Dict[str, Any]]:
    """All plans as a list sorted by plan name.

    Default (full=False): [{name, version, deprecated}].
    full=True: enriched entries that also carry slab_switches_to and the
    complete slots array - the shape wo20260822A requires from /slot-plans.
    """
    plans = _get().get("plans") or {}
    entries = []
    for plan_name, plan in sorted(plans.items()):
        entry = {
            "name": plan_name,
            "version": plan.get("version", 1),
            "deprecated": bool(plan.get("deprecated", False)),
            # This is the single contract for whether the durable mobile
            # capture archive accepts a plan.  Clients must not infer it from
            # slot shape or a compiled-in plan name.
            "capture_api_enabled": bool(plan.get("capture_api_enabled", False)),
        }
        if full:
            entry["slab_switches_to"] = plan.get("slab_switches_to")
            entry["slots"] = plan.get("slots", [])
            if entry["capture_api_enabled"]:
                entry["capture_submission_required_slots"] = list(plan.get(
                    "capture_submission_required_slots",
                    _get()["capture_submission_default_required_slots"],
                ))
        entries.append(entry)
    return entries


def plan_slot_ids(name: str) -> List[str]:
    """Slot ids in canonical order for a plan."""
    return [s["id"] for s in get_slot_plan(name)["slots"]]


def finalize_required_slots(name: str) -> set:
    """Slots that must be present to finalize under a plan."""
    return {
        s["id"]
        for s in get_slot_plan(name)["slots"]
        if s.get("required_for_finalization")
    }


def capture_api_plan(name: str) -> Dict[str, Any]:
    """Return an archive-accepted plan or raise SlotPlanNotFound.

    The capture archive and its clients consume the same config field.  A
    configured-but-not-archiveable plan (for example web import) is not an
    error in the catalog; it simply cannot create a capture submission.
    """
    plan = get_slot_plan(name)
    if not plan.get("capture_api_enabled", False):
        raise SlotPlanNotFound(name)
    return plan


def capture_submission_required_slots(name: str) -> set[str]:
    """Return the durable capture completion slots for a named plan.

    The capture archive's historic front/back minimum remains config-owned as
    the document default. A plan can opt into a stricter completion set without
    changing another plan's customer workflow.
    """
    document = _get()
    plan = get_slot_plan(name)
    required = plan.get("capture_submission_required_slots")
    if required is None:
        required = document["capture_submission_default_required_slots"]
    return set(required)
