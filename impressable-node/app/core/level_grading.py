"""Shadow grade engine: a level per kind of damage, not a sum of prices.

Status: SHADOW ONLY. Nothing in the product calls this module. It exists so the
level table of docs/PLAN_20261111_grade_level_table_draft.md (draft 2) can be
scored against hand grades before anything replaces
``condition_grading.compute_grade_from_profile``.

How a grade is worked out (the document's section 4):

1. Every kept defect is an item: a kind (family) and a band, 1 Trace to
   5 Severe. A band above 5 is a single defect larger than Severe; each
   doubling costs ``past_severe_steps_per_doubling`` more ladder steps.
2. A level is counted in steps below 9.8 on the 23-step grade ladder.
3. More of the same kind: each defect counts on its own size and they combine
   by the cube root of the sum of cubes, so one long defect costs more than
   several short ones. A kind never goes below its ``lowest``.
4. Different kinds combine by the root of the sum of squares.
5. Paper quality can hold the grade down.

The score out of 1000 says where in its grade a book sits: the grade is the
highest grade whose hundredfold the score reaches (825 is an 8.0; 850 is the
first 8.5). Lost points are shared out over the defects in proportion to their
part in the result, so they always add up to 1000 minus the score. Because
kinds do not simply add, taking one defect away does not give back exactly its
share; ``press_gain`` and ``after_pressing`` are worked out by grading the book
again without what pressing removes.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

TABLE_PATH = Path(__file__).resolve().parents[1] / "config" / "grade_levels_v1.json"


class LevelTableError(ValueError):
    """The level table file is not usable."""


@lru_cache(maxsize=1)
def load_table() -> dict[str, Any]:
    table = json.loads(TABLE_PATH.read_text(encoding="utf-8"))
    ladder = table["ladder"]
    if ladder != sorted(ladder, reverse=True) or len(set(ladder)) != len(ladder):
        raise LevelTableError("the grade ladder must fall strictly")
    for kind, row in table["kinds"].items():
        levels = [*row.get("levels", []), *row.get("states", {}).values(), row["lowest"]]
        if any(level not in ladder for level in levels):
            raise LevelTableError(f"{kind}: every level must be a grade on the ladder")
        if "levels" in row and (len(row["levels"]) != 5 or row["levels"] != sorted(row["levels"], reverse=True)
                                or row["lowest"] > row["levels"][-1]):
            raise LevelTableError(f"{kind}: five falling levels and a lowest at or under the last")
    return table


LADDER: tuple[float, ...] = tuple(load_table()["ladder"])
_STEP = {grade: step for step, grade in enumerate(LADDER)}
_LAST = len(LADDER) - 1


@dataclass(frozen=True)
class LevelItem:
    """One kept defect, or one box holding ``count`` defects of the same size."""

    id: str
    kind: str
    band: int                              # 1 Trace .. 5 Severe; above 5 = larger than Severe; ignored when state is set
    count: int = 1
    colour_broken: Optional[bool] = None   # None = not told, treated as broken
    state: Optional[str] = None            # e.g. detached_cover: one_staple, detached, detached_split


@dataclass
class ItemLine:
    id: str
    kind: str
    band: int
    alone: str            # the grade a book would get from this defect and nothing else
    points: int           # its share of the points lost
    press_gain: int       # points the book would gain if pressing took out this defect alone


@dataclass
class KindLine:
    kind: str
    level: str            # the grade a book would get from this kind and nothing else
    steps: float
    points: int


@dataclass
class PressingEstimate:
    grade: str
    score: int
    gain: int
    pressed_ids: list[str]


@dataclass
class LevelGrade:
    grade: str
    score: int
    steps: float
    held_by: Optional[str]
    kinds: list[KindLine]
    items: list[ItemLine]
    paper_points: int
    after_pressing: Optional[PressingEstimate]
    ungraded: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    table_version: str = ""

    @property
    def points_lost(self) -> int:
        return 1000 - self.score


def _grade_index(steps: float) -> int:
    return min(int(math.floor(steps + 0.5)), _LAST)        # nearest step; a half goes to the lower grade


def _text(grade: float) -> str:
    return f"{grade:.1f}"


def _score(steps: float) -> int:
    """Where in its grade the book sits: the grade's hundredfold at the bottom of its band, one under the next grade's at the top."""
    index = _grade_index(steps)
    bottom = round(100 * LADDER[index])
    if index == 0:
        return bottom + int(round((1000 - bottom) * max(0.0, 0.5 - steps) / 0.5))
    top = round(100 * LADDER[index - 1])
    inside = min(1.0, max(0.0, index + 0.5 - steps))
    return min(top - 1, bottom + int(math.floor(inside * (top - bottom))))


def _resolve(item: LevelItem, table: dict[str, Any]) -> tuple[Optional[str], int]:
    alias = table.get("aliases", {}).get(item.kind)
    if alias:
        return alias["kind"], max(item.band, int(alias.get("min_band", 1)))
    return (item.kind if item.kind in table["kinds"] else None), item.band


def _item_steps(kind: str, band: int, item: LevelItem, table: dict[str, Any]) -> tuple[float, int]:
    """Steps below 9.8 for one defect of this item, and the band actually read."""
    row = table["kinds"][kind]
    lowest = _STEP[row["lowest"]]
    states = row.get("states", {})
    state = item.state if item.state in states else (row.get("default_state") if "levels" not in row else None)
    if state is not None:
        return float(_STEP[states[state]]), band
    if row.get("bend_when_colour_not_broken") and item.colour_broken is False:
        band -= int(table.get("bend_lighter_by_bands", 1))
    band = max(1, band)
    if band <= 5:
        return float(min(_STEP[row["levels"][band - 1]], lowest)), band
    past = _STEP[row["levels"][4]] + table["past_severe_steps_per_doubling"] * (band - 5)
    return float(min(past, lowest)), band


def _kind_steps(kind: str, members: list[tuple[LevelItem, float, int]], table: dict[str, Any]) -> float:
    row = table["kinds"][kind]
    lowest = float(_STEP[row["lowest"]])
    combine = row.get("combine", "each")
    if combine == "worst":
        return min(lowest, max(steps for _item, steps, _band in members))
    fixed = [steps for item, steps, _band in members if item.state in row.get("states", {})]
    if combine == "add":
        # One defect measured by its total: band amounts double, so two of a band make one of the next.
        units = sum(max(1, item.count) * 2 ** (band - 1) for item, _steps, band in members)
        equal_to = int(math.floor(math.log2(units))) + 1
        ladder_steps = (_STEP[row["levels"][equal_to - 1]] if equal_to <= 5
                        else _STEP[row["levels"][4]] + table["past_severe_steps_per_doubling"] * (equal_to - 5))
        return min(lowest, max([float(ladder_steps), *fixed]))
    power = float(table["same_kind_exponent"])
    total = sum(max(1, item.count) * steps ** power for item, steps, _band in members) ** (1.0 / power)
    severe = sum(max(1, item.count) for item, _steps, band in members if band >= 5)
    if "two_at_severe" in row and severe >= 2:
        total = max(total, float(_STEP[row["two_at_severe"]]))
    return min(lowest, max([total, *fixed]))


def _combined(items: Sequence[LevelItem], table: dict[str, Any]):
    notes: list[str] = []
    ungraded: list[str] = []
    by_kind: dict[str, list[tuple[LevelItem, float, int]]] = {}
    for item in items:
        kind, band = _resolve(item, table)
        if kind is None:
            ungraded.append(item.id)
            notes.append(f"'{item.kind}' is not a kind in the level table; defect {item.id} was not graded.")
            continue
        if band < 1 and "levels" in table["kinds"][kind] and item.state not in table["kinds"][kind].get("states", {}):
            notes.append(f"Defect {item.id} ({kind}) carries no band; it was read as Trace.")
        steps, band = _item_steps(kind, band, item, table)
        by_kind.setdefault(kind, []).append((item, steps, band))
    kind_steps = {kind: _kind_steps(kind, members, table) for kind, members in by_kind.items()}
    power = float(table["kinds_exponent"])
    total = sum(steps ** power for steps in kind_steps.values()) ** (1.0 / power) if kind_steps else 0.0
    return total, kind_steps, by_kind, notes, ungraded


def _capped(steps: float, page_quality: Optional[str], table: dict[str, Any]) -> tuple[str, int, int]:
    """Grade, score and the points paper quality took."""
    index, score = _grade_index(steps), _score(steps)
    cap = table.get("page_quality_caps", {}).get(str(page_quality or "").strip().lower())
    if cap is not None and LADDER[index] > cap:
        capped_index = _STEP[cap]
        capped_score = round(100 * LADDER[capped_index - 1]) - 1
        return _text(cap), capped_score, score - capped_score
    return _text(LADDER[index]), score, 0


def _share(total: int, weights: list[float]) -> list[int]:
    """Whole points in proportion to the weights, adding up to exactly ``total``."""
    whole = sum(weights)
    if total <= 0 or whole <= 0:
        return [0] * len(weights)
    exact = [total * weight / whole for weight in weights]
    points = [int(math.floor(value)) for value in exact]
    for position in sorted(range(len(weights)), key=lambda p: exact[p] - points[p], reverse=True)[: total - sum(points)]:
        points[position] += 1
    return points


def _pressed_out(item: LevelItem, table: dict[str, Any]) -> bool:
    rules = table.get("pressing", {})
    kind, _band = _resolve(item, table)
    if kind in rules.get("removed", []):
        return True
    return kind in rules.get("removed_when_colour_not_broken", []) and item.colour_broken is False


def grade_levels(items: Iterable[LevelItem], page_quality: Optional[str] = None, *, _pressing: bool = True) -> LevelGrade:
    """Grade a list of kept defects with the level table."""
    table = load_table()
    items = list(items)
    total, kind_steps, by_kind, notes, ungraded = _combined(items, table)
    grade, score, paper_points = _capped(total, page_quality, table)

    # Share the points lost to defects: across kinds by their part in the root of squares, inside a kind by size.
    kinds_power, same_power = float(table["kinds_exponent"]), float(table["same_kind_exponent"])
    order = sorted(kind_steps, key=lambda kind: kind_steps[kind], reverse=True)
    flat: list[tuple[LevelItem, str, float, int]] = []
    weights: list[float] = []
    for kind in order:
        members = by_kind[kind]
        if table["kinds"][kind].get("combine") == "worst":
            worst = max(range(len(members)), key=lambda position: members[position][1])
            inside = [1.0 if position == worst else 0.0 for position in range(len(members))]
        else:
            inside = [max(1, item.count) * steps ** same_power for item, steps, _band in members]
        kind_weight = kind_steps[kind] ** kinds_power
        whole = sum(inside) or 1.0
        for (item, steps, band), part in zip(members, inside):
            flat.append((item, kind, steps, band))
            weights.append(kind_weight * part / whole)
    points = _share(1000 - score - paper_points, weights)

    press_gain = {item.id: 0 for item in items}
    after_pressing: Optional[PressingEstimate] = None
    if _pressing:
        pressed = [item for item in items if _pressed_out(item, table)]
        for item in pressed:
            without = grade_levels([other for other in items if other is not item], page_quality, _pressing=False)
            press_gain[item.id] = max(0, without.score - score)
        rest = grade_levels([item for item in items if not _pressed_out(item, table)], page_quality, _pressing=False)
        after_pressing = PressingEstimate(grade=rest.grade, score=rest.score, gain=rest.score - score,
                                          pressed_ids=[item.id for item in pressed])

    item_lines = [ItemLine(id=item.id, kind=kind, band=band, alone=_text(LADDER[_grade_index(steps)]),
                           points=share, press_gain=press_gain[item.id])
                  for (item, kind, steps, band), share in zip(flat, points)]
    kind_lines = [KindLine(kind=kind, level=_text(LADDER[_grade_index(kind_steps[kind])]), steps=round(kind_steps[kind], 3),
                           points=sum(line.points for line in item_lines if line.kind == kind)) for kind in order]
    return LevelGrade(grade=grade, score=score, steps=round(total, 3), held_by=order[0] if order else None,
                      kinds=kind_lines, items=item_lines, paper_points=paper_points, after_pressing=after_pressing,
                      ungraded=ungraded, notes=notes, table_version=str(table["version"]))


def items_from_defects(defects: Iterable[Any]) -> list[LevelItem]:
    """The product's defect records (``DefectEvidence`` or alike) as items. Duplicates are left out.

    A colour break is only taken as told when a record says so: ``color_break`` True, or the severity
    assessment's own flag set either way. The record's default (False) is not a reading.
    """
    bands = load_table()["bands"]
    made: list[LevelItem] = []
    for defect in defects:
        if getattr(defect, "is_duplicate", False):
            continue
        kind = getattr(defect, "defect_type", "")
        severity = getattr(defect, "severity", "")
        band = bands.get(str(getattr(severity, "value", severity)).strip().lower(), 0)
        assessed = getattr(getattr(defect, "severity_assessment", None), "color_break", None)
        broken = True if getattr(defect, "color_break", False) else assessed
        made.append(LevelItem(id=str(getattr(defect, "id", "")), kind=str(getattr(kind, "value", kind)),
                              band=band, colour_broken=broken))
    return made
