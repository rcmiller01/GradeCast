#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SAHI (Slicing Aided Hyper Inference) Integration for Comic Defect Detection.

This module provides tiled inference capabilities using SAHI to improve
detection of small defects on comic covers. It wraps the YOLO model
with sliding window inference and NMS-based prediction merging.

Phase 1 Implementation:
- SAHI inference wrapper for YOLO models
- Configurable tile sizes and overlap
- Coordinate transformation from tiles to full image
- NMS for merging overlapping predictions

Usage:
    from app.services.sahi_inference import SAHIDetector

    detector = SAHIDetector(model_path="path/to/model.pt")
    results = detector.predict("path/to/comic_cover.jpg")
"""

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import numpy as np

logger = logging.getLogger(__name__)

# =============================================================================
# Dependency Checks (Issue #2 fix)
# =============================================================================

_SAHI_AVAILABLE = False
_ULTRALYTICS_AVAILABLE = False
_DEPENDENCY_ERROR = None

try:
    import sahi

    _SAHI_AVAILABLE = True
except ImportError:
    _DEPENDENCY_ERROR = "sahi"

try:
    from ultralytics import YOLO

    _ULTRALYTICS_AVAILABLE = True
except ImportError:
    if _DEPENDENCY_ERROR is None:
        _DEPENDENCY_ERROR = "ultralytics"


def verify_dependencies():
    """Verify required dependencies are installed."""
    if not _SAHI_AVAILABLE:
        raise ImportError(
            "sahi package not found. Install with: "
            "poetry run pip install -r requirements-training.txt"
        )
    if not _ULTRALYTICS_AVAILABLE:
        raise ImportError(
            "ultralytics package not found. Install with: "
            "poetry run pip install -r requirements-training.txt"
        )


def is_sahi_available() -> bool:
    """Check if SAHI dependencies are available."""
    return _SAHI_AVAILABLE and _ULTRALYTICS_AVAILABLE


@dataclass
class DetectionResult:
    """Single detection result from SAHI inference."""

    bbox: List[float]  # [x1, y1, x2, y2] in original image coordinates
    confidence: float
    class_id: int
    class_name: str

    # Additional metadata
    source_slice: Optional[Tuple[int, int, int, int]] = (
        None  # Slice coordinates if from tile
    )
    is_from_full_image: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary representation."""
        return {
            "bbox": self.bbox,
            "confidence": self.confidence,
            "class_id": self.class_id,
            "class_name": self.class_name,
            "source_slice": self.source_slice,
            "is_from_full_image": self.is_from_full_image,
        }

    @property
    def area(self) -> float:
        """Calculate bounding box area."""
        x1, y1, x2, y2 = self.bbox
        return (x2 - x1) * (y2 - y1)

    @property
    def center(self) -> Tuple[float, float]:
        """Calculate bounding box center."""
        x1, y1, x2, y2 = self.bbox
        return ((x1 + x2) / 2, (y1 + y2) / 2)


@dataclass
class SAHIConfig:
    """Configuration for SAHI tiled inference."""

    # Slice/tile settings
    slice_height: int = 512
    slice_width: int = 512
    overlap_height_ratio: float = 0.2
    overlap_width_ratio: float = 0.2

    # Model settings
    confidence_threshold: float = 0.25
    iou_threshold: float = 0.5  # For NMS merging

    # Inference modes
    perform_standard_pred: bool = True  # Also run inference on full image

    # Post-processing
    postprocess_type: str = "NMS"  # NMS, NMM (Non-Maximum Merging), or GREEDYNMM
    postprocess_match_metric: str = "IOU"  # IOU or IOS (Intersection Over Smaller)
    postprocess_match_threshold: float = 0.5

    # Size filtering for small objects
    min_area_ratio: float = 0.0  # Minimum detection area as ratio of image

    # Advanced options
    auto_slice_resolution: bool = False  # Auto-calculate slice size based on image
    verbose: int = 1  # 0=silent, 1=progress, 2=debug

    # Error handling (Issue #8 fix)
    fallback_on_error: bool = True  # Fall back to standard inference if SAHI fails

    # Memory management (Issue #3 fix)
    clear_gpu_cache: bool = True  # Clear CUDA cache after batch processing


@dataclass
class SAHIPredictionResult:
    """Complete prediction result from SAHI inference."""

    image_path: str
    image_width: int
    image_height: int
    detections: List[DetectionResult] = field(default_factory=list)

    # Inference metadata
    num_slices: int = 0
    inference_time_ms: float = 0.0
    model_name: str = ""
    sahi_config: Optional[SAHIConfig] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary representation."""
        return {
            "image_path": self.image_path,
            "image_width": self.image_width,
            "image_height": self.image_height,
            "detections": [d.to_dict() for d in self.detections],
            "num_slices": self.num_slices,
            "inference_time_ms": self.inference_time_ms,
            "model_name": self.model_name,
        }

    @property
    def num_detections(self) -> int:
        return len(self.detections)

    def filter_by_confidence(self, min_confidence: float) -> "SAHIPredictionResult":
        """Return new result with filtered detections."""
        filtered = [d for d in self.detections if d.confidence >= min_confidence]
        return SAHIPredictionResult(
            image_path=self.image_path,
            image_width=self.image_width,
            image_height=self.image_height,
            detections=filtered,
            num_slices=self.num_slices,
            inference_time_ms=self.inference_time_ms,
            model_name=self.model_name,
            sahi_config=self.sahi_config,
        )

    def filter_by_class(self, class_names: List[str]) -> "SAHIPredictionResult":
        """Return new result filtered to specific classes."""
        filtered = [d for d in self.detections if d.class_name in class_names]
        return SAHIPredictionResult(
            image_path=self.image_path,
            image_width=self.image_width,
            image_height=self.image_height,
            detections=filtered,
            num_slices=self.num_slices,
            inference_time_ms=self.inference_time_ms,
            model_name=self.model_name,
            sahi_config=self.sahi_config,
        )

    def get_small_object_detections(
        self, max_area_ratio: float = 0.01
    ) -> List[DetectionResult]:
        """Get detections for small objects (area < max_area_ratio of image)."""
        image_area = self.image_width * self.image_height
        threshold_area = image_area * max_area_ratio
        return [d for d in self.detections if d.area < threshold_area]


class SAHIDetector:
    """
    SAHI-based defect detector for comic covers.

    Wraps a YOLO model with sliding window inference to improve
    detection of small defects.
    """

    def __init__(
        self,
        model_path: Union[str, Path],
        config: Optional[SAHIConfig] = None,
        device: str = "auto",
        class_names: Optional[List[str]] = None,
    ):
        """
        Initialize SAHI detector.

        Args:
            model_path: Path to YOLO model weights (.pt file)
            config: SAHI configuration (uses defaults if None)
            device: Device to run inference on ("auto", "cuda", "cpu")
            class_names: Optional list of class names (loaded from model if None)
        """
        self.model_path = Path(model_path)
        self.config = config or SAHIConfig()
        self.device = device
        self._class_names = class_names

        # Lazy-loaded components
        self._model = None
        self._detection_model = None

        logger.info(f"SAHIDetector initialized with model: {self.model_path}")
        logger.info(
            f"Config: slice={self.config.slice_width}x{self.config.slice_height}, "
            f"overlap={self.config.overlap_width_ratio:.1%}"
        )

    @property
    def model(self):
        """Lazy-load YOLO model."""
        if self._model is None:
            self._load_model()
        return self._model

    @property
    def detection_model(self):
        """Lazy-load SAHI detection model wrapper."""
        if self._detection_model is None:
            self._load_sahi_model()
        return self._detection_model

    @property
    def class_names(self) -> List[str]:
        """Get class names from model."""
        if self._class_names is None:
            model = self.model
            if hasattr(model, "names"):
                self._class_names = list(model.names.values())
            else:
                self._class_names = []
        return self._class_names

    def _load_model(self):
        """Load the YOLO model."""
        verify_dependencies()

        if not self.model_path.exists():
            raise FileNotFoundError(f"Model not found: {self.model_path}")

        from ultralytics import YOLO

        self._model = YOLO(str(self.model_path))
        logger.info(f"Loaded YOLO model: {self.model_path.name}")

    def _load_sahi_model(self):
        """Load SAHI detection model wrapper."""
        verify_dependencies()

        from sahi import AutoDetectionModel

        # Ensure base model is loaded
        _ = self.model

        # Create SAHI detection model
        self._detection_model = AutoDetectionModel.from_pretrained(
            model_type="yolov8",
            model_path=str(self.model_path),
            confidence_threshold=self.config.confidence_threshold,
            device=self.device if self.device != "auto" else None,
        )

        logger.info("SAHI detection model initialized")

    def predict(
        self,
        image: Union[str, Path, np.ndarray],
        config_override: Optional[SAHIConfig] = None,
    ) -> SAHIPredictionResult:
        """
        Run SAHI tiled inference on an image.

        Args:
            image: Image path or numpy array (BGR or RGB)
            config_override: Optional config override for this prediction

        Returns:
            SAHIPredictionResult with all detections
        """
        import time

        import cv2
        from sahi.predict import get_sliced_prediction

        config = config_override or self.config

        # Fallback support (Issue #8 fix)
        if config.fallback_on_error:
            try:
                return self._predict_sahi(image, config)
            except Exception as e:
                logger.warning(
                    f"SAHI inference failed: {e}. Falling back to standard inference."
                )
                return self.predict_standard(image)
        else:
            return self._predict_sahi(image, config)

    def _predict_sahi(
        self, image: Union[str, Path, np.ndarray], config: SAHIConfig
    ) -> SAHIPredictionResult:
        """Internal SAHI prediction implementation."""
        import time

        import cv2
        from sahi.predict import get_sliced_prediction

        start_time = time.time()

        # Load image if path provided
        if isinstance(image, (str, Path)):
            image_path = str(image)
            img = cv2.imread(image_path)
            if img is None:
                raise ValueError(f"Failed to load image: {image_path}")
        else:
            image_path = "in_memory"
            img = image

        img_height, img_width = img.shape[:2]

        # Run SAHI sliced prediction
        result = get_sliced_prediction(
            image=image_path if image_path != "in_memory" else img,
            detection_model=self.detection_model,
            slice_height=config.slice_height,
            slice_width=config.slice_width,
            overlap_height_ratio=config.overlap_height_ratio,
            overlap_width_ratio=config.overlap_width_ratio,
            perform_standard_pred=config.perform_standard_pred,
            postprocess_type=config.postprocess_type,
            postprocess_match_metric=config.postprocess_match_metric,
            postprocess_match_threshold=config.postprocess_match_threshold,
            verbose=config.verbose,
        )

        # Convert SAHI results to our format
        detections = []
        for obj in result.object_prediction_list:
            bbox = obj.bbox.to_xyxy()  # [x1, y1, x2, y2]

            detection = DetectionResult(
                bbox=bbox,
                confidence=obj.score.value,
                class_id=obj.category.id,
                class_name=obj.category.name,
                is_from_full_image=False,  # SAHI handles merging
            )

            # Filter by area if configured
            if config.min_area_ratio > 0:
                area_ratio = detection.area / (img_width * img_height)
                if area_ratio < config.min_area_ratio:
                    continue

            detections.append(detection)

        inference_time = (time.time() - start_time) * 1000  # ms

        # SAHI's PredictionResult doesn't expose slice count, so compute it
        # from image dimensions and slice config (same formula SAHI uses).
        import math

        n_cols = max(1, math.ceil(
            (img_width - config.slice_width * config.overlap_width_ratio)
            / (config.slice_width * (1 - config.overlap_width_ratio))
        ))
        n_rows = max(1, math.ceil(
            (img_height - config.slice_height * config.overlap_height_ratio)
            / (config.slice_height * (1 - config.overlap_height_ratio))
        ))
        computed_num_slices = n_cols * n_rows

        return SAHIPredictionResult(
            image_path=image_path,
            image_width=img_width,
            image_height=img_height,
            detections=detections,
            num_slices=computed_num_slices,
            inference_time_ms=inference_time,
            model_name=self.model_path.name,
            sahi_config=config,
        )

    def predict_batch(
        self,
        images: List[Union[str, Path]],
        config_override: Optional[SAHIConfig] = None,
        show_progress: bool = True,
    ) -> List[SAHIPredictionResult]:
        """
        Run SAHI inference on multiple images.

        Args:
            images: List of image paths
            config_override: Optional config override
            show_progress: Show progress bar

        Returns:
            List of SAHIPredictionResult for each image
        """
        results = []
        config = config_override or self.config

        if show_progress:
            try:
                from tqdm import tqdm

                images = tqdm(images, desc="SAHI Inference")
            except ImportError:
                pass

        for image in images:
            try:
                result = self.predict(image, config_override)
                results.append(result)
            except Exception as e:
                logger.error(f"Error processing {image}: {e}")
                continue

        # Memory management (Issue #3 fix)
        if config.clear_gpu_cache:
            try:
                import torch

                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                    logger.debug("Cleared CUDA cache after batch processing")
            except ImportError:
                pass

        return results

    def predict_standard(
        self,
        image: Union[str, Path, np.ndarray],
        conf_threshold: Optional[float] = None,
    ) -> SAHIPredictionResult:
        """
        Run standard (non-tiled) YOLO inference for comparison.

        Args:
            image: Image path or numpy array
            conf_threshold: Confidence threshold (uses config default if None)

        Returns:
            SAHIPredictionResult from standard inference
        """
        import time

        import cv2

        start_time = time.time()
        conf = conf_threshold or self.config.confidence_threshold

        # Load image if path provided
        if isinstance(image, (str, Path)):
            image_path = str(image)
            img = cv2.imread(image_path)
            if img is None:
                raise ValueError(f"Failed to load image: {image_path}")
        else:
            image_path = "in_memory"
            img = image

        img_height, img_width = img.shape[:2]

        # Run standard YOLO inference
        results = self.model(img, conf=conf, verbose=False)

        # Convert results
        detections = []
        for result in results:
            if result.boxes is None:
                continue

            for box in result.boxes:
                x1, y1, x2, y2 = box.xyxy[0].tolist()
                conf_score = float(box.conf[0])
                class_id = int(box.cls[0])

                detection = DetectionResult(
                    bbox=[x1, y1, x2, y2],
                    confidence=conf_score,
                    class_id=class_id,
                    class_name=(
                        self.class_names[class_id]
                        if class_id < len(self.class_names)
                        else f"class_{class_id}"
                    ),
                    is_from_full_image=True,
                )
                detections.append(detection)

        inference_time = (time.time() - start_time) * 1000

        return SAHIPredictionResult(
            image_path=image_path,
            image_width=img_width,
            image_height=img_height,
            detections=detections,
            num_slices=1,
            inference_time_ms=inference_time,
            model_name=self.model_path.name,
            sahi_config=None,
        )

    def compare_predictions(
        self, image: Union[str, Path], config_override: Optional[SAHIConfig] = None
    ) -> Dict[str, Any]:
        """
        Compare SAHI vs standard inference on the same image.

        Args:
            image: Image path
            config_override: Optional SAHI config override

        Returns:
            Dictionary with comparison metrics
        """
        # Run both inference methods
        sahi_result = self.predict(image, config_override)
        standard_result = self.predict_standard(image)

        # Calculate comparison metrics
        sahi_count = sahi_result.num_detections
        standard_count = standard_result.num_detections

        # Count small object detections
        sahi_small = len(sahi_result.get_small_object_detections())
        standard_small = len(standard_result.get_small_object_detections())

        return {
            "image_path": str(image),
            "sahi": {
                "detections": sahi_count,
                "small_object_detections": sahi_small,
                "inference_time_ms": sahi_result.inference_time_ms,
                "num_slices": sahi_result.num_slices,
            },
            "standard": {
                "detections": standard_count,
                "small_object_detections": standard_small,
                "inference_time_ms": standard_result.inference_time_ms,
            },
            "comparison": {
                "detection_difference": sahi_count - standard_count,
                "small_object_difference": sahi_small - standard_small,
                "time_overhead_ms": sahi_result.inference_time_ms
                - standard_result.inference_time_ms,
                "time_multiplier": (
                    sahi_result.inference_time_ms / standard_result.inference_time_ms
                    if standard_result.inference_time_ms > 0
                    else 1.0
                ),
            },
        }


def create_sahi_detector(
    model_path: Union[str, Path],
    slice_size: int = 512,
    overlap_ratio: float = 0.2,
    confidence: float = 0.25,
    device: str = "auto",
) -> SAHIDetector:
    """
    Factory function to create a SAHIDetector with common settings.

    Args:
        model_path: Path to YOLO model
        slice_size: Size of tiles (width and height)
        overlap_ratio: Overlap between tiles (0-1)
        confidence: Confidence threshold
        device: Inference device

    Returns:
        Configured SAHIDetector instance
    """
    config = SAHIConfig(
        slice_width=slice_size,
        slice_height=slice_size,
        overlap_width_ratio=overlap_ratio,
        overlap_height_ratio=overlap_ratio,
        confidence_threshold=confidence,
    )

    return SAHIDetector(model_path=model_path, config=config, device=device)


# Convenience configurations for different use cases
SAHI_CONFIG_HIGH_ACCURACY = SAHIConfig(
    slice_width=384,
    slice_height=384,
    overlap_width_ratio=0.3,
    overlap_height_ratio=0.3,
    confidence_threshold=0.15,
    perform_standard_pred=True,
    postprocess_type="NMS",
    postprocess_match_threshold=0.4,
)

SAHI_CONFIG_BALANCED = SAHIConfig(
    slice_width=512,
    slice_height=512,
    overlap_width_ratio=0.2,
    overlap_height_ratio=0.2,
    confidence_threshold=0.25,
    perform_standard_pred=True,
    postprocess_type="NMS",
    postprocess_match_threshold=0.5,
)

SAHI_CONFIG_FAST = SAHIConfig(
    slice_width=640,
    slice_height=640,
    overlap_width_ratio=0.15,
    overlap_height_ratio=0.15,
    confidence_threshold=0.3,
    perform_standard_pred=False,
    postprocess_type="NMS",
    postprocess_match_threshold=0.5,
)
