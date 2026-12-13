"""What linking the same defect on the front and back photos would do to a locked grade. Shadow only.

Robert, 14 Nov 2026 (the front/back defect linking plan): a worn corner seen on the front and
on the back is one defect, "shadow it". The lock records this beside its grade and changes nothing: no box is
marked a duplicate, and the locked grade, the level reading and the audit stay as they are.

The back photo mirrors the front. In the book frame ``s`` runs from the spine (front: left; back: right) to the open
edge and ``t`` from the top, both as fractions of the cover (the grading result's resolved cover outline, else the
whole photo). Only the flat front and back are read: angled photos are second looks at the flats.

- Corners: on each side the corner_wear box nearest each book corner (within ``CORNER_MARGIN`` of both edges)
  links to the one on the same book corner of the other side. The worse band is kept (a tie keeps the front).
- Spine (comparison only: Robert, 14 Nov, "spine front and spine back should be different"; his reading is
  ``grade_with_corner_links``): the spine_issue
  boxes in the spine strip
  (``s`` < ``SPINE_STRIP``) on both sides are one spine; the side with more counted ticks is kept, the other's
  boxes drop. No tick-to-tick links: by height they match at about chance (plan, "Measured" 3).
- Never linked: two different kinds, tears, creases and every other kind.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence, Tuple

from app.core.bbox import VIRTUAL_CANVAS_SIZE
from app.core.level_grading import LevelGrade, LevelItem, grade_levels

POLICY = "cross_side_link_shadow.v1"
CORNER_MARGIN = 0.16
SPINE_STRIP = 0.14
SIDES = ("front_flat", "back_flat")
_CORNERS = {
    "top_spine": (0.0, 0.0),
    "top_open": (1.0, 0.0),
    "bottom_spine": (0.0, 1.0),
    "bottom_open": (1.0, 1.0),
}

Frame = Tuple[float, float, float, float]
Entry = Tuple[str, Any, LevelItem]   # (view, audit proposal, the level item the lock graded for it)


def cover_frames(source_result: Any) -> dict[str, Optional[Frame]]:
    """Each view's cover box in audit canvas units from a resolved four-corner outline, else None (whole photo)."""
    frames: dict[str, Optional[Frame]] = {}
    for view in getattr(source_result, "views", None) or []:
        slot = getattr(view.view, "value", view.view)
        footprint = getattr(view, "cover_footprint", None)
        frames[slot] = None
        if footprint is None or footprint.state != "resolved" or len(footprint.polygon_xy) != 4:
            continue
        width = footprint.image_width or view.image_width
        height = footprint.image_height or view.image_height
        if width <= 0 or height <= 0:
            continue
        xs = [float(x) / width * VIRTUAL_CANVAS_SIZE for x, _y in footprint.polygon_xy]
        ys = [float(y) / height * VIRTUAL_CANVAS_SIZE for _x, y in footprint.polygon_xy]
        if max(xs) - min(xs) > 0 and max(ys) - min(ys) > 0:
            frames[slot] = (round(min(xs), 2), round(min(ys), 2), round(max(xs), 2), round(max(ys), 2))
    return frames


def _book_point(view: str, bbox: Sequence[float], frame: Optional[Frame]) -> tuple[float, float]:
    x1, y1, x2, y2 = (float(value) for value in bbox[:4])
    fx1, fy1, fx2, fy2 = frame or (0.0, 0.0, float(VIRTUAL_CANVAS_SIZE), float(VIRTUAL_CANVAS_SIZE))
    s = ((x1 + x2) / 2 - fx1) / (fx2 - fx1)
    t = ((y1 + y2) / 2 - fy1) / (fy2 - fy1)
    return (1.0 - s if view == "back_flat" else s), t


def _book_corner(s: float, t: float) -> Optional[str]:
    across = "spine" if s < CORNER_MARGIN else "open" if s > 1 - CORNER_MARGIN else None
    down = "top" if t < CORNER_MARGIN else "bottom" if t > 1 - CORNER_MARGIN else None
    return f"{down}_{across}" if across and down else None


def _band(proposal: Any) -> int:
    return int(proposal.severity_band or 0)


def _ticks(proposal: Any) -> int:
    return max(1, int(proposal.defect_count or 1))


Grader = Callable[[Iterable[LevelItem], Optional[str]], LevelGrade]


def _reading(items: Iterable[LevelItem], page_quality: Optional[str], grader: Grader) -> dict:
    items = list(items)
    result = grader(items, page_quality)
    return {"grade": result.grade, "score": result.score, "items": len(items)}


def cross_side_link_shadow(
    entries: Sequence[Entry],
    frames: Mapping[str, Optional[Frame]],
    page_quality: Optional[str] = None,
    *,
    # Historical diagnostics use the November table. A live lock passes its own grader.
    grader: Grader = grade_levels,
) -> dict:
    """The corner pairs and the one spine, and the level grade each reading would give. Changes nothing."""
    placed = []
    for view, proposal, item in entries:
        if view in SIDES and proposal.bbox and len(proposal.bbox) >= 4:
            s, t = _book_point(view, proposal.bbox, frames.get(view))
            placed.append((view, proposal, s, t))

    # Corners: the box nearest each book corner on each side, same kind only.
    nearest: dict[tuple[str, str], tuple[float, Any]] = {}
    for view, proposal, s, t in placed:
        corner = _book_corner(s, t) if proposal.family == "corner_wear" else None
        if corner is None:
            continue
        cs, ct = _CORNERS[corner]
        distance = abs(s - cs) + abs(t - ct)
        if (view, corner) not in nearest or distance < nearest[(view, corner)][0]:
            nearest[(view, corner)] = (distance, proposal)
    corner_pairs, corner_drop, raised = [], set(), {}
    for corner in _CORNERS:
        if ("front_flat", corner) not in nearest or ("back_flat", corner) not in nearest:
            continue
        front, back = nearest[("front_flat", corner)][1], nearest[("back_flat", corner)][1]
        kept, dropped = (back, front) if _band(back) > _band(front) else (front, back)
        corner_pairs.append({"book_corner": corner, "front_id": front.proposal_id, "back_id": back.proposal_id,
                             "front_band": _band(front), "back_band": _band(back), "kept_id": kept.proposal_id})
        corner_drop.add(("back_flat" if dropped is back else "front_flat", dropped.proposal_id))
        raised[("back_flat" if kept is back else "front_flat", kept.proposal_id)] = max(_band(front), _band(back))

    # One spine: the spine-strip spine_issue boxes of the side with fewer counted ticks drop.
    strip = {side: [p for view, p, s, _t in placed if view == side and p.family == "spine_issue" and s < SPINE_STRIP]
             for side in SIDES}
    spine, spine_drop = None, set()
    if strip["front_flat"] and strip["back_flat"]:
        ticks = {side: sum(_ticks(p) for p in strip[side]) for side in SIDES}
        kept_side = "front_flat" if ticks["front_flat"] >= ticks["back_flat"] else "back_flat"
        other = "back_flat" if kept_side == "front_flat" else "front_flat"
        spine = {"front_ids": [p.proposal_id for p in strip["front_flat"]],
                 "back_ids": [p.proposal_id for p in strip["back_flat"]],
                 "front_ticks": ticks["front_flat"], "back_ticks": ticks["back_flat"],
                 "kept_side": kept_side.removesuffix("_flat")}
        spine_drop = {(other, p.proposal_id) for p in strip[other]}

    def linked(drop: set) -> list[LevelItem]:
        out = []
        for view, proposal, item in entries:
            key = (view, proposal.proposal_id)
            if key in drop:
                continue
            out.append(dataclasses.replace(item, band=raised[key]) if key in raised else item)
        return out

    return {
        "policy": POLICY,
        "mode": "shadow",
        "corner_margin": CORNER_MARGIN,
        "spine_strip": SPINE_STRIP,
        "frames": {side: ("outline" if frames.get(side) else "image") for side in SIDES},
        "corner_pairs": corner_pairs,
        "spine": spine,
        "linked_item_count": len(corner_drop),
        "grade_with_corner_links": _reading(linked(corner_drop), page_quality, grader),
        "grade_with_corner_and_spine_links": _reading(linked(corner_drop | spine_drop), page_quality, grader),
    }
