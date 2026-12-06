"""What the guided audit shows beside each choice (alpha plan M2.2).

For every kind of damage: what each of the five bands looks like, whether the tester is asked if the
colour is broken, and for a detached cover the three states it can be in. The words come from section 3
of docs/PLAN_20261111_grade_level_table_draft.md; a test keeps the two equal.

The guide says what to look for. It carries no level, score or weight, so it can be shown to anyone.
"""

from __future__ import annotations

import copy
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.core.level_grading import load_table

GUIDE_PATH = Path(__file__).resolve().parents[1] / "config" / "audit_guide_v1.json"


class AuditGuideError(ValueError):
    """The audit guide file is not usable."""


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
