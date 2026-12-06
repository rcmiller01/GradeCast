"""
Image Quality Service.

Analyzes images for common quality issues that affect grading accuracy:
- Glare/reflections (bright hotspots)
- Skew/rotation (not properly aligned)
- Shadows (uneven lighting)
- Blur/focus issues
- Low resolution

Returns quality scores and warnings to help users capture better images.
"""

import logging
import math
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

try:
    import cv2
    from PIL import Image, ImageOps
except ImportError:
    Image = None
    ImageOps = None
    cv2 = None

logger = logging.getLogger(__name__)


class QualityIssue(str, Enum):
    """Types of quality issues detected."""

    GLARE = "glare"
    SKEW = "skew"
    SHADOW = "shadow"
    BLUR = "blur"
    LOW_RESOLUTION = "low_resolution"
    DARK = "too_dark"
    BRIGHT = "too_bright"


@dataclass
class QualityCheckResult:
    """Result of a quality check."""

    issue: QualityIssue
    severity: str  # "none", "mild", "moderate", "severe"
    score: float  # 0-100, higher is better
    message: str
    details: Dict[str, Any]


@dataclass
class ImageQualityReport:
    """Complete quality report for an image."""

    overall_score: float  # 0-100
    passed: bool  # True if acceptable quality
    issues: List[QualityCheckResult]
    recommendations: List[str]
    metadata: Dict[str, Any]


class ImageQualityService:
    """
    Service for checking image quality before grading.

    Detects common issues that affect grading accuracy.
    """

    # Thresholds for quality checks
    MIN_RESOLUTION = 800  # Minimum dimension in pixels
    IDEAL_RESOLUTION = 2000  # Ideal minimum dimension

    GLARE_THRESHOLD_MILD = 0.02  # % of pixels that are overexposed
    GLARE_THRESHOLD_SEVERE = 0.10

    SKEW_THRESHOLD_MILD = 2.0  # degrees
    SKEW_THRESHOLD_SEVERE = 5.0

    SHADOW_VARIANCE_THRESHOLD = 0.25  # luminance variance threshold

    BLUR_THRESHOLD_MILD = 100  # Laplacian variance
    BLUR_THRESHOLD_SEVERE = 50

    def __init__(self, thresholds: Optional[Dict[str, Any]] = None):
        self.thresholds = thresholds or {}
        if cv2 is None:
            logger.warning("OpenCV not available - some quality checks will be limited")

    def _threshold(self, section: str, key: str, default: float) -> float:
        section_values = self.thresholds.get(section)
        if not isinstance(section_values, dict):
            return default
        try:
            return float(section_values.get(key, default))
        except (TypeError, ValueError):
            return default

    def analyze(self, image_path: str) -> ImageQualityReport:
        """
        Analyze image quality and return a comprehensive report.

        Args:
            image_path: Path to the image file

        Returns:
            ImageQualityReport with scores and recommendations
        """
        issues = []
        recommendations = []
        metadata = {}

        # Load image
        try:
            img = Image.open(image_path)
            # CameraX commonly stores sensor-native pixels plus an EXIF
            # orientation tag. Score the same reading orientation that the
            # premium validator persists and the user saw in the preview.
            img = ImageOps.exif_transpose(img)
            img_array = np.array(img.convert("RGB"))
            width, height = img.size
            metadata["width"] = width
            metadata["height"] = height
            metadata["format"] = img.format
        except Exception as e:
            logger.error(f"Failed to load image: {e}")
            return ImageQualityReport(
                overall_score=0,
                passed=False,
                issues=[],
                recommendations=["Unable to load image. Please try a different file."],
                metadata={"error": str(e)},
            )

        # Run quality checks. A section with "enabled": false (archetype
        # override, wo20260822B) is skipped entirely and cannot contribute
        # a verdict.
        disabled = {
            section
            for section, cfg in self.thresholds.items()
            if isinstance(cfg, dict) and cfg.get("enabled") is False
        }
        if "resolution" not in disabled:
            issues.append(self._check_resolution(width, height))
        if "glare" not in disabled:
            issues.append(self._check_glare(img_array))
        if "brightness" not in disabled:
            issues.append(self._check_brightness(img_array))
        if "shadow" not in disabled:
            issues.append(self._check_shadow(img_array))

        if cv2 is not None:
            if "blur" not in disabled:
                issues.append(self._check_blur(img_array))
            if "skew" not in disabled:
                issues.append(self._check_skew(img_array))

        # Calculate overall score (weighted average)
        weights = {
            QualityIssue.GLARE: 2.0,
            QualityIssue.SKEW: 1.5,
            QualityIssue.SHADOW: 1.5,
            QualityIssue.BLUR: 2.0,
            QualityIssue.LOW_RESOLUTION: 1.0,
            QualityIssue.DARK: 1.5,
            QualityIssue.BRIGHT: 1.5,
        }

        total_weight = 0
        weighted_score = 0
        for issue in issues:
            weight = weights.get(issue.issue, 1.0)
            weighted_score += issue.score * weight
            total_weight += weight

        overall_score = weighted_score / total_weight if total_weight > 0 else 0

        # Generate recommendations based on issues
        for issue in issues:
            if issue.severity in ["moderate", "severe"]:
                recommendations.append(issue.message)

        # Determine if image passes quality check
        severe_issues = [i for i in issues if i.severity == "severe"]
        moderate_issues = [i for i in issues if i.severity == "moderate"]

        passed = len(severe_issues) == 0 and len(moderate_issues) <= 1

        return ImageQualityReport(
            overall_score=round(overall_score, 1),
            passed=passed,
            issues=issues,
            recommendations=recommendations,
            metadata=metadata,
        )

    def _check_resolution(self, width: int, height: int) -> QualityCheckResult:
        """Check if image resolution is sufficient."""
        min_dim = min(width, height)

        ideal_resolution = self._threshold(
            "resolution", "ideal_dimension_px", self.IDEAL_RESOLUTION
        )
        min_resolution = self._threshold(
            "resolution", "minimum_dimension_px", self.MIN_RESOLUTION
        )
        severe_below = self._threshold(
            "resolution", "severe_below_px", min_resolution / 2
        )

        if min_dim >= ideal_resolution:
            return QualityCheckResult(
                issue=QualityIssue.LOW_RESOLUTION,
                severity="none",
                score=100,
                message="",
                details={"min_dimension": min_dim},
            )
        elif min_dim >= min_resolution:
            score = (
                60
                + (min_dim - min_resolution)
                / (ideal_resolution - min_resolution)
                * 40
            )
            return QualityCheckResult(
                issue=QualityIssue.LOW_RESOLUTION,
                severity="mild",
                score=score,
                message=f"Image resolution is acceptable but not ideal ({min_dim}px). Higher resolution may improve grading accuracy.",
                details={"min_dimension": min_dim},
            )
        else:
            score = (min_dim / min_resolution) * 60
            return QualityCheckResult(
                issue=QualityIssue.LOW_RESOLUTION,
                severity="severe" if min_dim < severe_below else "moderate",
                score=max(0, score),
                message=f"Image resolution is too low ({min_dim}px). Please use a higher resolution image (minimum {int(min_resolution)}px recommended).",
                details={"min_dimension": min_dim},
            )

    def _check_glare(self, img_array: np.ndarray) -> QualityCheckResult:
        """
        Detect glare/reflections by finding overexposed pixels.

        Glare appears as bright white spots where detail is lost.
        """
        # Convert to grayscale
        if len(img_array.shape) == 3:
            gray = np.mean(img_array, axis=2)
        else:
            gray = img_array

        # Find overexposed pixels (very bright areas)
        overexposed_threshold = 250
        overexposed = gray > overexposed_threshold
        overexposed_ratio = np.sum(overexposed) / gray.size

        # Also check for concentrated bright spots (not just overall brightness)
        # Use a sliding window to find localized bright areas
        bright_spots = 0
        if overexposed_ratio > 0.001:  # Only check if there are any bright pixels
            # Downsample for speed
            small_gray = gray[::4, ::4]
            window_size = max(10, min(small_gray.shape) // 20)

            for i in range(0, small_gray.shape[0] - window_size, window_size):
                for j in range(0, small_gray.shape[1] - window_size, window_size):
                    window = small_gray[i : i + window_size, j : j + window_size]
                    if np.mean(window) > 245:
                        bright_spots += 1

        details = {
            "overexposed_ratio": round(overexposed_ratio, 4),
            "bright_spots": bright_spots,
        }

        mild_ratio = self._threshold(
            "glare", "mild_overexposed_ratio", self.GLARE_THRESHOLD_MILD
        )
        moderate_ratio = self._threshold(
            "glare", "moderate_overexposed_ratio", self.GLARE_THRESHOLD_SEVERE
        )
        severe_ratio = self._threshold(
            "glare", "severe_overexposed_ratio", 0.15
        )
        none_spots_max = self._threshold("glare", "none_bright_spots_max", 2)
        mild_spots_max = self._threshold("glare", "mild_bright_spots_max", 7)

        if overexposed_ratio < mild_ratio and bright_spots <= none_spots_max:
            return QualityCheckResult(
                issue=QualityIssue.GLARE,
                severity="none",
                score=100,
                message="",
                details=details,
            )
        elif overexposed_ratio < moderate_ratio and bright_spots <= mild_spots_max:
            score = 100 - (overexposed_ratio / moderate_ratio) * 50
            return QualityCheckResult(
                issue=QualityIssue.GLARE,
                severity="mild",
                score=score,
                message="Minor glare detected. Try adjusting lighting or camera angle to reduce reflections.",
                details=details,
            )
        else:
            score = max(0, 50 - (overexposed_ratio - moderate_ratio) * 500)
            return QualityCheckResult(
                issue=QualityIssue.GLARE,
                severity="severe" if overexposed_ratio > severe_ratio else "moderate",
                score=score,
                message="Significant glare/reflection detected. This may affect grading accuracy. Please retake with diffused lighting or at a different angle.",
                details=details,
            )

    def _check_brightness(self, img_array: np.ndarray) -> QualityCheckResult:
        """Check if image is too dark or too bright overall."""
        # Convert to grayscale
        if len(img_array.shape) == 3:
            gray = np.mean(img_array, axis=2)
        else:
            gray = img_array

        mean_brightness = np.mean(gray)

        details = {"mean_brightness": round(mean_brightness, 1)}

        ideal_min = self._threshold("brightness", "ideal_min", 80)
        ideal_max = self._threshold("brightness", "ideal_max", 180)
        dark_mild_min = self._threshold("brightness", "dark_mild_min", 50)
        dark_severe_below = self._threshold(
            "brightness", "dark_severe_below", 30
        )
        bright_mild_max = self._threshold("brightness", "bright_mild_max", 210)
        bright_severe_above = self._threshold(
            "brightness", "bright_severe_above", 230
        )

        if ideal_min <= mean_brightness <= ideal_max:
            return QualityCheckResult(
                issue=(
                    QualityIssue.BRIGHT if mean_brightness > 128 else QualityIssue.DARK
                ),
                severity="none",
                score=100,
                message="",
                details=details,
            )
        elif dark_mild_min <= mean_brightness < ideal_min:
            score = 60 + (mean_brightness - dark_mild_min) / (
                ideal_min - dark_mild_min
            ) * 40
            return QualityCheckResult(
                issue=QualityIssue.DARK,
                severity="mild",
                score=score,
                message="Image is slightly dark. Better lighting may improve grading accuracy.",
                details=details,
            )
        elif mean_brightness < dark_mild_min:
            score = max(0, mean_brightness / dark_mild_min * 60)
            return QualityCheckResult(
                issue=QualityIssue.DARK,
                severity="severe" if mean_brightness < dark_severe_below else "moderate",
                score=score,
                message="Image is too dark. Please retake with better lighting.",
                details=details,
            )
        elif ideal_max < mean_brightness <= bright_mild_max:
            score = 60 + (bright_mild_max - mean_brightness) / (
                bright_mild_max - ideal_max
            ) * 40
            return QualityCheckResult(
                issue=QualityIssue.BRIGHT,
                severity="mild",
                score=score,
                message="Image is slightly overexposed. Reducing light may help.",
                details=details,
            )
        else:
            score = max(
                0,
                (255 - mean_brightness) / (255 - bright_mild_max) * 60,
            )
            return QualityCheckResult(
                issue=QualityIssue.BRIGHT,
                severity="severe" if mean_brightness > bright_severe_above else "moderate",
                score=score,
                message="Image is overexposed. Please retake with less direct lighting.",
                details=details,
            )

    def _check_shadow(self, img_array: np.ndarray) -> QualityCheckResult:
        """
        Detect uneven lighting/shadows.

        Compares brightness in different regions of the image.
        """
        # Convert to grayscale
        if len(img_array.shape) == 3:
            gray = np.mean(img_array, axis=2)
        else:
            gray = img_array

        h, w = gray.shape

        # Divide image into quadrants
        quadrants = [
            gray[: h // 2, : w // 2],  # top-left
            gray[: h // 2, w // 2 :],  # top-right
            gray[h // 2 :, : w // 2],  # bottom-left
            gray[h // 2 :, w // 2 :],  # bottom-right
        ]

        # Also check left vs right and top vs bottom
        left = gray[:, : w // 2]
        right = gray[:, w // 2 :]
        top = gray[: h // 2, :]
        bottom = gray[h // 2 :, :]

        quadrant_means = [np.mean(q) for q in quadrants]
        overall_mean = np.mean(gray)

        # Calculate variance from overall mean
        max_deviation = max(abs(m - overall_mean) for m in quadrant_means)
        relative_deviation = max_deviation / (
            overall_mean + 1
        )  # +1 to avoid division by zero

        # Check for left-right or top-bottom imbalance
        lr_diff = abs(np.mean(left) - np.mean(right)) / (overall_mean + 1)
        tb_diff = abs(np.mean(top) - np.mean(bottom)) / (overall_mean + 1)

        max_imbalance = max(lr_diff, tb_diff, relative_deviation)

        details = {
            "quadrant_means": [round(m, 1) for m in quadrant_means],
            "max_deviation": round(max_deviation, 1),
            "lr_difference": round(lr_diff, 3),
            "tb_difference": round(tb_diff, 3),
        }

        none_max = self._threshold("shadow", "none_max_imbalance", 0.15)
        moderate_threshold = self._threshold(
            "shadow", "moderate_imbalance", self.SHADOW_VARIANCE_THRESHOLD
        )
        severe_threshold = self._threshold("shadow", "severe_imbalance", 0.4)

        if max_imbalance < none_max:
            return QualityCheckResult(
                issue=QualityIssue.SHADOW,
                severity="none",
                score=100,
                message="",
                details=details,
            )
        elif max_imbalance < moderate_threshold:
            score = 100 - (max_imbalance / moderate_threshold) * 40
            return QualityCheckResult(
                issue=QualityIssue.SHADOW,
                severity="mild",
                score=score,
                message="Minor uneven lighting detected. Try using more diffused light.",
                details=details,
            )
        else:
            score = max(0, 60 - (max_imbalance - moderate_threshold) * 200)
            return QualityCheckResult(
                issue=QualityIssue.SHADOW,
                severity="severe" if max_imbalance > severe_threshold else "moderate",
                score=score,
                message="Significant shadows or uneven lighting detected. Please ensure even lighting across the entire comic.",
                details=details,
            )

    def _check_blur(self, img_array: np.ndarray) -> QualityCheckResult:
        """
        Detect blur/focus issues using Laplacian variance.

        Sharp images have high variance in the Laplacian (edges are crisp).
        """
        if cv2 is None:
            return QualityCheckResult(
                issue=QualityIssue.BLUR,
                severity="none",
                score=100,
                message="",
                details={"opencv_available": False},
            )

        # Convert to grayscale if needed
        if len(img_array.shape) == 3:
            gray = cv2.cvtColor(img_array, cv2.COLOR_RGB2GRAY)
        else:
            gray = img_array

        # Calculate Laplacian variance
        laplacian = cv2.Laplacian(gray, cv2.CV_64F)
        variance = laplacian.var()

        details = {"laplacian_variance": round(variance, 2)}

        sharp_threshold = self._threshold(
            "blur", "sharp_laplacian_variance", self.BLUR_THRESHOLD_MILD
        )
        moderate_threshold = self._threshold(
            "blur", "moderate_laplacian_variance", self.BLUR_THRESHOLD_SEVERE
        )
        severe_below = self._threshold(
            "blur", "severe_below_laplacian_variance", 30
        )

        if variance >= sharp_threshold:
            return QualityCheckResult(
                issue=QualityIssue.BLUR,
                severity="none",
                score=100,
                message="",
                details=details,
            )
        elif variance >= moderate_threshold:
            score = (
                60
                + (variance - moderate_threshold)
                / (sharp_threshold - moderate_threshold)
                * 40
            )
            return QualityCheckResult(
                issue=QualityIssue.BLUR,
                severity="mild",
                score=score,
                message="Image appears slightly soft. Ensure camera is steady and in focus.",
                details=details,
            )
        else:
            score = max(0, variance / moderate_threshold * 60)
            return QualityCheckResult(
                issue=QualityIssue.BLUR,
                severity="severe" if variance < severe_below else "moderate",
                score=score,
                message="Image is blurry or out of focus. Please retake with camera held steady and properly focused.",
                details=details,
            )

    def _check_skew(self, img_array: np.ndarray) -> QualityCheckResult:
        """
        Detect image skew/rotation using edge detection.

        Uses Hough line transform to find dominant angles.
        """
        if cv2 is None:
            return QualityCheckResult(
                issue=QualityIssue.SKEW,
                severity="none",
                score=100,
                message="",
                details={"opencv_available": False},
            )
        if not self.thresholds:
            return self._check_skew_legacy(img_array)

        # Convert to grayscale
        if len(img_array.shape) == 3:
            gray = cv2.cvtColor(img_array, cv2.COLOR_RGB2GRAY)
        else:
            gray = img_array

        # Edge detection
        edges = cv2.Canny(gray, 50, 150, apertureSize=3)

        h, w = gray.shape
        min_dimension = max(1, min(h, w))
        minimum_line_fraction = self._threshold(
            "skew", "minimum_line_fraction", 0.20
        )
        lines = cv2.HoughLinesP(
            edges,
            1,
            np.pi / 180,
            threshold=max(50, min_dimension // 8),
            minLineLength=max(40, int(min_dimension * minimum_line_fraction)),
            maxLineGap=max(10, min_dimension // 40),
        )

        if lines is None or len(lines) == 0:
            return QualityCheckResult(
                issue=QualityIssue.SKEW,
                severity="none",
                score=100,
                message="",
                details={"lines_detected": 0, "skew_angle": 0},
            )

        axis_candidate_max = self._threshold(
            "skew", "axis_candidate_max_degrees", 20
        )
        axis_candidates = []
        for line in lines[:200]:
            values = np.asarray(line).reshape(-1)
            if values.size != 4:
                continue
            x1, y1, x2, y2 = values
            dx = float(x2 - x1)
            dy = float(y2 - y1)
            length = math.hypot(dx, dy)
            if length <= 0:
                continue
            orientation = abs(math.degrees(math.atan2(dy, dx))) % 180
            deviation = min(
                abs(orientation),
                abs(orientation - 90),
                abs(orientation - 180),
            )
            if deviation <= axis_candidate_max:
                axis_candidates.append((deviation, length))

        if not axis_candidates:
            return QualityCheckResult(
                issue=QualityIssue.SKEW,
                severity="none",
                score=100,
                message="",
                details={
                    "lines_detected": int(len(lines)),
                    "axis_lines_used": 0,
                    "skew_angle": 0.0,
                },
            )

        axis_candidates.sort(key=lambda item: item[0])
        total_length = sum(length for _, length in axis_candidates)
        cumulative = 0.0
        median_skew = 0.0
        for deviation, length in axis_candidates:
            cumulative += length
            if cumulative >= total_length / 2:
                median_skew = deviation
                break

        details = {
            "lines_detected": int(len(lines)),
            "axis_lines_used": len(axis_candidates),
            "skew_angle": round(float(median_skew), 2),
        }
        mild_threshold = self._threshold(
            "skew", "mild_degrees", self.SKEW_THRESHOLD_MILD
        )
        moderate_threshold = self._threshold(
            "skew", "moderate_degrees", self.SKEW_THRESHOLD_SEVERE
        )
        severe_threshold = self._threshold("skew", "severe_degrees", 10)

        if median_skew < mild_threshold:
            return QualityCheckResult(
                issue=QualityIssue.SKEW,
                severity="none",
                score=100,
                message="",
                details=details,
            )
        if median_skew < moderate_threshold:
            score = (
                100
                - (median_skew - mild_threshold)
                / (moderate_threshold - mild_threshold)
                * 40
            )
            return QualityCheckResult(
                issue=QualityIssue.SKEW,
                severity="mild",
                score=score,
                message=f"Image is slightly rotated ({median_skew:.1f}°). Try to align the comic edges with the camera frame.",
                details=details,
            )
        score = max(0, 60 - (median_skew - moderate_threshold) * 5)
        return QualityCheckResult(
            issue=QualityIssue.SKEW,
            severity="severe" if median_skew > severe_threshold else "moderate",
            score=score,
            message=f"Image is significantly rotated ({median_skew:.1f}°). Please retake with the comic properly aligned.",
            details=details,
        )

    def _check_skew_legacy(self, img_array: np.ndarray) -> QualityCheckResult:
        """Preserve the advisory quick-grade skew behavior outside the gate."""

        if len(img_array.shape) == 3:
            gray = cv2.cvtColor(img_array, cv2.COLOR_RGB2GRAY)
        else:
            gray = img_array
        edges = cv2.Canny(gray, 50, 150, apertureSize=3)
        lines = cv2.HoughLines(edges, 1, np.pi / 180, threshold=100)
        if lines is None or len(lines) == 0:
            return QualityCheckResult(
                issue=QualityIssue.SKEW,
                severity="none",
                score=100,
                message="",
                details={"lines_detected": 0, "skew_angle": 0},
            )
        angles = []
        for line in lines[:50]:
            _, theta = line[0]
            angle_deg = np.degrees(theta)
            angles.append(min(abs(angle_deg % 90), abs(90 - (angle_deg % 90))))
        median_skew = np.median(angles) if angles else 0
        details = {
            "lines_detected": len(lines),
            "skew_angle": round(median_skew, 2),
        }
        if median_skew < self.SKEW_THRESHOLD_MILD:
            return QualityCheckResult(
                issue=QualityIssue.SKEW,
                severity="none",
                score=100,
                message="",
                details=details,
            )
        if median_skew < self.SKEW_THRESHOLD_SEVERE:
            score = (
                100
                - (median_skew - self.SKEW_THRESHOLD_MILD)
                / (self.SKEW_THRESHOLD_SEVERE - self.SKEW_THRESHOLD_MILD)
                * 40
            )
            return QualityCheckResult(
                issue=QualityIssue.SKEW,
                severity="mild",
                score=score,
                message=f"Image is slightly rotated ({median_skew:.1f}°). Try to align the comic edges with the camera frame.",
                details=details,
            )
        score = max(0, 60 - (median_skew - self.SKEW_THRESHOLD_SEVERE) * 5)
        return QualityCheckResult(
            issue=QualityIssue.SKEW,
            severity="severe" if median_skew > 10 else "moderate",
            score=score,
            message=f"Image is significantly rotated ({median_skew:.1f}°). Please retake with the comic properly aligned.",
            details=details,
        )


# Singleton instance
_quality_service = None


def get_image_quality_service() -> ImageQualityService:
    """Get image quality service singleton."""
    global _quality_service
    if _quality_service is None:
        _quality_service = ImageQualityService()
    return _quality_service
