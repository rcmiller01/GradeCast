"""Grade new reviews while keeping the November reference reproducible.

Distinct light conditions add through 9.0. From there to 3.5 the cost
is quadratic, then rises more sharply until 2.0 and linearly thereafter.
A single kind keeps its full effect throughout the ladder.
"""

from __future__ import annotations

import math
from functools import lru_cache
from typing import Any, Iterable

from app.core import level_grading as base
from app.core.level_grading import LADDER, KindLine, LevelGrade, LevelItem, PressingEstimate

TABLE_PATH = base.TABLE_PATH.with_name("grade_levels_v2.json")
_LIGHT = LADDER.index(9.0)
_START = LADDER.index(3.5)
_END = LADDER.index(2.0)
_START_COST = _START**2
_END_COST = _START_COST + 2 * _START * math.expm1(_END - _START)
_END_SLOPE = 2 * _START * math.exp(_END - _START)
Member = tuple[LevelItem, float, int]


@lru_cache(maxsize=1)
def load_table() -> dict[str, Any]:
    table = base.load_table(TABLE_PATH)
    if tuple(table["ladder"]) != LADDER or table["kinds_exponent"] != 2:
        raise base.LevelTableError("audit accumulation requires the shared ladder and quadratic base")
    return table


def _cost(steps: float) -> float:
    if steps < _LIGHT:
        return _LIGHT * steps
    if steps <= _START:
        return steps**2
    if steps <= _END:
        return _START_COST + 2 * _START * math.expm1(steps - _START)
    return _END_COST + _END_SLOPE * (steps - _END)


def _steps(cost: float) -> float:
    """Continuous inverse of _cost, with a change of slope at 9.0."""
    if cost < _LIGHT**2:
        return cost / _LIGHT
    if cost <= _START_COST:
        return math.sqrt(cost)
    if cost <= _END_COST:
        return _START + math.log1p((cost - _START_COST) / (2 * _START))
    return _END + (cost - _END_COST) / _END_SLOPE


def _totals(items: list[LevelItem], page: str | None, table: dict[str, Any]):
    original, steps, groups, notes, ungraded = base._combined(items, table)
    costs = {kind: _cost(s) for kind, s in steps.items()}
    if "detached_cover" in groups and "spine_split" in groups:
        # The through-split state already prices the combined injury. Keep
        # both observations visible. Ordinary partial splits remain separate.
        if any(i.state == "detached_split" for i, _, _ in groups["detached_cover"]):
            costs["spine_split"] = 0.0
            notes.append("Complete split included in the detached cover.")
        elif any(i.state == "through" for i, _, _ in groups["spine_split"]):
            costs["detached_cover"] = 0.0
            notes.append("Cover attachment included in the complete split.")
        else:
            # Several partial separations plus detachment must not cost more
            # than the same cover fully separated along the entire fold.
            complete = table["kinds"]["detached_cover"]["states"]["detached_split"]
            room = _cost(LADDER.index(complete)) - costs["spine_split"]
            if costs["detached_cover"] > room:
                costs["detached_cover"] = max(0.0, room)
                notes.append("Combined attachment and split loss limited to a complete split.")
    total = original
    if len(costs) > 1:
        total = max(max(steps.values()), _steps(math.fsum(costs.values())))
    return total, base._capped(total, page, table), steps, costs, groups, notes, ungraded


def _within(kind: str, members: list[Member], table: dict[str, Any]) -> list[float]:
    rule = table["kinds"][kind].get("combine")
    if rule == "add":
        # Two trace tick runs can cost points when neither alone does.
        return [i.count * 2 ** (band - 1) for i, _, band in members]
    if rule == "worst":
        worst = max(steps for _, steps, _ in members)
        return [float(steps == worst) for _, steps, _ in members]
    return [i.count * steps ** table["same_kind_exponent"] for i, steps, _ in members]


def grade_levels(items: Iterable[LevelItem], page_quality: str | None = None) -> LevelGrade:
    table = load_table()
    kept = list(items)
    for item in kept:
        if type(item.count) is not int or item.count < 1:
            raise ValueError("each defect count must be a positive integer")
        row = table["kinds"].get(item.kind)
        if row and (item.state is not None or "levels" not in row) and item.state not in row.get("states", {}):
            raise ValueError(f"{item.kind} needs a valid state")
    total, capped, steps, costs, groups, notes, ungraded = _totals(kept, page_quality, table)
    grade, score, paper = capped

    # Proposal ids are scoped to a view. Removing by string id can also
    # remove an unrelated mark on another view with the same id.
    pressed = [item for item in kept if base._pressed_out(item, table)]
    gains = {id(item): _totals([other for other in kept if other is not item], page_quality, table)[1][1] - score
             for item in pressed}
    rest = [item for item in kept if id(item) not in gains]
    after, final, _ = _totals(rest, page_quality, table)[1] if pressed else capped
    estimate = PressingEstimate(after, final, final - score, [i.id for i in pressed])

    order = sorted(costs, key=costs.get, reverse=True)
    shares = base._share(1000 - score - paper, [costs[k] for k in order])
    kinds, lines = [], []
    for kind, share in zip(order, shares, strict=True):
        step = steps[kind]
        alone = base._text(LADDER[base._grade_index(step)])
        kinds.append(KindLine(kind, alone, round(step, 3), share))
        members = groups[kind]
        portions = base._share(share, _within(kind, members, table))
        for (item, value, band), part in zip(members, portions, strict=True):
            single = base._text(LADDER[base._grade_index(value)])
            lines.append(base.ItemLine(item.id, kind, band, single, part, gains.get(id(item), 0)))
    return LevelGrade(
        grade=grade, score=score, steps=round(total, 3), held_by=order[0] if order else None,
        kinds=kinds, items=lines, paper_points=paper, after_pressing=estimate,
        ungraded=ungraded, notes=notes, table_version=table["version"],
    )
