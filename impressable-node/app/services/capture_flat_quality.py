"""Prefer a complete page boundary to artwork lines for flat-capture skew."""

import math

import numpy as np

from app.services.image_quality_service import (
    ImageQualityService, QualityCheckResult, QualityIssue, cv2,
)


def page_boundary_skew(image: np.ndarray) -> dict | None:
    """Return a conservative edge angle only for a large, uncut rectangle.

    Interior illustration strokes are not evidence of camera rotation. When
    there is no plausible complete page, or competing boundaries disagree,
    callers retain the existing line-based check. This does not crop, rotate,
    or change the source image or annotation coordinates.
    """
    if cv2 is None:
        return None
    height, width = image.shape[:2]
    scale = min(1.0, 700 / max(height, width))
    small = cv2.resize(image, (round(width * scale), round(height * scale)),
                       interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY) if small.ndim == 3 else small
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    height, width = gray.shape
    candidates = []
    for low, high in ((30, 90), (60, 160)):
        edges = cv2.Canny(gray, low, high)
        edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            area = cv2.contourArea(contour)
            if not 0.35 <= area / (height * width) <= 0.90:
                continue
            quad = cv2.approxPolyDP(contour, 0.02 * cv2.arcLength(contour, True), True)
            if len(quad) != 4 or not cv2.isContourConvex(quad):
                continue
            points = quad[:, 0, :].astype(float)
            # A frame edge or clipped page cannot certify a complete boundary.
            if (np.any(points[:, 0] < width * 0.015)
                    or np.any(points[:, 0] > width * 0.985)
                    or np.any(points[:, 1] < height * 0.015)
                    or np.any(points[:, 1] > height * 0.985)):
                continue
            quad_area = cv2.contourArea(quad)
            if abs(area - quad_area) > quad_area * 0.03:
                continue
            vectors = np.roll(points, -1, axis=0) - points
            lengths = np.linalg.norm(vectors, axis=1)
            if lengths.min() == 0:
                continue
            if any(max(lengths[i], lengths[i + 2]) / min(lengths[i], lengths[i + 2]) > 1.2
                   for i in (0, 1)):
                continue
            sides = [(lengths[0] + lengths[2]) / 2, (lengths[1] + lengths[3]) / 2]
            if not 1.2 <= max(sides) / min(sides) <= 2.2:
                continue
            interior = []
            for i in range(4):
                cosine = np.dot(-vectors[i - 1], vectors[i]) / (lengths[i - 1] * lengths[i])
                interior.append(math.degrees(math.acos(float(np.clip(cosine, -1, 1)))))
            if min(interior) < 70 or max(interior) > 110:
                continue
            angles = [((math.degrees(math.atan2(y, x)) + 45) % 90) - 45 for x, y in vectors]
            if any(abs(angles[i] - angles[i + 2]) > 8 for i in (0, 1)):
                continue
            candidates.append({
                "area_fraction": area / (height * width),
                "skew_angle": max(abs(angle) for angle in angles),
                "edge_angles": angles,
                "boundary_normalized": (points / np.array([width, height])).tolist(),
            })

    # Worn edges, low contrast, or a shadow can split an otherwise complete
    # cover perimeter into several contours.  Segment the dominant foreground
    # object as a fallback, then apply the same geometric contract to its
    # minimum-area rectangle.  This is deliberately not a generic "largest
    # rectangle" rule: all four fitted corners must be visible, the foreground
    # must substantially fill the rectangle, and the result must have comic
    # proportions.  Artwork and background Hough lines therefore cannot
    # certify a page on their own.
    # Uniform/near-uniform frames have no foreground color model to segment.
    # OpenCV's graph cut can take minutes on that degenerate input, while its
    # result cannot satisfy the edge-support contract below.
    if int(gray.max()) - int(gray.min()) < 4:
        return None
    segmentation_image = (
        small if small.ndim == 3 else cv2.cvtColor(small, cv2.COLOR_GRAY2RGB)
    )
    grabcut_mask = np.zeros(gray.shape, np.uint8)
    background_model = np.zeros((1, 65), np.float64)
    foreground_model = np.zeros((1, 65), np.float64)
    inset = max(2, round(min(height, width) * 0.005))
    try:
        # GrabCut seeds its color clusters from OpenCV's thread-local RNG.
        # Fixing that seed keeps the quality verdict stable across retries.
        cv2.setRNGSeed(0)
        cv2.grabCut(
            segmentation_image,
            grabcut_mask,
            (inset, inset, width - 2 * inset, height - 2 * inset),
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
        close_size = max(3, round(min(height, width) * 0.012))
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
            rectangle = cv2.minAreaRect(region)
            rect_width, rect_height = rectangle[1]
            rect_area = rect_width * rect_height
            if rect_area:
                points = cv2.boxPoints(rectangle).astype(float)
                area_fraction = rect_area / (height * width)
                rectangular_fill = region_area / rect_area
                aspect = max(rect_width, rect_height) / min(rect_width, rect_height)
                # minAreaRect can extrapolate a sub-pixel beyond the image for
                # a visible edge very close to the frame.  Permit that fitting
                # noise, while rejecting a side pinned to the frame (the
                # characteristic result for an actually clipped page).
                tolerance = 1.0
                frame_coordinates = np.concatenate(
                    (points[:, 0], width - 1 - points[:, 0],
                     points[:, 1], height - 1 - points[:, 1])
                )
                region_x, region_y, region_width, region_height = cv2.boundingRect(region)
                complete = (
                    np.all(frame_coordinates > -tolerance)
                    and not np.any(np.isclose(frame_coordinates, 0, atol=0.05))
                    and region_x > 0
                    and region_y > 0
                    and region_x + region_width < width
                    and region_y + region_height < height
                )
                distance_to_edge = cv2.distanceTransform(
                    (edges == 0).astype(np.uint8), cv2.DIST_L2, 3
                )
                edge_support = []
                for start, end in zip(points, np.roll(points, -1, axis=0)):
                    samples = np.linspace(start, end, 160)
                    sample_x = np.clip(
                        np.rint(samples[:, 0]).astype(int), 0, width - 1
                    )
                    sample_y = np.clip(
                        np.rint(samples[:, 1]).astype(int), 0, height - 1
                    )
                    edge_support.append(
                        float(np.mean(distance_to_edge[sample_y, sample_x] <= 4))
                    )
                supported = (
                    min(edge_support) >= 0.10
                    and float(np.mean(edge_support)) >= 0.35
                    and sum(value >= 0.20 for value in edge_support) >= 3
                )
                if (
                    complete
                    and supported
                    and 0.35 <= area_fraction <= 0.93
                    and rectangular_fill >= 0.70
                    and 1.2 <= aspect <= 2.2
                ):
                    vectors = np.roll(points, -1, axis=0) - points
                    angles = [
                        ((math.degrees(math.atan2(y, x)) + 45) % 90) - 45
                        for x, y in vectors
                    ]
                    candidates.append({
                        "area_fraction": area_fraction,
                        "skew_angle": max(abs(angle) for angle in angles),
                        "edge_angles": angles,
                        "boundary_normalized": (
                            points / np.array([width, height])
                        ).tolist(),
                        "rectangular_fill": rectangular_fill,
                        "edge_support": edge_support,
                        "boundary_source": "foreground_segmentation",
                    })
    if not candidates:
        return None
    candidates.sort(key=lambda candidate: candidate["area_fraction"], reverse=True)
    best = candidates[0]
    if any(candidate["area_fraction"] >= best["area_fraction"] * 0.85
           and abs(candidate["skew_angle"] - best["skew_angle"]) > 4
           for candidate in candidates[1:]):
        return None
    return {**best, "method": "complete_page_boundary", "skew_angle": round(best["skew_angle"], 2)}


class CaptureFlatQualityService(ImageQualityService):
    """Capture-only override; every other quality measurement is unchanged."""

    def _check_skew(self, img_array: np.ndarray) -> QualityCheckResult:
        boundary = page_boundary_skew(img_array)
        if boundary is None:
            return super()._check_skew(img_array)
        angle = boundary["skew_angle"]
        mild = self._threshold("skew", "mild_degrees", self.SKEW_THRESHOLD_MILD)
        moderate = self._threshold("skew", "moderate_degrees", self.SKEW_THRESHOLD_SEVERE)
        severe = self._threshold("skew", "severe_degrees", 10)
        if angle < mild:
            severity, score, message = "none", 100.0, ""
        elif angle < moderate:
            severity = "mild"
            score = 100 - (angle - mild) / (moderate - mild) * 40
            message = f"Image is slightly rotated ({angle:.1f}°). Try to align the comic edges with the camera frame."
        else:
            severity = "severe" if angle > severe else "moderate"
            score = max(0, 60 - (angle - moderate) * 5)
            message = f"Image is significantly rotated ({angle:.1f}°). Please retake with the comic properly aligned."
        return QualityCheckResult(issue=QualityIssue.SKEW, severity=severity,
                                  score=score, message=message, details=boundary)
