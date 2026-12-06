"""
Mask2Former inference service for Stage 2 of the premium grading pipeline.

Loads a fine-tuned Mask2Former (Swin-Small backbone) for instance segmentation
and returns refined detections with bounding boxes, class predictions,
confidence scores, and instance masks encoded as COCO RLE.

This replaces the original MMDetection Cascade Mask R-CNN plan since
MMDetection is abandoned and incompatible with RTX 5070 Ti (Blackwell sm_120).
"""

import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import torch
from PIL import Image

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

def _default_model_dir() -> Path:
    """Get M2F model dir from centralized config."""
    try:
        from app.core.config import settings
        return Path(settings.M2F_MODEL_DIR)
    except Exception:
        # Fallback if config not importable (e.g., standalone script)
        return Path(__file__).resolve().parents[3] / "models" / "mask2former_comic" / "best"

DEFAULT_MODEL_DIR = _default_model_dir()

# Default 16-class taxonomy (used when class_mapping.json is absent).
# The trained Run 2 model (eos=0.02, cw=6.0) outputs all 16 classes.
_DEFAULT_CLASS_NAMES = [
    "spine_stress", "corner_wear", "crease_bend", "tear_chip",
    "stain", "foxing", "surface_wear", "writing_marking",
    "tape", "spine_issue", "staple_detached", "detached_cover",
    "missing_piece", "water_damage", "color_fading", "staple_issue",
]

_LEGACY_CLASS_ALIASES = {
    "spine_split": "spine_issue",
}


def _canonical_class_name(class_name: str) -> str:
    normalized = str(class_name or "").strip().lower().replace("-", "_").replace(" ", "_")
    return _LEGACY_CLASS_ALIASES.get(normalized, normalized)

# Backward compat: modules that do `from mask2former_inference import CLASS_NAMES`
CLASS_NAMES = _DEFAULT_CLASS_NAMES

# Default thresholds
DEFAULT_CONFIDENCE_THRESHOLD = 0.3
DEFAULT_MASK_THRESHOLD = 0.5  # Binary mask threshold


# ---------------------------------------------------------------------------
# COCO RLE encoding
# ---------------------------------------------------------------------------

def mask_to_coco_rle(binary_mask: np.ndarray) -> Dict[str, Any]:
    """Encode a binary mask as COCO uncompressed RLE.

    Args:
        binary_mask: (H, W) uint8 array, 1=foreground, 0=background

    Returns:
        COCO-format RLE dict: {"size": [H, W], "counts": [int, ...]}
    """
    h, w = binary_mask.shape
    flat = binary_mask.flatten(order="F")  # Column-major for COCO
    diff = np.diff(flat, prepend=0, append=0)
    starts = np.where(diff != 0)[0]
    # Include boundaries to capture all runs (bg, fg, bg, fg, ...)
    starts_with_bounds = np.concatenate([[0], starts, [len(flat)]])
    counts = np.diff(starts_with_bounds).tolist()
    return {"size": [h, w], "counts": counts}


def rle_to_string(rle: Dict[str, Any]) -> str:
    """Convert RLE dict to a compact string representation."""
    return json.dumps(rle)


# ---------------------------------------------------------------------------
# Mask2Former Inference Service
# ---------------------------------------------------------------------------

class Mask2FormerInferenceService:
    """Lazy-loaded Mask2Former for premium pipeline Stage 2.

    Usage:
        service = Mask2FormerInferenceService()
        detections = service.predict("path/to/image.jpg")
        # Returns: [{"bbox": [x,y,w,h], "class_id": 0, "class_name": "...",
        #            "confidence": 0.85, "mask_rle": "..."}, ...]
    """

    def __init__(
        self,
        model_dir: Optional[str] = None,
        device: Optional[str] = None,
        confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
        mask_threshold: float = DEFAULT_MASK_THRESHOLD,
    ):
        self.model_dir = Path(model_dir) if model_dir else DEFAULT_MODEL_DIR
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.confidence_threshold = confidence_threshold
        self.mask_threshold = mask_threshold

        # Lazy-loaded
        self._model = None
        self._processor = None
        self._class_names: list[str] | None = None
        self._loaded = False

    @property
    def is_available(self) -> bool:
        """Check if the model files exist."""
        return (self.model_dir / "model.safetensors").exists() or \
               (self.model_dir / "pytorch_model.bin").exists()

    @property
    def class_names(self) -> List[str]:
        """Class names in training order. Triggers model load if needed."""
        if self._class_names is None:
            self._load_model()
        return self._class_names

    def _load_model(self):
        """Load model and processor on first use."""
        if self._loaded:
            return

        from transformers import (
            AutoImageProcessor,
            Mask2FormerForUniversalSegmentation,
        )

        if not self.is_available:
            raise FileNotFoundError(
                f"Mask2Former model not found at {self.model_dir}. "
                f"Run training first: python scripts/train_mask2former.py"
            )

        logger.info("Loading Mask2Former from %s on %s", self.model_dir, self.device)
        t0 = time.time()

        self._processor = AutoImageProcessor.from_pretrained(str(self.model_dir))
        self._model = Mask2FormerForUniversalSegmentation.from_pretrained(
            str(self.model_dir)
        ).to(self.device).eval()

        # Load class mapping from model directory (written by train_m2f_crops.py)
        mapping_path = self.model_dir / "class_mapping.json"
        if mapping_path.exists():
            with open(mapping_path) as f:
                mapping = json.load(f)
            id2label = mapping.get("id2label", {})
            n = len(id2label)
            self._class_names = [_canonical_class_name(id2label[str(i)]) for i in range(n)]
            logger.info(
                "Loaded %d class names from %s", n, mapping_path,
            )
        else:
            self._class_names = list(_DEFAULT_CLASS_NAMES)
            logger.warning(
                "No class_mapping.json found at %s; using default %d classes",
                self.model_dir, len(self._class_names),
            )

        self._loaded = True
        logger.info(
            "Mask2Former loaded in %.1fs (%s params, %d classes)",
            time.time() - t0,
            f"{sum(p.numel() for p in self._model.parameters()):,}",
            len(self._class_names),
        )

    def predict(
        self,
        image_path: str,
        confidence_threshold: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """Run instance segmentation on an image.

        Args:
            image_path: Path to the image file
            confidence_threshold: Override default threshold

        Returns:
            List of detection dicts compatible with build_defect_evidence():
                bbox: [x, y, w, h] COCO absolute
                class_id: int (0-indexed)
                class_name: str
                confidence: float
                mask_rle: str (JSON-encoded COCO RLE)
        """
        self._load_model()
        threshold = confidence_threshold or self.confidence_threshold

        t0 = time.time()

        # Load and preprocess image
        image = Image.open(image_path).convert("RGB")
        orig_w, orig_h = image.size

        inputs = self._processor(images=image, return_tensors="pt")
        inputs = {k: v.to(self.device) for k, v in inputs.items()}

        # Forward pass
        with torch.no_grad():
            outputs = self._model(**inputs)

        # Post-process: get instance segmentation results
        results = self._processor.post_process_instance_segmentation(
            outputs,
            target_sizes=[(orig_h, orig_w)],
            threshold=threshold,
        )[0]  # Single image

        detections = []
        segments = results["segments_info"]
        masks = results.get("segmentation")  # (H, W) tensor with instance IDs

        for seg_info in segments:
            label_id = seg_info["label_id"]
            score = seg_info["score"]

            if label_id >= len(self._class_names):
                continue  # Skip unknown classes
            if score < threshold:
                continue

            # Extract binary mask for this instance
            instance_id = seg_info["id"]
            if masks is not None:
                binary_mask = (masks == instance_id).cpu().numpy().astype(np.uint8)
            else:
                binary_mask = None

            # Compute bounding box from mask
            if binary_mask is not None and binary_mask.sum() > 0:
                ys, xs = np.where(binary_mask)
                x_min, x_max = xs.min(), xs.max()
                y_min, y_max = ys.min(), ys.max()
                bbox = [
                    float(x_min),
                    float(y_min),
                    float(x_max - x_min),
                    float(y_max - y_min),
                ]
                # Encode mask as RLE
                rle = mask_to_coco_rle(binary_mask)
                mask_rle_str = rle_to_string(rle)
            else:
                # Fallback: no mask available
                bbox = [0.0, 0.0, float(orig_w), float(orig_h)]
                mask_rle_str = None

            detections.append({
                "bbox": bbox,
                "class_id": int(label_id),
                "class_name": self._class_names[label_id],
                "confidence": float(score),
                "mask_rle": mask_rle_str,
                "source": "mask2former",
            })

        elapsed_ms = (time.time() - t0) * 1000
        logger.info(
            "Mask2Former: %d detections in %.0fms (threshold=%.2f) for %s",
            len(detections), elapsed_ms, threshold, Path(image_path).name,
        )

        return detections

    def predict_from_pil(
        self,
        image: Image.Image,
        confidence_threshold: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """Run instance segmentation on a PIL Image (avoids re-loading from disk).

        Same return format as predict().
        """
        self._load_model()
        threshold = confidence_threshold or self.confidence_threshold

        t0 = time.time()
        orig_w, orig_h = image.size

        inputs = self._processor(images=image, return_tensors="pt")
        inputs = {k: v.to(self.device) for k, v in inputs.items()}

        with torch.no_grad():
            outputs = self._model(**inputs)

        results = self._processor.post_process_instance_segmentation(
            outputs,
            target_sizes=[(orig_h, orig_w)],
            threshold=threshold,
        )[0]

        detections = []
        segments = results["segments_info"]
        masks = results.get("segmentation")

        for seg_info in segments:
            label_id = seg_info["label_id"]
            score = seg_info["score"]

            if label_id >= len(self._class_names) or score < threshold:
                continue

            instance_id = seg_info["id"]
            if masks is not None:
                binary_mask = (masks == instance_id).cpu().numpy().astype(np.uint8)
            else:
                binary_mask = None

            if binary_mask is not None and binary_mask.sum() > 0:
                ys, xs = np.where(binary_mask)
                x_min, x_max = xs.min(), xs.max()
                y_min, y_max = ys.min(), ys.max()
                bbox = [
                    float(x_min), float(y_min),
                    float(x_max - x_min), float(y_max - y_min),
                ]
                rle = mask_to_coco_rle(binary_mask)
                mask_rle_str = rle_to_string(rle)
            else:
                bbox = [0.0, 0.0, float(orig_w), float(orig_h)]
                mask_rle_str = None

            detections.append({
                "bbox": bbox,
                "class_id": int(label_id),
                "class_name": self._class_names[label_id],
                "confidence": float(score),
                "mask_rle": mask_rle_str,
                "source": "mask2former",
            })

        elapsed_ms = (time.time() - t0) * 1000
        logger.debug(
            "Mask2Former: %d detections in %.0fms",
            len(detections), elapsed_ms,
        )

        return detections


# ---------------------------------------------------------------------------
# Stage 2 fusion: merge YOLO proposals with Mask2Former detections
# ---------------------------------------------------------------------------

def fuse_stage1_stage2(
    yolo_detections: List[Dict[str, Any]],
    m2f_detections: List[Dict[str, Any]],
    iou_threshold: float = 0.3,
) -> List[Dict[str, Any]]:
    """Merge Stage 1 (YOLO) and Stage 2 (Mask2Former) detections.

    Strategy:
    1. Match M2F detections to YOLO proposals by IoU
    2. Matched: use M2F bbox, class, confidence, mask (better quality)
    3. Unmatched YOLO proposals (M2F missed): keep YOLO detection
    4. Unmatched M2F detections (YOLO missed): add as new detections

    This gives us the union of both detectors with M2F-quality where available.
    """
    if not m2f_detections:
        return yolo_detections
    if not yolo_detections:
        return m2f_detections

    matched_yolo = set()
    matched_m2f = set()
    fused = []

    # Match by IoU
    for i, m2f in enumerate(m2f_detections):
        best_iou = 0
        best_j = -1
        for j, yolo in enumerate(yolo_detections):
            if j in matched_yolo:
                continue
            iou_val = _compute_iou(m2f["bbox"], yolo["bbox"])
            if iou_val > best_iou:
                best_iou = iou_val
                best_j = j

        if best_iou >= iou_threshold and best_j >= 0:
            # Matched: prefer M2F detection (better bbox + mask)
            merged = dict(m2f)
            # Boost confidence if both agree on class
            yolo_det = yolo_detections[best_j]
            if yolo_det.get("class_name") == m2f.get("class_name"):
                merged["confidence"] = min(1.0, m2f["confidence"] * 1.1)
            merged["yolo_confidence"] = yolo_det.get("confidence", 0)
            merged["match_iou"] = round(best_iou, 3)
            fused.append(merged)
            matched_yolo.add(best_j)
            matched_m2f.add(i)
        else:
            # M2F-only detection (YOLO missed it)
            m2f_copy = dict(m2f)
            m2f_copy["yolo_confidence"] = 0.0
            fused.append(m2f_copy)
            matched_m2f.add(i)

    # Add unmatched YOLO detections (M2F missed them)
    for j, yolo in enumerate(yolo_detections):
        if j not in matched_yolo:
            yolo_copy = dict(yolo)
            yolo_copy["source"] = yolo_copy.get("source", "yolo")
            fused.append(yolo_copy)

    return fused


def _compute_iou(box1: List[float], box2: List[float]) -> float:
    """Compute IoU between two [x, y, w, h] COCO-format bboxes."""
    x1, y1, w1, h1 = box1
    x2, y2, w2, h2 = box2

    xa = max(x1, x2)
    ya = max(y1, y2)
    xb = min(x1 + w1, x2 + w2)
    yb = min(y1 + h1, y2 + h2)

    inter = max(0, xb - xa) * max(0, yb - ya)
    union = w1 * h1 + w2 * h2 - inter
    return inter / max(union, 1e-6)
