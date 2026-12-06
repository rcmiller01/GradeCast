"""
Mask2Former ROI Refiner — bouncer layer for premium pipeline.

Runs Mask2Former on individual ROI crops extracted from YOLO proposals.
Produces refined detections with instance masks for quality scoring.

Two backends:
  - TorchRefinerBackend: Uses real Mask2FormerInferenceService
  - MockRefinerBackend: Returns synthetic results for testing

Protocol-based design allows swapping backends without changing callers.

Usage:
    from app.services.mask2former_refiner import mask2former_refiner

    results = mask2former_refiner.refine_crop(crop, "spine_stress")
    for r in results:
        print(r.class_name, r.confidence, r.mask_rle)
"""

import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable

from PIL import Image

logger = logging.getLogger(__name__)

# Class names must match data.yaml / YOLO_CLASS_NAMES (16-class taxonomy)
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


# ---------------------------------------------------------------------------
# Result dataclass
# ---------------------------------------------------------------------------

@dataclass
class RefinerResult:
    """Result from running M2F refinement on a single ROI crop."""
    bbox_in_crop: List[float]     # [x, y, w, h] relative to crop
    class_id: int
    class_name: str
    confidence: float
    mask_rle: Optional[str] = None
    mask_area_px: float = 0.0
    inference_ms: float = 0.0


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------

@runtime_checkable
class RefinerBackend(Protocol):
    """Protocol for M2F refiner backends."""

    @property
    def is_available(self) -> bool: ...

    def refine_crop(
        self,
        crop: Image.Image,
        expected_class: str,
        confidence_threshold: float = 0.15,
    ) -> List[RefinerResult]: ...


# ---------------------------------------------------------------------------
# Torch backend (real model)
# ---------------------------------------------------------------------------

class TorchRefinerBackend:
    """Real backend using Mask2FormerInferenceService."""

    def __init__(self):
        self._service = None
        self._load_attempted = False

    @property
    def is_available(self) -> bool:
        if not self._load_attempted:
            self._load()
        return self._service is not None and self._service.is_available

    def _load(self):
        self._load_attempted = True
        try:
            from app.services.mask2former_inference import (
                Mask2FormerInferenceService,
            )
            svc = Mask2FormerInferenceService()
            if svc.is_available:
                self._service = svc
                logger.info("TorchRefinerBackend: M2F model loaded")
            else:
                logger.info("TorchRefinerBackend: M2F model not available")
        except Exception as e:
            logger.warning("TorchRefinerBackend: could not load M2F: %s", e)

    def refine_crop(
        self,
        crop: Image.Image,
        expected_class: str,
        confidence_threshold: float = 0.15,
    ) -> List[RefinerResult]:
        if not self.is_available:
            return []

        t0 = time.time()
        raw = self._service.predict_from_pil(crop, confidence_threshold)
        elapsed_ms = (time.time() - t0) * 1000

        results = []
        per_det_ms = elapsed_ms / max(len(raw), 1)

        for det in raw:
            mask_area = 0.0
            mask_rle_str = det.get("mask_rle")

            if mask_rle_str:
                try:
                    rle = (
                        json.loads(mask_rle_str)
                        if isinstance(mask_rle_str, str)
                        else mask_rle_str
                    )
                    counts = rle.get("counts", [])
                    # Proper COCO RLE: odd-indexed runs are foreground
                    mask_area = float(
                        sum(counts[i] for i in range(1, len(counts), 2))
                    )
                except Exception:
                    pass

            results.append(RefinerResult(
                bbox_in_crop=det["bbox"],
                class_id=det["class_id"],
                class_name=det["class_name"],
                confidence=det["confidence"],
                mask_rle=mask_rle_str,
                mask_area_px=mask_area,
                inference_ms=per_det_ms,
            ))

        return results


# ---------------------------------------------------------------------------
# Mock backend (testing)
# ---------------------------------------------------------------------------

class MockRefinerBackend:
    """Mock backend for testing — returns synthetic results.

    Configurable:
      always_detect=True:  returns a detection matching expected_class
      always_detect=False: returns empty (simulates bouncer rejection)
    """

    def __init__(
        self,
        always_detect: bool = True,
        mock_confidence: float = 0.75,
        mock_mask_area: float = 500.0,
    ):
        self._always_detect = always_detect
        self._mock_conf = mock_confidence
        self._mock_area = mock_mask_area

    @property
    def is_available(self) -> bool:
        return True

    def refine_crop(
        self,
        crop: Image.Image,
        expected_class: str,
        confidence_threshold: float = 0.15,
    ) -> List[RefinerResult]:
        if not self._always_detect:
            return []

        w, h = crop.size
        expected_class = _canonical_class_name(expected_class)
        class_id = (
            CLASS_NAMES.index(expected_class)
            if expected_class in CLASS_NAMES
            else 0
        )

        return [RefinerResult(
            bbox_in_crop=[w * 0.1, h * 0.1, w * 0.8, h * 0.8],
            class_id=class_id,
            class_name=expected_class,
            confidence=self._mock_conf,
            mask_rle=None,  # Mock — no real mask
            mask_area_px=self._mock_area,
            inference_ms=5.0,
        )]


# ---------------------------------------------------------------------------
# Top-level refiner (singleton with lazy loading)
# ---------------------------------------------------------------------------

class Mask2FormerRefiner:
    """Top-level refiner service with lazy backend loading.

    Matches the singleton pattern used in premium_pipeline.py.
    Falls back gracefully if no model is available.
    """

    def __init__(self, backend: Optional[RefinerBackend] = None):
        self._backend = backend
        self._loaded = backend is not None

    @property
    def is_available(self) -> bool:
        self._ensure_loaded()
        return self._backend is not None and self._backend.is_available

    def _ensure_loaded(self):
        if self._loaded:
            return
        self._loaded = True
        if self._backend is None:
            self._backend = TorchRefinerBackend()

    def refine_crop(
        self,
        crop: Image.Image,
        expected_class: str,
        confidence_threshold: float = 0.15,
    ) -> List[RefinerResult]:
        self._ensure_loaded()
        if self._backend is None or not self._backend.is_available:
            return []
        return self._backend.refine_crop(
            crop, expected_class, confidence_threshold,
        )


# Module-level singleton (lazy — won't load model until first use)
mask2former_refiner = Mask2FormerRefiner()
