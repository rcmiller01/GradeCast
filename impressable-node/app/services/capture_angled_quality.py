"""Conservative blur refinement for angled cover captures.

The ordinary blur check is deliberately retained as the safety floor.  This
module only uses a native-pixel cover interior when a complete, unambiguous
cover boundary can be found; it never warps or resizes the source image.
"""

import math
from typing import Any

import numpy as np

from app.services.image_quality_service import (
    ImageQualityService,
    QualityCheckResult,
    QualityIssue,
    cv2,
)


def _angle(a: np.ndarray, b: np.ndarray) -> float:
    cosine = np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b))
    return math.degrees(math.acos(float(np.clip(cosine, -1.0, 1.0))))


def complete_cover_boundary(image: np.ndarray) -> dict[str, Any] | None:
    """Find one conservative, complete cover quadrilateral.

    The candidate may be a perspective trapezoid.  A generic sharp rectangle
    in the background is insufficient unless it also satisfies the cover
    proportions, interior margin, and contour support checks.
    """
    if cv2 is None or image.ndim < 2:
        return None
    height, width = image.shape[:2]
    scale = min(1.0, 1000 / max(height, width))
    small = cv2.resize(image, (max(1, round(width * scale)), max(1, round(height * scale))), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY) if small.ndim == 3 else small
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    sh, sw = gray.shape
    candidates: list[dict[str, Any]] = []
    for low, high in ((30, 90), (60, 160)):
        edges = cv2.Canny(gray, low, high)
        edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            area = cv2.contourArea(contour)
            fraction = area / (sw * sh)
            if not 0.35 <= fraction <= 0.90:
                continue
            perimeter = cv2.arcLength(contour, True)
            quad = cv2.approxPolyDP(contour, 0.02 * perimeter, True)
            if len(quad) != 4 or not cv2.isContourConvex(quad):
                continue
            points = quad[:, 0, :].astype(float)
            margin = 0.015 * min(sw, sh)
            if (np.any(points[:, 0] < margin) or np.any(points[:, 0] > sw - margin)
                    or np.any(points[:, 1] < margin) or np.any(points[:, 1] > sh - margin)):
                continue
            vectors = np.roll(points, -1, axis=0) - points
            lengths = np.linalg.norm(vectors, axis=1)
            if np.any(lengths <= 0):
                continue
            corners = [_angle(-vectors[i - 1], vectors[i]) for i in range(4)]
            if min(corners) < 55 or max(corners) > 125:
                continue
            if any(max(lengths[i], lengths[i + 2]) / min(lengths[i], lengths[i + 2]) > 1.35 for i in (0, 1)):
                continue
            sides = ((lengths[0] + lengths[2]) / 2, (lengths[1] + lengths[3]) / 2)
            aspect = max(sides) / min(sides)
            if not 1.2 <= aspect <= 2.4:
                continue
            # Contour must explain most of the proposed boundary, rather than
            # being an arbitrary four-line keyboard/background rectangle.
            contour_fill = area / max(cv2.contourArea(quad), 1.0)
            if contour_fill < 0.97:
                continue
            candidates.append({
                "points": points / np.array([sw, sh]) * np.array([width, height]),
                "area_fraction": fraction,
                "boundary_confidence": min(1.0, 0.65 + 0.35 * contour_fill),
                "corners": corners,
                "aspect": aspect,
                "method": "complete_cover_boundary",
            })
    if not candidates:
        # A perspective cover often has a weak or interrupted perimeter.  Use
        # segmentation only as a fallback, and fit the quadrilateral to the
        # segmented contour's convex hull.  A minimum-area rectangle is unsafe
        # here: it can span the table or a keyboard beside an angled cover.
        segment_scale = min(1.0, 640 / max(height, width))
        segmented = cv2.resize(
            image,
            (max(1, round(width * segment_scale)), max(1, round(height * segment_scale))),
            interpolation=cv2.INTER_AREA,
        )
        seg_height, seg_width = segmented.shape[:2]
        seg_rgb = (
            segmented
            if segmented.ndim == 3
            else cv2.cvtColor(segmented, cv2.COLOR_GRAY2RGB)
        )
        seg_gray = cv2.cvtColor(seg_rgb, cv2.COLOR_RGB2GRAY)
        # Match the flat gate on the actual segmentation input. With no
        # contrast there is no usable boundary and GrabCut can stall.
        if int(seg_gray.max()) - int(seg_gray.min()) < 4:
            return None
        seg_edges = cv2.Canny(seg_gray, 30, 120)
        seg_edges = cv2.morphologyEx(
            seg_edges, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8)
        )
        grabcut_mask = np.zeros((seg_height, seg_width), np.uint8)
        background_model = np.zeros((1, 65), np.float64)
        foreground_model = np.zeros((1, 65), np.float64)
        seed = max(2, round(min(seg_height, seg_width) * 0.01))
        try:
            cv2.setRNGSeed(0)
            cv2.grabCut(
                seg_rgb,
                grabcut_mask,
                (seed, seed, seg_width - 2 * seed, seg_height - 2 * seed),
                background_model,
                foreground_model,
                2,
                cv2.GC_INIT_WITH_RECT,
            )
        except cv2.error:
            pass
        else:
            foreground = np.where(
                (grabcut_mask == cv2.GC_FGD) | (grabcut_mask == cv2.GC_PR_FGD),
                255,
                0,
            ).astype(np.uint8)
            close_size = max(3, round(min(seg_height, seg_width) * 0.01))
            if close_size % 2 == 0:
                close_size += 1
            foreground = cv2.morphologyEx(
                foreground,
                cv2.MORPH_CLOSE,
                np.ones((close_size, close_size), np.uint8),
            )
            regions, _ = cv2.findContours(
                foreground, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
            )
            if regions:
                region = max(regions, key=cv2.contourArea)
                region_area = cv2.contourArea(region)
                hull = cv2.convexHull(region)
                hull_area = cv2.contourArea(hull)
                perimeter = cv2.arcLength(hull, True)
                for epsilon in (0.025, 0.04, 0.06):
                    quad = cv2.approxPolyDP(hull, epsilon * perimeter, True)
                    if len(quad) != 4 or not cv2.isContourConvex(quad):
                        continue
                    points = quad[:, 0, :].astype(float)
                    margin = 0.01 * min(seg_width, seg_height)
                    if (
                        np.any(points[:, 0] <= margin)
                        or np.any(points[:, 0] >= seg_width - margin)
                        or np.any(points[:, 1] <= margin)
                        or np.any(points[:, 1] >= seg_height - margin)
                    ):
                        continue
                    vectors = np.roll(points, -1, axis=0) - points
                    lengths = np.linalg.norm(vectors, axis=1)
                    if np.any(lengths <= 0):
                        continue
                    corners = [_angle(-vectors[i - 1], vectors[i]) for i in range(4)]
                    if min(corners) < 55 or max(corners) > 125:
                        continue
                    if any(
                        max(lengths[i], lengths[i + 2])
                        / min(lengths[i], lengths[i + 2])
                        > 1.5
                        for i in (0, 1)
                    ):
                        continue
                    sides = (
                        (lengths[0] + lengths[2]) / 2,
                        (lengths[1] + lengths[3]) / 2,
                    )
                    aspect = max(sides) / min(sides)
                    if not 1.2 <= aspect <= 2.4:
                        continue
                    quad_area = cv2.contourArea(quad)
                    area_fraction = quad_area / (seg_width * seg_height)
                    if not 0.35 <= area_fraction <= 0.90:
                        continue
                    if hull_area <= 0 or region_area / hull_area < 0.72:
                        continue
                    # Every side needs some independent image-edge support.
                    # This rejects a smooth segmentation blob whose fitted
                    # hull would otherwise invent a cover boundary.
                    distance_to_edge = cv2.distanceTransform(
                        (seg_edges == 0).astype(np.uint8), cv2.DIST_L2, 3
                    )
                    edge_support = []
                    for start, end in zip(points, np.roll(points, -1, axis=0)):
                        samples = np.linspace(start, end, 100)
                        sample_x = np.clip(
                            np.rint(samples[:, 0]).astype(int), 0, seg_width - 1
                        )
                        sample_y = np.clip(
                            np.rint(samples[:, 1]).astype(int), 0, seg_height - 1
                        )
                        edge_support.append(
                            float(np.mean(distance_to_edge[sample_y, sample_x] <= 5))
                        )
                    if (
                        float(np.mean(edge_support)) < 0.24
                        or min(edge_support) < 0.05
                        or sum(value >= 0.15 for value in edge_support) < 3
                    ):
                        continue
                    candidates.append(
                        {
                            "points": points
                            / np.array([seg_width, seg_height])
                            * np.array([width, height]),
                            "area_fraction": area_fraction,
                            "boundary_confidence": round(
                                min(1.0, 0.72 + 0.12 * float(np.mean(edge_support))),
                                3,
                            ),
                            "corners": corners,
                            "aspect": aspect,
                            "method": "complete_cover_boundary",
                            "boundary_source": "foreground_contour",
                            "edge_support": edge_support,
                            "foreground_fill": region_area / hull_area,
                        }
                    )
                    break
    if not candidates:
        return None
    candidates.sort(key=lambda c: c["area_fraction"], reverse=True)
    best = candidates[0]
    # Competing similarly-sized boundaries make the region unsafe to trust.
    for other in candidates[1:]:
        if other["area_fraction"] >= best["area_fraction"] * 0.85:
            a = np.round(best["points"]).astype(np.float32)
            b = np.round(other["points"]).astype(np.float32)
            intersection, _ = cv2.intersectConvexConvex(a, b)
            union = cv2.contourArea(a) + cv2.contourArea(b) - intersection
            # The two Canny passes commonly return the same boundary.  Only
            # treat genuinely different same-sized candidates as ambiguous.
            if union <= 0 or intersection / union < 0.80:
                return None
    return best


def _native_cover_blur(image: np.ndarray, boundary: dict[str, Any]) -> tuple[float, float, int] | None:
    """Return (variance, support, tiles_used) on an inset native ROI."""
    if cv2 is None:
        return None
    height, width = image.shape[:2]
    points = np.asarray(boundary["points"], dtype=np.float32)
    mask = np.zeros((height, width), np.uint8)
    cv2.fillPoly(mask, [np.round(points).astype(np.int32)], 255)
    inset = max(4, round(min(height, width) * 0.06))
    # Distance transform avoids constructing a huge O(inset^2) ellipse on
    # high-resolution originals while giving the same geometric contract.
    interior = cv2.distanceTransform(mask, cv2.DIST_L2, 5) > inset
    # Keep the score on the central portion of the validated cover.  This
    # avoids table/keyboard pixels while retaining enough cover artwork to
    # measure focus on oblique views whose edges are naturally softer.
    center_fraction = float(boundary.get("center_fraction", 0.50))
    center_fraction = min(0.9, max(0.3, center_fraction))
    center_width = round(width * center_fraction)
    center_height = round(height * center_fraction)
    x0 = max(0, (width - center_width) // 2)
    y0 = max(0, (height - center_height) // 2)
    center = np.zeros((height, width), dtype=bool)
    center[y0 : y0 + center_height, x0 : x0 + center_width] = True
    interior &= center
    interior = interior.astype(np.uint8) * 255
    if int(np.count_nonzero(interior)) < height * width * 0.08:
        return None
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY) if image.ndim == 3 else image
    lap = cv2.Laplacian(gray, cv2.CV_64F)
    values = lap[interior > 0]
    if values.size < 1000:
        return None
    variance = float(values.var())
    tile_values: list[float] = []
    ys, xs = np.where(interior > 0)
    for row in range(3):
        for col in range(3):
            x0, x1 = width * col / 3, width * (col + 1) / 3
            y0, y1 = height * row / 3, height * (row + 1) / 3
            tile = interior[int(y0):int(y1), int(x0):int(x1)] > 0
            if np.count_nonzero(tile) >= max(100, tile.size * 0.08):
                tile_values.append(float(lap[int(y0):int(y1), int(x0):int(x1)][tile].var()))
    tile_threshold = float(boundary.get("tile_variance_threshold", 50))
    support = sum(value >= tile_threshold for value in tile_values) / max(1, len(tile_values))
    return variance, float(support), len(tile_values)


class CaptureAngledQualityService(ImageQualityService):
    """Use a cover-interior blur measurement for angled views conservatively."""

    def _check_blur(self, img_array: np.ndarray) -> QualityCheckResult:
        base = super()._check_blur(img_array)
        details = dict(base.details)
        details.update({"blur_method": "full_frame", "refinement_decision": "unchanged"})
        blur_cfg = self.thresholds.get("blur") if isinstance(self.thresholds, dict) else {}
        if not isinstance(blur_cfg, dict) or blur_cfg.get("angled_region_enabled") is not True:
            return QualityCheckResult(base.issue, base.severity, base.score, base.message, details)
        boundary = complete_cover_boundary(img_array)
        if boundary is None:
            details["refinement_decision"] = "no_reliable_cover_boundary"
            return QualityCheckResult(base.issue, base.severity, base.score, base.message, details)
        boundary = dict(boundary)
        boundary["tile_variance_threshold"] = self._threshold(
            "blur", "angled_tile_support_variance", 50
        )
        boundary["center_fraction"] = self._threshold(
            "blur", "angled_cover_center_fraction", 0.50
        )
        regional = _native_cover_blur(img_array, boundary)
        if regional is None:
            details["refinement_decision"] = "cover_interior_unusable"
            return QualityCheckResult(base.issue, base.severity, base.score, base.message, details)
        variance, support, tiles = regional
        details.update({
            "blur_method": "full_frame_plus_native_cover_interior",
            "cover_boundary_confidence": boundary["boundary_confidence"],
            "cover_boundary_source": boundary.get("boundary_source", "edge_contour"),
            "cover_roi_laplacian_variance": round(variance, 2),
            "cover_roi_tile_support": round(support, 3),
            "cover_roi_tiles_used": tiles,
            "refinement_decision": "unchanged",
        })
        # Full-frame severe is always at least a warning.  This is the hard
        # safety floor requested by the product gate.
        severe_floor = self._threshold("blur", "angled_severe_region_floor", 50)
        severe_support = self._threshold("blur", "angled_severe_support", 0.55)
        moderate_floor = self._threshold("blur", "angled_moderate_region_floor", 100)
        moderate_support = self._threshold("blur", "angled_moderate_support", 0.67)
        if base.severity == "severe" and variance >= severe_floor and support >= severe_support:
            details["refinement_decision"] = "severe_to_moderate_warning"
            return QualityCheckResult(QualityIssue.BLUR, "moderate", min(base.score, 59.9),
                                      "Image appears soft outside the detected cover interior; review before grading.", details)
        if base.severity == "moderate" and variance >= moderate_floor and support >= moderate_support:
            details["refinement_decision"] = "moderate_to_mild"
            return QualityCheckResult(QualityIssue.BLUR, "mild", max(base.score, 60.0),
                                      "", details)
        return QualityCheckResult(base.issue, base.severity, base.score, base.message, details)
