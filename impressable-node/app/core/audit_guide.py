"""Reviewer descriptions and structural answers, without the numeric scoring weights."""

from __future__ import annotations

import copy
import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

from app.core.audit_levels import load_table

GUIDE_PATH = Path(__file__).resolve().parents[1] / "config" / "audit_guide_v2.json"


class AuditGuideError(ValueError):
    """The audit guide file is not usable."""


def book_paper(answers: Iterable[str | None], initial: str | None) -> str | None:
    """Resolve one book-level choice, including drafts from the old per-view editor.

    An unknown answer carries no correction. Ignore copies of the original
    reading when a later view contains a correction. Two different corrections
    require the reviewer to choose, irrespective of session order.
    """
    known = {value for value in answers if value and value != "unknown"}
    corrections = known - {initial}
    if len(corrections) > 1:
        raise AuditGuideError("Choose one page condition for the whole book before finishing.")
    return next(iter(corrections), initial)


@lru_cache(maxsize=1)
def load_guide() -> dict[str, Any]:
    guide = json.loads(GUIDE_PATH.read_text(encoding="utf-8"))
    table = load_table()
    if set(guide["kinds"]) != set(table["kinds"]):
        raise AuditGuideError("the guide and the level table must name the same kinds")
    for kind, entry in guide["kinds"].items():
        if "states" in table["kinds"][kind] and "levels" not in table["kinds"][kind]:
            if [state["id"] for state in entry.get("states", [])] != list(table["kinds"][kind]["states"]):
                raise AuditGuideError(f"{kind}: the guide's states must be the level table's, in order")
        elif len(entry.get("descriptions", [])) != len(guide["bands"]):
            raise AuditGuideError(f"{kind}: one description for each band")
        if entry.get("band_state"):
            fixed = [state["id"] for state in entry.get("states", [])]
            if not fixed or not set(fixed) <= table["kinds"][kind].get("states", {}).keys():
                raise AuditGuideError(f"{kind}: unknown fixed state")
        bounds = entry.get("count_bands")
        if bounds is not None and (len(bounds) != len(guide["bands"]) - 1 or bounds != sorted(set(bounds)) or bounds[0] < 1):
            raise AuditGuideError(f"{kind}: count_bands are the rising upper counts of every band but the last")
        if entry.get("graded_as") is not None and entry["graded_as"] not in table["kinds"]:
            raise AuditGuideError(f"{kind}: graded_as must be a kind of the level table")
    if not set(guide["offered_in_audit"]) <= set(guide["kinds"]):
        raise AuditGuideError("a kind offered in the audit must be in the guide")
    return guide


@lru_cache(maxsize=1)
def _built() -> dict[str, Any]:
    guide, table = load_guide(), load_table()
    asks = set(table.get("pressing", {}).get("removed_when_colour_not_broken", []))
    asks |= {kind for kind, row in table["kinds"].items() if row.get("bend_when_colour_not_broken")}
    # A kind graded as another (spine damage is graded as ticks, round 3) asks what that kind asks.
    kinds = {kind: {**entry, "asks_colour_break": kind in asks or entry.get("graded_as") in asks}
             for kind, entry in guide["kinds"].items()}
    return {"version": guide["version"], "bands": list(guide["bands"]), "check_by_eye": list(guide["check_by_eye"]),
            "offered": list(guide["offered_in_audit"]), "kinds": kinds}


def audit_guide() -> dict[str, Any]:
    """The guide as the audit receives it. A fresh copy each time, so a caller cannot change it for others."""
    return copy.deepcopy(_built())


def counted_kind(family: str) -> bool:
    return bool(load_guide()["kinds"].get(family, {}).get("count_bands"))


def reviewed_band(family: str, band: int | None, count: int | None) -> int | None:
    """A measured tick count has one possible band. Unknown is never one tick."""
    bounds = load_guide()["kinds"].get(family, {}).get("count_bands")
    if not bounds:
        return band
    if type(count) is not int or not 1 <= count <= 50:
        return None
    return 1 + sum(count > high for high in bounds)


def structural_kind(family: str) -> bool:
    return bool(load_guide()["kinds"].get(family, {}).get("states"))


def valid_answer(family: str, band: int | None, state: str | None) -> bool:
    """Apply the same family-scoped check on completion and on direct grade lock."""
    entry = load_guide()["kinds"].get(family, {})
    if entry.get("measured_by") == "state":
        return any(s["id"] == state for s in entry["states"])
    if band not in (1, 2, 3, 4, 5):
        return False
    if entry.get("band_state"):
        return state == entry["band_state"] or (band == 5 and any(s["id"] == state for s in entry["states"]))
    return state is None


def scoring_state(family: str, state: str | None) -> str | None:
    """A measured range prices by band. Only a named fixed condition overrides it."""
    entry = load_guide()["kinds"].get(family, {})
    return None if state == entry.get("band_state") else state
