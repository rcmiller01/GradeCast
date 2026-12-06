"""
ROI Crop Classifier Refiner — lightweight Stage 2 bouncer.

Replaces the Mask2Former bouncer with an EfficientNet-B3 classifier that
confirms or reclassifies YOLO proposals. Each ROI crop is classified into
one of 16 defect classes with a confidence score.

Implements the same RefinerBackend protocol as mask2former_refiner.py so
the premium pipeline can use it as a drop-in replacement.

Usage:
    from app.services.roi_classifier_refiner import roi_classifier_refiner

    results = roi_classifier_refiner.refine_crop(crop, "spine_stress")
    for r in results:
        print(r.class_name, r.confidence)
"""

import logging
import time
from pathlib import Path
from typing import List, Optional

import numpy as np
import torch
from PIL import Image
from torchvision import transforms

logger = logging.getLogger(__name__)

# ImageNet normalization (must match training)
IMAGENET_MEAN = [0.485, 0.456, 0.406]
IMAGENET_STD = [0.229, 0.224, 0.225]

TARGET_SIZE = 224

# Class names must match training output (16-class taxonomy)
CLASS_NAMES = [
    "spine_stress",       # 0
    "corner_wear",        # 1
    "crease_bend",        # 2
    "tear_chip",          # 3
    "stain",              # 4
    "foxing",             # 5
    "surface_wear",       # 6
    "writing_marking",    # 7
    "tape",               # 8
    "spine_issue",        # 9
    "staple_detached",    # 10
    "detached_cover",     # 11
    "missing_piece",      # 12
    "water_damage",       # 13
    "color_fading",       # 14
    "staple_issue",       # 15
]

_LEGACY_CLASS_ALIASES = {
    "spine_split": "spine_issue",
}


def _canonical_class_name(class_name: str) -> str:
    normalized = str(class_name or "").strip().lower().replace("-", "_").replace(" ", "_")
    return _LEGACY_CLASS_ALIASES.get(normalized, normalized)


def _default_classifier_path() -> Path:
    """Get classifier path from centralized config."""
    try:
        from app.core.config import settings
        return Path(settings.ROI_CLASSIFIER_PATH)
    except Exception:
        return (
            Path(__file__).resolve().parents[3]
            / "models"
            / "roi_classifier"
            / "best_roi_classifier.pt"
        )


# ---------------------------------------------------------------------------
# Import RefinerResult from mask2former_refiner (shared dataclass)
# ---------------------------------------------------------------------------
from app.services.mask2former_refiner import RefinerResult  # noqa: E402


# ---------------------------------------------------------------------------
# Classifier Refiner Backend
# ---------------------------------------------------------------------------

class ClassifierRefinerBackend:
    """ROI crop classifier backend — confirms/reclassifies YOLO proposals.

    Implements the RefinerBackend protocol (mask2former_refiner.py).
    """

    def __init__(self, checkpoint_path: Optional[str] = None):
        self._checkpoint_path = (
            Path(checkpoint_path) if checkpoint_path
            else _default_classifier_path()
        )
        self._model = None
        self._class_names: List[str] = CLASS_NAMES
        self._device = None
        self._transform = None
        self._loaded = False
        self._load_attempted = False

    @property
    def is_available(self) -> bool:
        """Check if the classifier checkpoint exists."""
        if not self._load_attempted:
            self._load_attempted = True
            if self._checkpoint_path.exists():
                try:
                    self._load_model()
                    return True
                except Exception as e:
                    logger.warning(
                        "ROI classifier exists but failed to load: %s", e,
                    )
                    return False
            else:
                logger.info(
                    "ROI classifier not found at %s", self._checkpoint_path,
                )
                return False
        return self._loaded

    def _load_model(self):
        """Load the classifier checkpoint."""
        if self._loaded:
            return

        from app.models.baseline_classifier import load_classifier_checkpoint

        self._device = torch.device(
            "cuda" if torch.cuda.is_available() else "cpu"
        )

        logger.info(
            "Loading ROI classifier from %s on %s",
            self._checkpoint_path, self._device,
        )
        t0 = time.time()

        model, metadata = load_classifier_checkpoint(
            self._checkpoint_path,
            device=self._device,
        )
        self._model = model
        self._class_names = [
            _canonical_class_name(name)
            for name in metadata.get("class_names", CLASS_NAMES)
        ]

        # Build inference transform (must match training normalization)
        self._transform = transforms.Compose([
            transforms.Resize((TARGET_SIZE, TARGET_SIZE)),
            transforms.ToTensor(),
            transforms.Normalize(mean=IMAGENET_MEAN, std=IMAGENET_STD),
        ])

        self._loaded = True
        logger.info(
            "ROI classifier loaded in %.1fs (%s, %d classes)",
            time.time() - t0,
            metadata.get("backbone", "unknown"),
            len(self._class_names),
        )

    def refine_crop(
        self,
        crop: Image.Image,
        expected_class: str,
        confidence_threshold: float = 0.15,
    ) -> List[RefinerResult]:
        """Classify a single ROI crop.

        Args:
            crop: PIL Image of the ROI region (already extracted with context)
            expected_class: The class YOLO predicted (used for agreement check)
            confidence_threshold: Minimum confidence to accept a prediction

        Returns:
            List with 0 or 1 RefinerResult. Empty = bouncer rejects.
        """
        if not self._loaded:
            self._load_model()

        t0 = time.time()
        crop_w, crop_h = crop.size

        # Preprocess
        crop_rgb = crop.convert("RGB")
        tensor = self._transform(crop_rgb).unsqueeze(0).to(self._device)

        # Forward pass
        with torch.no_grad():
            logits = self._model(tensor)
            probs = torch.softmax(logits, dim=1)[0]

        # Get top prediction
        top_conf, top_idx = probs.max(dim=0)
        top_conf = float(top_conf)
        top_idx = int(top_idx)

        inference_ms = (time.time() - t0) * 1000

        # Threshold gate
        if top_conf < confidence_threshold:
            logger.debug(
                "Classifier rejected: top=%s (%.3f) < threshold=%.3f",
                self._class_names[top_idx], top_conf, confidence_threshold,
            )
            return []

        class_name = self._class_names[top_idx]

        # Return result — bbox covers full crop since this is a classifier
        return [RefinerResult(
            bbox_in_crop=[0.0, 0.0, float(crop_w), float(crop_h)],
            class_id=top_idx,
            class_name=class_name,
            confidence=top_conf,
            mask_rle=None,  # Classifier doesn't produce masks
            mask_area_px=0.0,
            inference_ms=inference_ms,
        )]


# ---------------------------------------------------------------------------
# Facade (matches mask2former_refiner.Mask2FormerRefiner interface)
# ---------------------------------------------------------------------------

class ClassifierRefiner:
    """Thin facade around ClassifierRefinerBackend.

    Matches the Mask2FormerRefiner API so the premium pipeline can swap
    backends without code changes.
    """

    def __init__(self, checkpoint_path: Optional[str] = None):
        self._backend = ClassifierRefinerBackend(checkpoint_path)

    @property
    def is_available(self) -> bool:
        return self._backend.is_available

    def refine_crop(
        self,
        crop: Image.Image,
        expected_class: str,
        confidence_threshold: float = 0.15,
    ) -> List[RefinerResult]:
        return self._backend.refine_crop(
            crop, expected_class, confidence_threshold,
        )


# Module-level singleton (lazy-loaded on first access)
roi_classifier_refiner = ClassifierRefiner()
