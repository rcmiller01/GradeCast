"""One scoring observation per unambiguous same-side flat / angle pair.

Only the final audit boxes participate. The original model observations, audit
sessions and training labels stay intact. No front/back or centerfold matching.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from math import isfinite

import numpy as np

from app.core.audit_guide import reviewed_band, scoring_state
from app.core.bbox import VIRTUAL_CANVAS_SIZE as SIZE, sanitize_virtual_bbox
from app.services.locked_regions import (
    MIN_REGISTRATION_INLIERS, MIN_REGISTRATION_INLIER_RATIO, POLICY_VERSION, project_xywh,
)

POLICY = "audited_flat_angle_v1"
SIDES = {"front_angled": "front_flat", "back_angled": "back_flat"}
Key = tuple[str, str]
Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class Mark:
    """A scoring copy. A paired mark retains the flat ID and position for the corner reading."""

    view: str
    audit_session_id: str
    proposal_id: str
    family: str
    bbox: Box
    severity_band: int | None
    attachment_state: str | None
    defect_count: int | None
    color_break: bool | None
    status: str = "accepted"

    @classmethod
    def from_proposal(cls, view, p):
        band = reviewed_band(p.family, p.severity_band, p.defect_count)
        return cls(view, p.audit_session_id, p.proposal_id, p.family, sanitize_virtual_bbox(p.bbox),
                   band, p.attachment_state, p.defect_count, p.color_break)

    @property
    def key(self) -> Key:
        return self.view, self.proposal_id

    def answer(self):
        return {"band": self.severity_band, "state": self.attachment_state,
                "count": self.defect_count, "color_break": self.color_break}

    def evidence(self):
        return {"view": self.view, "id": self.proposal_id, "box": list(self.bbox), **self.answer()}


def _transform(receipt, flat, angle, sizes):
    """Convert the worker's angled-pixels → flat-pixels map into audit canvas units.

    Never infer rotation from dimensions. A failed or inconsistent registration is
    evidence against using a photo-coordinate fallback. Legacy same-aspect photos
    without a registration can match only at very high overlap.
    """
    if flat not in sizes or angle not in sizes:
        return None, "missing_dimensions"
    fw, fh = sizes[flat]
    aw, ah = sizes[angle]
    if min(fw, fh, aw, ah) <= 0:
        return None, "missing_dimensions"
    if receipt is None:
        if abs((fw * ah) / (fh * aw) - 1) <= .03:
            return np.eye(3), "photo_overlap"
        return None, "unknown_rotation"
    try:
        if (receipt["status"] != "anchored" or receipt["policy"] != POLICY_VERSION
                or receipt["angled_view"] != angle or receipt["flat_size"] != [fw, fh]
                or receipt["angled_size"] != [aw, ah]
                or not MIN_REGISTRATION_INLIERS <= receipt["inliers"] <= receipt["matches"]
                or receipt["inliers"] < MIN_REGISTRATION_INLIER_RATIO * receipt["matches"]):
            return None, "unverified_registration"
        matrix = np.asarray(receipt["angled_to_flat"], dtype=np.float64)
        if matrix.shape != (3, 3) or not np.isfinite(matrix).all() or abs(matrix[2, 2]) < 1e-9:
            return None, "invalid_registration"
        matrix = matrix / matrix[2, 2]
        # Bound the transformation in a dimensionless frame before projecting.
        unit = np.diag([1 / fw, 1 / fh, 1]) @ matrix @ np.diag([aw, ah, 1])
        if not np.isfinite(unit).all() or np.linalg.cond(unit) > 1000:
            return None, "invalid_registration"
        return np.diag([SIZE, SIZE, 1]) @ unit @ np.diag([1 / SIZE, 1 / SIZE, 1]), "registration"
    except (KeyError, TypeError, ValueError, OverflowError, np.linalg.LinAlgError):
        return None, "invalid_registration"


def _project(box: Box, matrix: np.ndarray) -> Box | None:
    x, y, right, bottom = box
    # A box straddling the horizon cannot be represented by a finite rectangle.
    z = [matrix[2] @ [u, v, 1] for u in (x, right) for v in (y, bottom)]
    if min(z) <= 0 <= max(z) or min(abs(v) for v in z) < 1e-6:
        return None
    left, top, w, h = project_xywh([x, y, right - x, bottom - y], matrix)
    out = (left, top, left + w, top + h)
    if not all(isfinite(v) for v in out) or w <= 0 or h <= 0:
        return None
    return out


def _corner(box: Box):
    x, y, r, b = box
    cx, cy = (x + r) / 2, (y + b) / 2
    if min(cx, SIZE - cx) <= .13 * SIZE and min(cy, SIZE - cy) <= .13 * SIZE:
        return cx > SIZE / 2, cy > SIZE / 2
    return None


def _overlap(a: Box, b: Box, family: str, method: str):
    """Require local overlap in both axes. No nearest-neighbour-only matches."""
    x, y, r, bottom = a
    u, v, right, end = b
    w, h = r - x, bottom - y
    bw, bh = right - u, end - v
    if min(w, h, bw, bh) <= 0:
        return None
    ix, iy = min(r, right) - max(x, u), min(bottom, end) - max(y, v)
    if min(ix, iy) <= 0:
        return None
    dx, dy = abs(x+r-u-right) / 2, abs(y+bottom-v-end) / 2
    small, large = sorted((w*h, bw*bh))
    ratio = large / small
    overlap = ix * iy / small
    iou = ix * iy / (small + large - ix * iy)
    if method == "photo_overlap":
        ok = iou >= .70 and max(dx, dy) <= .025 * SIZE
    elif family == "corner_wear" and _corner(a) is not None and _corner(a) == _corner(b):
        # The two photos can show different amounts of a bent corner.
        ok = max(dx, dy) <= .05 * SIZE and overlap >= .25 and ratio <= 5
    elif family == "missing_piece":
        # An oblique photo can expand a thin strip of missing paper along an edge.
        ok = (ratio <= 7 and overlap >= .55 and dx <= .025*SIZE + .15*min(w, bw)
              and dy <= .025*SIZE + .15*min(h, bh))
    else:
        ok = (ratio <= 3 and overlap >= .60 and dx <= .02*SIZE + .10*min(w, bw)
              and dy <= .02*SIZE + .10*min(h, bh))
    if ok:
        return {"iou": round(iou, 4), "smaller_covered": round(overlap, 4), "area_ratio": round(ratio, 4)}
    return None


def _rank(p: Mark):
    if p.family == "detached_cover":
        return ({"one_staple": 1, "detached": 2, "detached_split": 3}[p.attachment_state], 0, 0)
    fixed = scoring_state(p.family, p.attachment_state) is not None
    return (p.severity_band or 0, int(fixed), p.defect_count or 1)


def _combine(flat: Mark, angle: Mark):
    # A count describes marks of the selected severity. Do not invent a larger
    # group at the worse band, count ticks twice, or combine incompatible states.
    chosen = max((flat, angle), key=_rank)
    color = max((flat, angle), key=lambda p: {None: 0, False: 1, True: 2}[p.color_break])
    result = replace(flat, severity_band=chosen.severity_band, defect_count=chosen.defect_count,
                     attachment_state=chosen.attachment_state, color_break=color.color_break)
    return result, {
        "family": flat.family, "flat": flat.evidence(), "angled": angle.evidence(), "resolved": result.answer(),
        "band_source": chosen.view, "count_source": chosen.view, "color_source": color.view,
    }


def review_matches(cases: list[dict]) -> dict[Key, str | None]:
    """Limit manual links to a kept, same-family flat mark on this side of this copy."""
    kept = {(c["view"], p["id"]): p for c in cases for p in c["proposals"]
            if p.get("status") == "accepted" and p.get("family") != "custom"}
    choices, reserved = {}, set()
    for key, p in kept.items():
        answer = p.get("viewMatch")
        if not answer:
            continue
        view, _ = key
        if view not in SIDES:
            raise ValueError("Choose a flat match on the angled photo only.")
        if answer["mode"] == "distinct":
            choices[key] = None
            continue
        target = SIDES[view], answer["flatId"]
        if target not in kept or kept[target]["family"] != p["family"] or target in reserved:
            raise ValueError("Choose one unused, kept flat box of the same kind on this side, or keep the angle separate.")
        choices[key] = target[1]
        reserved.add(target)
    return choices


def match_observations(marks: list[Mark], registrations: dict, sizes: dict, choices: dict[Key, str | None] | None = None):
    """Only unique edges can pair automatically. Ambiguous neighbours stay separate."""
    groups = defaultdict(list)
    by_key = {}
    for p in sorted(marks, key=lambda m: m.key):
        groups[p.view, p.family].append(p)
        by_key[p.key] = p
    sides, pairs, ambiguous, distinct = {}, [], [], []
    reserved = set()
    for key, target in sorted((choices or {}).items()):
        if key not in by_key or key[0] not in SIDES:
            raise ValueError("Recheck the angled box before choosing a flat match.")
        reserved.add(key)
        if target is None:
            distinct.append({"view": key[0], "id": key[1]})
            continue
        primary = SIDES[key[0]], target
        if primary in reserved or primary not in by_key or by_key[primary].family != by_key[key].family:
            raise ValueError("The selected flat box changed. Review the link before finishing.")
        reserved.add(primary)
        by_key[primary], event = _combine(by_key[primary], by_key.pop(key))
        pairs.append({**event, "method": "reviewer"})
    for angle, flat in SIDES.items():
        matrix, method = _transform(registrations.get(flat), flat, angle, sizes)
        sides[flat] = method
        if matrix is None:
            continue
        edges = []
        for (view, kind), rows in list(groups.items()):
            if view != angle or (flat, kind) not in groups:
                continue
            for other in rows:
                if other.key in reserved:
                    continue
                projected = _project(other.bbox, matrix)
                if projected is None:
                    continue
                for primary in groups[flat, kind]:
                    if primary.key in reserved:
                        continue
                    metrics = _overlap(primary.bbox, projected, kind, method)
                    if metrics:
                        edges.append((primary, other, projected, metrics))
        degree = Counter(p.key for f, a, _, _ in edges for p in (f, a))
        for f, a, projected, metrics in edges:
            if degree[f.key] != 1 or degree[a.key] != 1:
                ambiguous.append({"flat_view": flat, "flat_id": f.proposal_id, "angled_id": a.proposal_id})
                continue
            by_key[f.key], event = _combine(f, a)
            del by_key[a.key]
            pairs.append({**event, "method": method, "projected_box": [round(x, 2) for x in projected], **metrics})
    return list(by_key.values()), {"policy": POLICY, "frames": sides, "pairs": pairs, "distinct": distinct, "ambiguous": ambiguous}
