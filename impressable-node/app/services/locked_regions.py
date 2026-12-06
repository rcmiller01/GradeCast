"""Locked region rules for staged triage (owner-labelled X-Men #241, 2026-09-24).

Pure geometry used before any model call:

* ``order_cover_quad`` turns an automatic flat-view cover footprint into cover
  corners ordered top-left, top-right, bottom-right, bottom-left.
* ``register_views`` maps an angled photo onto its flat photo with feature
  matching (no cover corners needed); it returns ``None`` below a match floor so
  callers fall back to judging the angled view on its own.
* ``apply_cover_stages`` applies the three routing rules proven on the bench:
  boxes wholly off the cover (+32 px) leave the queue, corner_wear and
  spine_stress outside their cover zones go to spatial review, and corner_wear
  inside a corner zone at score >= 0.04 fuses into one box per corner.
  With a clip margin, every box it keeps is trimmed to the cover plus that
  margin, so edge boxes stop reaching across the table. With a minimum
  on-cover share, boxes lying almost entirely on the table also leave the queue
  before any model call.

Nothing here judges, grades, or discards silently: every routed row gets a
disposition for the triage receipt.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

import cv2
import numpy as np

POLICY_VERSION = "locked_regions.v1"
CORNER_FRACTION = 0.15
SPINE_FRACTION = 0.15
# Geometry is relative to the cover, so it behaves the same at any photo resolution.
# 0.014 of cover height = the former 32 px on a ~2,250 px cover (2400 px working image).
OFFBOOK_MARGIN_FRACTION = 0.014
CORNER_SCORE_FLOOR = 0.04
MIN_REGISTRATION_INLIERS = 150
MIN_REGISTRATION_INLIER_RATIO = 0.5
REGISTRATION_RNG_SEED = 241
CORNER_NAMES = ("top_left", "top_right", "bottom_right", "bottom_left")
_CORNER_UV = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))
_UNIT = np.float32([[0, 0], [1, 0], [1, 1], [0, 1]])


def order_cover_quad(polygon: Sequence[Sequence[float]] | None,
                     image_size: tuple[int, int]) -> np.ndarray | None:
    """Four cover corners (TL, TR, BR, BL) from an upright flat-view footprint polygon."""
    if not polygon or len(polygon) < 4:
        return None
    points = np.float32(polygon).reshape(-1, 2)
    if not np.isfinite(points).all():
        return None
    if len(points) != 4:
        hull = cv2.convexHull(points)
        approx = cv2.approxPolyDP(hull, 0.02 * cv2.arcLength(hull, True), True).reshape(-1, 2)
        points = approx if len(approx) == 4 else cv2.boxPoints(cv2.minAreaRect(hull))
    points = np.float32(points)
    sums, diffs = points.sum(axis=1), points[:, 1] - points[:, 0]
    quad = np.float32([points[np.argmin(sums)], points[np.argmin(diffs)],
                       points[np.argmax(sums)], points[np.argmax(diffs)]])
    width, height = image_size
    if len({tuple(p) for p in quad.tolist()}) != 4 or not cv2.isContourConvex(quad):
        return None
    if abs(cv2.contourArea(quad)) < 0.2 * width * height:
        return None
    return quad


def register_views(angled_bgr: np.ndarray, flat_bgr: np.ndarray) -> dict[str, Any] | None:
    """Homography mapping angled-photo pixels to flat-photo pixels, or None if weak.

    FLANN's randomized trees and MAGSAC sampling draw from OpenCV's RNG; a fixed
    seed keeps the mapping, and so the anchored receipt, identical on a rerun.
    """
    cv2.setRNGSeed(REGISTRATION_RNG_SEED)
    sift = cv2.SIFT_create(nfeatures=8000)
    k1, d1 = sift.detectAndCompute(cv2.cvtColor(angled_bgr, cv2.COLOR_BGR2GRAY), None)
    k2, d2 = sift.detectAndCompute(cv2.cvtColor(flat_bgr, cv2.COLOR_BGR2GRAY), None)
    if d1 is None or d2 is None or len(k1) < 8 or len(k2) < 8:
        return None
    matches = cv2.FlannBasedMatcher(dict(algorithm=1, trees=5), dict(checks=64)).knnMatch(d1, d2, k=2)
    good = [pair[0] for pair in matches if len(pair) == 2 and pair[0].distance < 0.7 * pair[1].distance]
    if len(good) < MIN_REGISTRATION_INLIERS:
        return None
    src = np.float32([k1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    dst = np.float32([k2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    homography, mask = cv2.findHomography(src, dst, cv2.USAC_MAGSAC, 5.0)
    if homography is None or mask is None:
        return None
    inliers = int(mask.sum())
    if inliers < MIN_REGISTRATION_INLIERS or inliers < MIN_REGISTRATION_INLIER_RATIO * len(good):
        return None
    return {"angled_to_flat": homography, "flat_to_angled": np.linalg.inv(homography),
            "matches": len(good), "inliers": inliers, "policy": POLICY_VERSION}


def project_xywh(box: Sequence[float], homography: np.ndarray) -> list[float]:
    """Axis-aligned bounds of a projected [x, y, w, h] box."""
    x, y, w, h = (float(v) for v in box)
    pts = np.float32([[[x, y]], [[x + w, y]], [[x + w, y + h]], [[x, y + h]]])
    m = cv2.perspectiveTransform(pts, homography).reshape(-1, 2)
    (x1, y1), (x2, y2) = m.min(axis=0), m.max(axis=0)
    return [float(x1), float(y1), float(x2 - x1), float(y2 - y1)]


def _cover_uv(box: Sequence[float], to_unit: np.ndarray) -> tuple[float, float]:
    x, y, w, h = (float(v) for v in box)
    u, v = cv2.perspectiveTransform(np.float32([[[x + w / 2, y + h / 2]]]), to_unit)[0, 0]
    return float(u), float(v)


def cover_height(quad: np.ndarray) -> float:
    """Mean length of the cover's left and right sides, in pixels."""
    quad = np.float32(quad)
    return float((np.linalg.norm(quad[3] - quad[0]) + np.linalg.norm(quad[2] - quad[1])) / 2.0)


def _wholly_off_cover(box: Sequence[float], quad: np.ndarray) -> bool:
    x, y, w, h = (float(v) for v in box)
    margin = OFFBOOK_MARGIN_FRACTION * cover_height(quad)
    corners = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    if any(cv2.pointPolygonTest(quad, (float(px), float(py)), True) >= -margin for px, py in corners):
        return False
    cover_pts = [tuple(p) for p in quad.tolist()]
    if any(x - margin <= px <= x + w + margin and y - margin <= py <= y + h + margin
           for px, py in cover_pts):
        return False
    return True


def _grown_quad(quad: np.ndarray, margin: float) -> np.ndarray:
    """The cover quad with every side moved ``margin`` pixels outward."""
    quad = np.float32(quad)
    center = quad.mean(axis=0)
    lines = []
    for index in range(4):
        start, end = quad[index], quad[(index + 1) % 4]
        direction = (end - start) / np.linalg.norm(end - start)
        normal = np.array([-direction[1], direction[0]])
        if (center - start) @ normal > 0:
            normal = -normal
        lines.append((start + normal * margin, direction))
    corners = []
    for index in range(4):
        (p1, d1), (p2, d2) = lines[index - 1], lines[index]
        t = np.linalg.solve(np.array([d1, -d2]).T, p2 - p1)
        corners.append(p1 + t[0] * d1)
    return np.float32(corners)


def clip_box_to_cover(box: Sequence[float], grown_quad: np.ndarray) -> list[float] | None:
    """Box [x, y, w, h] trimmed to the grown cover, or None when it doesn't touch it."""
    x, y, w, h = (float(v) for v in box)
    rect = np.float32([[x, y], [x + w, y], [x + w, y + h], [x, y + h]])
    area, polygon = cv2.intersectConvexConvex(rect, np.float32(grown_quad))
    if area <= 0.0 or polygon is None:
        return None
    polygon = polygon.reshape(-1, 2)
    x1, y1 = float(polygon[:, 0].min()), float(polygon[:, 1].min())
    x2, y2 = float(polygon[:, 0].max()), float(polygon[:, 1].max())
    return [x1, y1, x2 - x1, y2 - y1]


def on_cover_share(box: Sequence[float], quad: np.ndarray) -> float:
    """Fraction of box [x, y, w, h] that lies inside the cover quad."""
    x, y, w, h = (float(v) for v in box)
    if w <= 0.0 or h <= 0.0:
        return 0.0
    rect = np.float32([[x, y], [x + w, y], [x + w, y + h], [x, y + h]])
    area, _polygon = cv2.intersectConvexConvex(rect, np.float32(quad))
    return max(0.0, float(area)) / (w * h)


def _clip_row(row: dict[str, Any], grown_quad: np.ndarray | None) -> bool:
    if grown_quad is None:
        return False
    clipped = clip_box_to_cover(row["bbox"], grown_quad)
    if clipped is None or all(abs(a - b) < 0.5 for a, b in zip(clipped, row["bbox"])):
        return False
    row["pre_clip_bbox"] = [float(v) for v in row["bbox"]]
    row["bbox"] = clipped
    return True


def apply_cover_stages(rows: Iterable[Mapping[str, Any]], quad: np.ndarray | None,
                       spine_edge: str, clip_margin: float | None = None,
                       min_on_cover: float | None = None) -> dict[str, Any]:
    """Route raw rows through off-book, cover-zone, and corner-fusion rules.

    ``rows`` carry ``bbox`` [x, y, w, h] in the quad's coordinates, ``class_name``,
    ``confidence``, and ``detection_id``. Without a quad every row passes through.
    Returns ``forward`` rows (to region grouping), ``fused_corners`` (one per corner),
    and ``dispositions`` for every held-back row. With ``clip_margin`` (a fraction of
    the cover height) every kept box is trimmed to the cover grown by that margin (the original is kept as
    ``pre_clip_bbox``). With ``min_on_cover`` a box whose share inside the cover
    (measured before clipping) is below it is held back as ``off_book``.
    """
    rows = [dict(row) for row in rows]
    if quad is None:
        return {"forward": rows, "fused_corners": [], "dispositions": [],
                "status": "no_cover_quad_pass_through", "policy": POLICY_VERSION}
    to_unit = cv2.getPerspectiveTransform(np.float32(quad), _UNIT)
    grown = (_grown_quad(quad, clip_margin * cover_height(quad))
             if clip_margin is not None else None)
    clipped_count = 0
    forward, dispositions = [], []
    corner_members: dict[str, list[dict[str, Any]]] = {name: [] for name in CORNER_NAMES}
    for row in rows:
        box = row["bbox"]
        family = str(row.get("class_name") or "")
        if _wholly_off_cover(box, np.float32(quad)):
            dispositions.append({"detection_id": row.get("detection_id"), "action": "off_book"})
            continue
        if min_on_cover is not None:
            share = on_cover_share(box, quad)
            if share < min_on_cover:
                dispositions.append({"detection_id": row.get("detection_id"), "action": "off_book",
                                     "reason": "mostly_off_cover", "on_cover_share": round(share, 3)})
                continue
        u, v = _cover_uv(box, to_unit)
        clipped_count += _clip_row(row, grown)
        if family == "corner_wear":
            distances = [max(abs(u - cu), abs(v - cv)) for cu, cv in _CORNER_UV]
            index = int(np.argmin(distances))
            score = float(row.get("confidence") or 0.0)
            if distances[index] <= CORNER_FRACTION and score >= CORNER_SCORE_FLOOR:
                corner_members[CORNER_NAMES[index]].append(row)
            else:
                dispositions.append({
                    "detection_id": row.get("detection_id"), "action": "corner_review",
                    "reason": ("outside_corner_zone" if distances[index] > CORNER_FRACTION
                               else "below_corner_score_floor")})
            continue
        if family == "spine_stress":
            distance = u if spine_edge == "left" else 1.0 - u
            if not (-0.05 <= distance <= SPINE_FRACTION and -0.05 <= v <= 1.05):
                dispositions.append({"detection_id": row.get("detection_id"),
                                     "action": "spatial_review", "reason": "outside_spine_zone"})
                continue
        forward.append(row)
    fused = []
    for name in CORNER_NAMES:
        members = sorted(corner_members[name], key=lambda r: -float(r.get("confidence") or 0.0))
        if not members:
            continue
        x1 = min(m["bbox"][0] for m in members)
        y1 = min(m["bbox"][1] for m in members)
        x2 = max(m["bbox"][0] + m["bbox"][2] for m in members)
        y2 = max(m["bbox"][1] + m["bbox"][3] for m in members)
        fused.append({"comic_corner": name, "bbox": [x1, y1, x2 - x1, y2 - y1],
                      "peak_score": float(members[0].get("confidence") or 0.0),
                      "members": members})
    return {"forward": forward, "fused_corners": fused, "dispositions": dispositions,
            "status": "applied", "policy": POLICY_VERSION, "clipped_count": clipped_count,
            "clip_margin": clip_margin, "min_on_cover": min_on_cover}
