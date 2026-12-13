"""
Harness agent adapters — typed execution adapters for the three pipeline agents.

Each agent wraps a real model service and returns typed harness outputs.
Agents degrade gracefully: missing dependencies or absent API keys cause
an "abstain" / empty-detection response so the pipeline never hard-crashes.

Agents:
  YOLODetectorAgent  — YOLO/SAHI proposals → List[DetectorOutput]
  VlmDescribeAgent   — class-selective crop description → Optional[VlmDescribeResult]
  QwenJudgeAgent     — legacy OpenRouter judge adapter → ChallengerOutput

Dependency injection:
  Lanes receive agent instances at construction time.  Tests pass
  lightweight fakes that implement the same async interface.
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
import base64
import functools
import io
import json
import logging
import os
import re
import threading
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import httpx
import numpy as np
from PIL import Image

from app.harness.contracts import (
    ChallengerOutput,
    DetectorOutput,
)
from app.harness.cancellation import fail_on_stray_cancellation
from app.harness.crop_service import CropArtifact, CropService, CropVariant
from app.harness.usage_context import OpenRouterJobBudgetExceeded
from app.core.rfdetr_runtime_contract import (
    LEGACY_SINGLE_CLASS_HEAD_OUTPUTS,
    SERVING_RFDETR_VERSION,
    assert_loaded_checkpoint_contract,
    assert_rfdetr_version,
)
from app.models.premium import ViewSlot

logger = logging.getLogger(__name__)


_DETECTION_HEALTH_CONTEXT: ContextVar[Optional[Dict[int, Dict[str, Any]]]] = ContextVar(
    "detection_health_by_detector",
    default=None,
)


def _record_detection_health(detector: Any, health: Dict[str, Any]) -> None:
    """Store per-call health without sharing an async run's result globally."""
    detector.last_detection_health = health
    active = _DETECTION_HEALTH_CONTEXT.get()
    if active is not None:
        active[id(detector)] = dict(health)


def detector_health(detector: Any) -> Dict[str, Any]:
    """Return health captured in this task, with a direct-test fallback."""
    active = _DETECTION_HEALTH_CONTEXT.get()
    if active is not None and id(detector) in active:
        return dict(active[id(detector)])
    return dict(getattr(detector, "last_detection_health", {}))

# YOLO class names (must match data.yaml)
YOLO_CLASS_NAMES = [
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

LEGACY_CLASS_ALIASES = {
    "spine_split": "spine_issue",
}


def canonical_yolo_class_name(class_name: str) -> str:
    normalized = str(class_name or "").strip().lower().replace("-", "_").replace(" ", "_")
    return LEGACY_CLASS_ALIASES.get(normalized, normalized)


# OpenRouter API endpoint
_OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

# Optional, evaluation-only OpenRouter request contract. Production requests
# remain unchanged when this variable is absent. The clean rescue evaluator
# sets it before importing the harness so every OpenRouter call (describe,
# primary judge, repair, second pass, and critic) receives the same immutable
# routing controls and fails closed on an unregistered model or response drift.
_OPENROUTER_EVAL_CONTRACT_ENV = "PREMIUM_OPENROUTER_EVAL_CONTRACT"

# Default HTTP timeout for VLM calls
_VLM_TIMEOUT_SEC = 45
_OPENROUTER_TIMEOUT_ENV = "PREMIUM_OPENROUTER_TIMEOUT_SEC"


class OpenRouterEvaluationTerminalError(RuntimeError):
    """An evaluation VLM lane failed and must invalidate the current arm."""

    def __init__(self, message: str, *, stage: str, model: str, kind: str) -> None:
        super().__init__(message)
        self.stage = stage
        self.model = model
        self.kind = kind

    def evidence(self) -> Dict[str, str]:
        return {"stage": self.stage, "model": self.model, "kind": self.kind}


def openrouter_evaluation_enabled() -> bool:
    """Return whether the fail-closed OpenRouter evaluation contract is active."""

    raw = os.environ.get(_OPENROUTER_EVAL_CONTRACT_ENV)
    return raw is not None and bool(raw.strip())

LMSTUDIO_JUDGE_JSON_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "index": {"type": "integer"},
        "candidate_class": {"type": "string"},
        "verdict": {"type": "string", "enum": ["confirm", "reject", "review_rebox_reclass", "uncertain"]},
        "adjusted_confidence": {"type": "number"},
        "adjusted_severity": {"type": "integer"},
        "corrected_class": {"type": "string"},
        "canonical_class": {"type": "string"},
        "visual_evidence": {"type": "string"},
        "context_crosscheck": {"type": "string"},
        "zoom_crosscheck": {"type": "string"},
        "reference_crosscheck": {"type": "string"},
        "why_not_alternative": {"type": "string"},
        "box_or_class_issue": {"type": "string"},
        "box_edit_reason": {"type": "string"},
        "memory_effect": {"type": "string"},
        "reason": {"type": "string"},
        "review_reasons": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "required": ["verdict", "visual_evidence"],
    "additionalProperties": True,
}

LMSTUDIO_DESCRIBE_JSON_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "description": {"type": "string"},
        "likely_defect": {"type": "boolean"},
        "suggested_class": {"type": "string"},
        "severity_estimate": {"type": "integer"},
        "location_in_crop": {"type": "string"},
    },
    "required": ["description", "likely_defect", "suggested_class", "severity_estimate", "location_in_crop"],
    "additionalProperties": True,
}


def _optional_positive_int_env(name: str, default: Optional[int]) -> Optional[int]:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        logger.warning("Invalid %s=%r; using %r", name, raw, default)
        return default
    return value if value > 0 else None


def _ollama_user_text_for_model(model: str, user_text: str) -> str:
    """Nudge Qwen3 thinking tags to emit final JSON before exhausting budget."""
    if model.lower().startswith("qwen3") and not user_text.lstrip().startswith("/no_think"):
        return f"/no_think\n{user_text}"
    return user_text


# ---------------------------------------------------------------------------
# VLM describe result
# ---------------------------------------------------------------------------

@dataclass
class VlmDescribeResult:
    """Structured output from the crop-level describe agent."""
    description: str = ""
    likely_defect: bool = True
    suggested_class: str = ""
    severity_estimate: int = 5    # 0-10
    location_in_crop: str = "center"
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    success: bool = False
    error: Optional[str] = None
    # Per-feature findings from the "features" prompt mode; empty for legacy.
    features: List[Dict[str, Any]] = field(default_factory=list)
    prompt_mode: str = "legacy"


# Backward-compatible export for older tests/artifacts that still import the
# historical Gemma-specific type name.
GemmaDescribeResult = VlmDescribeResult


# Feature-list describer (region_family_describer.v1, benched on owner labels
# 2026-09-23). Families are the canonical 14; the model names each visible
# feature's family itself rather than confirming the detector's guess.
DESCRIBE_FEATURE_FAMILIES: Dict[str, str] = {
    "corner_wear": "blunting, rounding, fraying, creasing, or color loss at a cover corner",
    "crease_bend": "a fold line, crease, bend, or dent in the paper (color-breaking or not)",
    "tear_chip": "a tear or slit in the paper, or a small chip broken from an edge",
    "stain": "a discoloured mark or spot from liquid, oil, food, or dirt",
    "foxing": "small brownish age spots, often clustered",
    "surface_wear": "rubbing, scuffing, gloss loss, or soiling on the cover surface",
    "writing_marking": "handwriting, pen or pencil marks, stamps, or added stickers "
                       "(not printed text and not a printed artist signature)",
    "tape": "tape, tape residue, or glue repair",
    "spine_issue": "spine stress lines, color-breaking spine ticks, spine roll, or a spine split",
    "detached_cover": "the cover is separated from one or both staples",
    "missing_piece": "a piece of the cover is physically absent: the table, backing, or "
                     "interior page shows where cover paper should be",
    "water_damage": "rippling, cockling, warping, or tide lines from water",
    "color_fading": "sun or age fading or tanning of the printed colors",
    "staple_issue": "rust at a staple, or a pulled, loose, missing, or misaligned staple, "
                    "or paper bulging, puckering, or tearing at a staple",
}
DESCRIBE_NOT_DAMAGE_KINDS = (
    "printed_art", "printed_text_or_signature", "background_or_table", "glare_or_reflection",
    "shadow", "photo_blur_or_artifact", "normal_construction", "none",
)
_DESCRIBE_SEVERITY_SCALE = {"faint": 2, "light": 3, "moderate": 5, "heavy": 8}


def parse_describe_features(parsed: Optional[Dict[str, Any]]) -> Optional[List[Dict[str, Any]]]:
    """Validated feature list from a features-mode reply, or None if unusable."""
    features = parsed.get("features") if isinstance(parsed, dict) else None
    if not isinstance(features, list) or not features:
        return None
    allowed = set(DESCRIBE_FEATURE_FAMILIES) | {"not_damage"}
    cleaned: List[Dict[str, Any]] = []
    for item in features[:4]:
        if not isinstance(item, dict):
            return None
        damage = str(item.get("physical_damage") or "").strip().lower()
        family = str(item.get("family") or "").strip()
        if damage not in {"yes", "no", "uncertain"} or family not in allowed:
            return None
        cleaned.append({
            "what_is_visible": str(item.get("what_is_visible") or "").strip(),
            "location_in_crop": str(item.get("location_in_crop") or "").strip(),
            "physical_damage": damage,
            "family": family,
            "not_damage_kind": str(item.get("not_damage_kind") or "none").strip(),
            "severity": str(item.get("severity") or "not_applicable").strip().lower(),
        })
    return cleaned


def describe_result_from_features(
    features: List[Dict[str, Any]],
    class_name: str,
    latency_ms: float,
) -> VlmDescribeResult:
    """Derive the legacy describe fields from per-feature findings."""
    damaged = [f for f in features if f["physical_damage"] == "yes"]
    uncertain = [f for f in features if f["physical_damage"] == "uncertain"]
    lead = (damaged or uncertain or features)[0]
    suggested = lead["family"] if (damaged or uncertain) and lead["family"] != "not_damage" else "none"
    severity = max((_DESCRIBE_SEVERITY_SCALE.get(f["severity"], 0) for f in damaged), default=0)
    description = "; ".join(
        f"{f['what_is_visible']} ({f['family'] if f['physical_damage'] != 'no' else f['not_damage_kind']}"
        f", damage={f['physical_damage']})"
        for f in features
    )
    return VlmDescribeResult(
        description=description,
        # "uncertain" is not evidence against the proposal, so only an all-"no"
        # reply marks the proposal as a likely false positive.
        likely_defect=bool(damaged or uncertain),
        suggested_class=suggested or class_name,
        severity_estimate=severity,
        location_in_crop=lead["location_in_crop"] or "n/a",
        latency_ms=latency_ms,
        success=True,
        features=features,
        prompt_mode="features",
    )


# ---------------------------------------------------------------------------
# YOLODetectorAgent
# ---------------------------------------------------------------------------

class YOLODetectorAgent:
    """Runs YOLO/SAHI tiled inference and returns typed DetectorOutputs.

    Falls back to importing the existing SAHIDetector from the app services.
    If ultralytics/sahi are absent returns an empty list so the pipeline
    degrades to VLM-only mode.

    Args:
        model_path: Path to the YOLO weights (.pt file).
        confidence_threshold: Minimum YOLO confidence to emit a detection.
        crop_service: CropService instance to register crops for each detection.
        target_classes: If non-empty, filter to only these class names.
        crop_variant: Which crop variant to use when registering crops.
    """

    def __init__(
        self,
        model_path: str,
        confidence_threshold: float = 0.25,
        crop_service: Optional[CropService] = None,
        target_classes: Optional[Set[str]] = None,
        crop_variant: str = CropVariant.STANDARD,
    ) -> None:
        self._model_path = model_path
        self._confidence_threshold = confidence_threshold
        self._crop_service = crop_service if crop_service is not None else CropService()
        self._target_classes = target_classes or set()
        self._crop_variant = crop_variant
        self._detector = None   # lazy-loaded
        # Kept separately from the returned proposals: an empty, successful
        # inference is materially different from an unavailable proposer.
        self.last_detection_health: Dict[str, Any] = {"outcome": "not_attempted"}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def detect(
        self,
        image: Image.Image,
        view: ViewSlot,
    ) -> List[DetectorOutput]:
        """Run YOLO/SAHI on *image* and return typed detection outputs.

        Also registers a crop artifact in the CropService for each detection
        so downstream challenger/severity stages can access the crop by key.

        Returns empty list if model is unavailable or no detections pass the
        confidence threshold.
        """
        try:
            detector = self._load_detector()
        except Exception as exc:
            logger.warning("YOLODetectorAgent: model load failed — %s", exc)
            _record_detection_health(self, {"outcome": "failed", "error": type(exc).__name__})
            return []

        if detector is None:
            _record_detection_health(self, {"outcome": "failed", "error": "detector_unavailable"})
            return []

        try:
            raw_results = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: detector.predict(np.asarray(image)),
            )
        except Exception as exc:
            logger.warning("YOLODetectorAgent: prediction failed — %s", exc)
            _record_detection_health(self, {"outcome": "failed", "error": type(exc).__name__})
            return []

        detections = getattr(raw_results, "detections", raw_results)
        outputs: List[DetectorOutput] = []
        for det in detections:
            confidence = float(getattr(det, "confidence", 0.0))
            class_name = canonical_yolo_class_name(str(getattr(det, "class_name", "")))
            if confidence < self._confidence_threshold:
                continue
            if self._target_classes and class_name not in self._target_classes:
                continue

            # SAHI returns [x1, y1, x2, y2]; convert to COCO [x, y, w, h]
            x1, y1, x2, y2 = getattr(det, "bbox")
            coco_bbox = [x1, y1, x2 - x1, y2 - y1]

            crop = self._crop_service.extract(
                image, coco_bbox, view, variant=self._crop_variant
            )
            class_id = YOLO_CLASS_NAMES.index(class_name) \
                if class_name in YOLO_CLASS_NAMES else -1

            outputs.append(DetectorOutput(
                detection_id=uuid.uuid4().hex[:10],
                class_name=class_name,
                class_id=class_id,
                bbox=coco_bbox,
                confidence=confidence,
                source="yolo",
                view=view.value,
                crop_key=crop.key,
                tile_id=(
                    str(getattr(det, "source_slice"))
                    if getattr(det, "source_slice", None) else None
                ),
            ))

        _record_detection_health(self, {
            "outcome": "succeeded" if outputs else "empty",
            "proposal_count": len(outputs),
        })
        return outputs

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _load_detector(self):
        if self._detector is not None:
            return self._detector
        try:
            from app.services.sahi_inference import SAHIConfig, SAHIDetector
            self._detector = SAHIDetector(
                model_path=self._model_path,
                config=SAHIConfig(confidence_threshold=self._confidence_threshold),
            )
        except ImportError:
            logger.warning("YOLODetectorAgent: sahi_inference not importable — passthrough")
            self._detector = None
        return self._detector


# ---------------------------------------------------------------------------
# RFDETRDetectorAgent
# ---------------------------------------------------------------------------

class RFDETRDetectorAgent:
    """Runs one single-class RF-DETR specialist and returns DetectorOutputs.

    RF-DETR is optional in local/dev installs. If the package or checkpoint is
    unavailable, this agent returns no detections and lets the harness continue
    with the YOLO/SAHI fallback.
    """

    def __init__(
        self,
        model_path: str,
        target_class_name: str,
        target_class_id: int,
        confidence_threshold: float = 0.05,
        crop_service: Optional[CropService] = None,
        model_variant: str = "RFDETRMedium",
        model_id: Optional[str] = None,
        num_classes: int = 0,
        crop_variant: str = CropVariant.STANDARD,
    ) -> None:
        self._model_path = model_path
        self._target_class_name = target_class_name
        self._target_class_id = int(target_class_id)
        self._confidence_threshold = confidence_threshold
        self._crop_service = crop_service if crop_service is not None else CropService()
        self._model_variant = model_variant
        self._model_id = model_id or f"{target_class_name}_rfdetr"
        self._num_classes = num_classes
        self._crop_variant = crop_variant
        self._model = None
        self._load_failed = False
        self.last_detection_health: Dict[str, Any] = {"outcome": "not_attempted"}

    async def detect(
        self,
        image: Image.Image,
        view: ViewSlot,
    ) -> List[DetectorOutput]:
        outputs, _raw_predict_outputs = await self._detect(
            image,
            view,
            predict_threshold=self._confidence_threshold,
            capture_raw_predict=False,
        )
        return outputs

    async def detect_with_raw_predict(
        self,
        image: Image.Image,
        view: ViewSlot,
    ) -> tuple[List[DetectorOutput], List[DetectorOutput]]:
        """Return production-floor proposals plus pre-floor ``predict`` rows.

        This is reserved for explicit diagnostic ledgers.  It asks RF-DETR for
        threshold-zero output, preserves every normalized box/confidence for
        telemetry, and applies the unchanged production floor before creating
        crops or returning proposals to the Harness pipeline.
        """
        return await self._detect(
            image,
            view,
            predict_threshold=0.0,
            capture_raw_predict=True,
        )

    async def detect_raw(self, image: Image.Image, view: ViewSlot) -> List[DetectorOutput]:
        """Return zero-floor proposals without allocating one crop per query."""
        _, raw = await self._detect(
            image, view, predict_threshold=0.0,
            capture_raw_predict=True, emit_crops=False,
        )
        return raw

    async def _detect(
        self,
        image: Image.Image,
        view: ViewSlot,
        *,
        predict_threshold: float,
        capture_raw_predict: bool,
        emit_crops: bool = True,
    ) -> tuple[List[DetectorOutput], List[DetectorOutput]]:
        try:
            model = self._load_model()
        except Exception as exc:
            if not self._load_failed:
                logger.warning(
                    "RFDETRDetectorAgent[%s]: model load failed — %s",
                    self._target_class_name,
                    exc,
                )
            self._load_failed = True
            _record_detection_health(self, {"outcome": "failed", "error": type(exc).__name__})
            return [], []

        if model is None:
            _record_detection_health(self, {"outcome": "failed", "error": "model_unavailable"})
            return [], []

        try:
            raw_results = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: self._predict_with_temp_file(
                    model,
                    image,
                    threshold=predict_threshold,
                ),
            )
        except Exception as exc:
            logger.warning(
                "RFDETRDetectorAgent[%s]: prediction failed — %s",
                self._target_class_name,
                exc,
            )
            _record_detection_health(self, {"outcome": "failed", "error": type(exc).__name__})
            return [], []

        detections = self._normalise_results(raw_results)
        outputs: List[DetectorOutput] = []
        raw_predict_outputs: List[DetectorOutput] = []
        for bbox_xywh, confidence in detections:
            detection_id = uuid.uuid4().hex[:10]
            base_output = DetectorOutput(
                detection_id=detection_id,
                class_name=self._target_class_name,
                class_id=self._target_class_id,
                bbox=bbox_xywh,
                confidence=confidence,
                source="rfdetr",
                view=view.value,
                model_id=self._model_id,
            )
            if capture_raw_predict:
                raw_predict_outputs.append(base_output)
            if not emit_crops or confidence < self._confidence_threshold:
                continue

            crop = self._crop_service.extract(
                image, bbox_xywh, view, variant=self._crop_variant
            )
            outputs.append(DetectorOutput(
                **base_output,
                crop_key=crop.key,
            ))

        _record_detection_health(self, {
            "outcome": "succeeded" if (outputs or raw_predict_outputs) else "empty",
            "proposal_count": len(outputs),
            "raw_predict_count": len(raw_predict_outputs) if capture_raw_predict else None,
        })
        return outputs, raw_predict_outputs

    def _load_model(self):
        if self._load_failed:
            return None
        if self._model is not None:
            return self._model

        if not os.path.exists(self._model_path):
            raise FileNotFoundError(self._model_path)

        try:
            import rfdetr  # type: ignore
        except ImportError as exc:
            raise RuntimeError("rfdetr package is not installed") from exc

        # The production specialists were trained under RF-DETR 1.5.2's
        # one-output convention. Fail closed before a package upgrade can
        # silently resize a checkpoint head at serving time.
        assert_rfdetr_version(SERVING_RFDETR_VERSION)

        try:
            model_cls = getattr(rfdetr, self._model_variant)
        except AttributeError as exc:
            raise RuntimeError(
                f"rfdetr has no model variant {self._model_variant!r}"
            ) from exc

        self._model = model_cls(
            pretrain_weights=self._model_path,
            num_classes=self._num_classes,
        )
        assert_loaded_checkpoint_contract(
            self._model,
            self._model_path,
            expected_outputs=LEGACY_SINGLE_CLASS_HEAD_OUTPUTS,
            require_tensor_equality=True,
        )
        return self._model

    def _predict_with_temp_file(
        self,
        model: Any,
        image: Image.Image,
        *,
        threshold: Optional[float] = None,
    ) -> Any:
        # RF-DETR's public inference API expects an image path.
        with tempfile.NamedTemporaryFile(suffix=".jpg") as tmp:
            image.save(tmp.name, "JPEG", quality=95)
            return model.predict(
                tmp.name,
                threshold=(self._confidence_threshold if threshold is None else threshold),
            )

    def _normalise_results(self, raw_results: Any) -> List[tuple[List[float], float]]:
        if isinstance(raw_results, list):
            raw_results = raw_results[0] if raw_results else None
        if raw_results is None:
            return []

        try:
            count = len(raw_results)
        except TypeError:
            count = 0
        if count <= 0:
            return []

        xyxy = getattr(raw_results, "xyxy", None)
        confs = getattr(raw_results, "confidence", None)
        if xyxy is None or confs is None:
            return []

        detections: List[tuple[List[float], float]] = []
        for idx in range(count):
            box = xyxy[idx].tolist() if hasattr(xyxy[idx], "tolist") else list(xyxy[idx])
            x1, y1, x2, y2 = [float(v) for v in box]
            detections.append((
                [x1, y1, max(0.0, x2 - x1), max(0.0, y2 - y1)],
                float(confs[idx]),
            ))
        return detections


class MultiClassRFDETRAgent(RFDETRDetectorAgent):
    """RF-DETR agent that emits proposals across multiple classes from a
    single multi-class checkpoint (e.g. the unified-flat 14-class Large).

    Differs from RFDETRDetectorAgent:
    - Skips the single-class head assertion (that's per-specialist).
    - Accepts num_classes for the model's head.
    - Filters predictions to a whitelist of emit classes.
    """

    def __init__(
        self,
        *,
        model_path: str,
        emit_class_names: List[str],
        num_classes: int,
        confidence_threshold: float = 0.05,
        crop_service: Optional[CropService] = None,
        model_variant: str = "RFDETRLarge",
        model_id: Optional[str] = None,
        crop_variant: str = CropVariant.STANDARD,
    ) -> None:
        anchor_name = emit_class_names[0] if emit_class_names else "unknown"
        super().__init__(
            model_path=model_path,
            target_class_name=anchor_name,
            target_class_id=(
                YOLO_CLASS_NAMES.index(anchor_name) if anchor_name in YOLO_CLASS_NAMES else 0
            ),
            confidence_threshold=confidence_threshold,
            crop_service=crop_service,
            model_variant=model_variant,
            model_id=model_id or "unified_multi_rfdetr",
            num_classes=num_classes,
            crop_variant=crop_variant,
        )
        self._emit_class_names: tuple[str, ...] = tuple(emit_class_names)
        self._num_model_classes = num_classes

    def _load_model(self):
        """Skip the single-class head assertion used by per-specialist agents."""
        if self._load_failed:
            return None
        if self._model is not None:
            return self._model

        if not os.path.exists(self._model_path):
            raise FileNotFoundError(self._model_path)

        try:
            import rfdetr  # type: ignore
        except ImportError as exc:
            raise RuntimeError("rfdetr package is not installed") from exc

        assert_rfdetr_version(SERVING_RFDETR_VERSION)

        try:
            model_cls = getattr(rfdetr, self._model_variant)
        except AttributeError as exc:
            raise RuntimeError(
                f"rfdetr has no model variant {self._model_variant!r}"
            ) from exc

        self._model = model_cls(
            pretrain_weights=self._model_path,
            num_classes=self._num_model_classes or 0,
        )
        return self._model

    async def _detect(
        self,
        image: Image.Image,
        view: ViewSlot,
        *,
        predict_threshold: float,
        capture_raw_predict: bool,
        emit_crops: bool = True,
    ) -> tuple[List[DetectorOutput], List[DetectorOutput]]:
        try:
            model = self._load_model()
        except Exception as exc:
            if not self._load_failed:
                logger.warning(
                    "MultiClassRFDETRAgent[%s]: model load failed — %s",
                    self._model_id,
                    exc,
                )
            self._load_failed = True
            _record_detection_health(self, {"outcome": "failed", "error": type(exc).__name__})
            return [], []

        if model is None:
            _record_detection_health(self, {"outcome": "failed", "error": "model_unavailable"})
            return [], []

        try:
            raw_results = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: self._predict_with_temp_file(
                    model,
                    image,
                    threshold=predict_threshold,
                ),
            )
        except Exception as exc:
            logger.warning(
                "MultiClassRFDETRAgent[%s]: prediction failed — %s",
                self._model_id,
                exc,
            )
            _record_detection_health(self, {"outcome": "failed", "error": type(exc).__name__})
            return [], []

        xyxy = getattr(raw_results, "xyxy", None)
        confs = getattr(raw_results, "confidence", None)
        cls_ids = getattr(raw_results, "class_id", None)
        if xyxy is None or confs is None or cls_ids is None:
            _record_detection_health(self, {"outcome": "failed", "error": "invalid_prediction_shape"})
            return [], []

        outputs: List[DetectorOutput] = []
        raw_predict_outputs: List[DetectorOutput] = []
        for i in range(len(raw_results)):
            cls_idx = int(cls_ids[i])
            canonical = _UNIFIED_CLASS_ID_TO_NAME.get(cls_idx)
            if canonical is None or canonical not in self._emit_class_names:
                continue
            if canonical not in YOLO_CLASS_NAMES:
                continue
            conf = float(confs[i])
            box = xyxy[i].tolist() if hasattr(xyxy[i], "tolist") else list(xyxy[i])
            x1, y1, x2, y2 = [float(v) for v in box]
            bbox_xywh = [x1, y1, max(0.0, x2 - x1), max(0.0, y2 - y1)]

            detection_id = uuid.uuid4().hex[:10]
            base = DetectorOutput(
                detection_id=detection_id,
                class_name=canonical,
                class_id=YOLO_CLASS_NAMES.index(canonical),
                bbox=bbox_xywh,
                confidence=conf,
                source="rfdetr",
                view=view.value,
                model_id=self._model_id,
            )
            if capture_raw_predict:
                raw_predict_outputs.append(base)
            if not emit_crops or conf < self._confidence_threshold:
                continue
            crop = self._crop_service.extract(image, bbox_xywh, view, variant=self._crop_variant)
            outputs.append(DetectorOutput(**base, crop_key=crop.key))

        _record_detection_health(self, {
            "outcome": "succeeded" if (outputs or raw_predict_outputs) else "empty",
            "proposal_count": len(outputs),
            "raw_predict_count": len(raw_predict_outputs) if capture_raw_predict else None,
        })
        return outputs, raw_predict_outputs


_UNIFIED_CLASS_ID_TO_NAME: Dict[int, str] = {
    0: "color_fading",
    1: "corner_wear",
    2: "crease_bend",
    3: "detached_cover",
    4: "foxing",
    5: "missing_piece",
    6: "spine_issue",
    7: "stain",
    8: "staple_issue",
    9: "surface_wear",
    10: "tape",
    11: "tear_chip",
    12: "water_damage",
    13: "writing_marking",
}


# ---------------------------------------------------------------------------
# VlmDescribeAgent
# ---------------------------------------------------------------------------

class VlmDescribeAgent:
    """Describes a defect crop with a configured vision model.

    The historical implementation used Gemma 3 27B via OpenRouter. This adapter
    is now provider-neutral and supports local/cloud Ollama vision models so the
    premium harness can run without a cloud VLM endpoint.

    Returns ``None`` when the defect class is not in ``describe_classes``
    (skipping the describe step) or when the configured model call fails.
    """

    _PROMPT_TEMPLATE = (
        "You're an expert comic book grader (CGC standards). An object detector "
        "flagged this crop as a potential '{defect_class}' defect.\n\n"
        "Describe what you actually see in this crop:\n"
        "1. Is there a real '{defect_class}' defect, or is this normal art/printing/binding?\n"
        "2. If a defect IS present, describe its appearance, location within the crop, "
        "and approximate severity.\n"
        "3. If NOT a defect, explain what you see instead (art style, printing, etc).\n\n"
        'Return ONLY valid JSON (no markdown):\n'
        '{{"description": "2-3 sentence description of what you observe", '
        '"likely_defect": true, "suggested_class": "{defect_class}", '
        '"severity_estimate": 5, "location_in_crop": "center-right"}}\n\n'
        'If no real defect: {{"description": "what you see instead", '
        '"likely_defect": false, "suggested_class": "none", '
        '"severity_estimate": 0, "location_in_crop": "n/a"}}'
    )

    _FEATURES_PROMPT_TEMPLATE = (
        "You are the DESCRIBER stage of a comic-book grading pipeline. A detector proposed "
        "possible '{defect_class}' damage in one region of this {view_text}. Detector "
        "proposals are often wrong, and the proposed family is only a hint.\n\n"
        "The image shows the target region marked with a box, with surrounding cover "
        "context. The box is a detector proposal, not evidence.\n\n"
        "Describe each distinct feature inside or immediately beside the target box that a "
        "grader would need to consider (at most four). For each, decide whether it is "
        "physical damage to the comic's paper, cover, spine, or staples, or something else: "
        "printed artwork, printed text or a printed signature, the table or background, glare "
        "or reflection, shadow, photo blur, or normal construction such as an intact staple or "
        "paper edge. Only describe what you can see. If nothing in the box needs grading "
        "attention, return one feature with physical_damage \"no\".\n\n"
        "Families:\n{families}\n\n"
        "Use family \"not_damage\" with a not_damage_kind when a feature is not physical "
        "damage; use not_damage_kind \"none\" when it is damage.\n\n"
        "Return exactly one JSON object and nothing else, in this shape:\n"
        '{{"features": [{{"what_is_visible": "...", "location_in_crop": "...", '
        '"physical_damage": "yes|no|uncertain", "family": "<one family name or not_damage>", '
        '"not_damage_kind": "<one of: {kinds}>", '
        '"severity": "faint|light|moderate|heavy|not_applicable"}}], "region_summary": "..."}}'
    )

    def __init__(
        self,
        describe_classes: Set[str],
        model: str = "google/gemma-3-27b-it",
        api_key: Optional[str] = None,
        provider: str = "openrouter",
        base_url: str = "http://localhost:11434",
        fallback_models: Optional[List[str]] = None,
        max_tokens: int = 250,
        temperature: float = 0.1,
        prompt_mode: str = "legacy",
        reasoning_effort: Optional[str] = None,
        full_reasoning_classes: Optional[Set[str]] = None,
    ) -> None:
        self._describe_classes = describe_classes
        self._reasoning_effort = (reasoning_effort or "").strip() or None
        # Classes that keep the model's default reasoning even when an effort is set.
        self._full_reasoning_classes = set(full_reasoning_classes or ())
        self._prompt_mode = "features" if str(prompt_mode).lower() == "features" else "legacy"
        self._model = model
        self._api_key = api_key or os.environ.get("OPENROUTER_API_KEY", "")
        self._provider = provider.lower()
        self._base_url = base_url.rstrip("/")
        self._fallback_models = fallback_models or []
        self._max_tokens = max_tokens
        self._temperature = temperature

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def prompt_mode(self) -> str:
        return self._prompt_mode

    _ANGLED_LEGEND = (
        "A second image shows the same area from an angled photo of the same cover, which "
        "shows surface relief (creases, dents, spine roll) that a flat photo can hide. A "
        "feature visible in both photos is ONE feature.\n\n"
    )

    def _prompt(self, class_name: str, view_slot: Optional[str], has_angled: bool = False) -> str:
        if self._prompt_mode != "features":
            return self._PROMPT_TEMPLATE.format(defect_class=class_name)
        view = str(getattr(view_slot, "value", view_slot) or "").lower()
        side = "back cover" if "back" in view else "front cover"
        how = "at an angle to show surface relief" if "angled" in view else "flat, square-on"
        if "centerfold" in view:
            view_text = "centerfold photographed flat"
        else:
            view_text = f"{side} photographed {how}"
        prompt = self._FEATURES_PROMPT_TEMPLATE.format(
            defect_class=class_name,
            view_text=view_text,
            families="\n".join(f"- {k}: {v}" for k, v in DESCRIBE_FEATURE_FAMILIES.items()),
            kinds=", ".join(DESCRIBE_NOT_DAMAGE_KINDS),
        )
        if has_angled:
            marker = "Describe each distinct feature"
            prompt = prompt.replace(marker, self._ANGLED_LEGEND + marker, 1)
        return prompt

    def _usable(self, raw: str) -> bool:
        parsed = _parse_json(raw)
        if self._prompt_mode == "features":
            return parse_describe_features(parsed) is not None
        return parsed is not None

    async def describe(
        self,
        crop_artifact: CropArtifact,
        class_name: str,
        view_slot: Optional[str] = None,
        extra_crops: Optional[List[CropArtifact]] = None,
    ) -> Optional[VlmDescribeResult]:
        """Run crop-level description for *class_name* on the crop.

        Returns ``None`` immediately if the class is not in describe_classes
        or if the required provider credentials/config are missing.
        """
        if class_name not in self._describe_classes:
            return None
        if self._provider == "openrouter" and not self._api_key:
            if openrouter_evaluation_enabled():
                raise OpenRouterEvaluationTerminalError(
                    "OpenRouter evaluation API key is missing",
                    stage="describe",
                    model=self._model,
                    kind="missing_api_key",
                )
            logger.debug("VlmDescribeAgent: no API key - skipping describe for %s", class_name)
            return None

        b64 = _pil_to_b64(crop_artifact.image)
        # Extra images (the angled close-up) only reach providers that take several images.
        extras = [c for c in (extra_crops or []) if c is not None] if self._provider == "openrouter" else []
        b64s = [b64, *(_pil_to_b64(c.image) for c in extras)] if extras else None
        prompt = self._prompt(class_name, view_slot, has_angled=bool(extras))

        t0 = time.perf_counter()
        try:
            raw = ""
            last_error: Optional[Exception] = None
            for model in [self._model, *self._fallback_models]:
                try:
                    if self._provider == "ollama":
                        raw = await _ollama_call(
                            base_url=self._base_url,
                            model=model,
                            system="You are an expert comic book grading assistant. Respond with ONLY valid JSON.",
                            user_text=prompt,
                            image_b64=b64,
                            max_tokens=self._max_tokens,
                            temperature=self._temperature,
                        )
                    elif self._provider == "lmstudio":
                        raw = await _lmstudio_call(
                            base_url=self._base_url,
                            model=model,
                            system="You are an expert comic book grading assistant. Respond with ONLY valid JSON.",
                            user_text=prompt,
                            image_b64=b64,
                            max_tokens=self._max_tokens,
                            temperature=self._temperature,
                            json_schema=(
                                LMSTUDIO_DESCRIBE_JSON_SCHEMA
                                if self._prompt_mode == "legacy"
                                else None
                            ),
                        )
                    else:
                        raw = await _openrouter_call(
                            api_key=self._api_key,
                            model=model,
                            system="You are an expert comic book grading assistant. Respond with ONLY valid JSON.",
                            user_text=prompt,
                            image_b64=b64,
                            image_b64s=b64s,
                            max_tokens=self._max_tokens,
                            temperature=self._temperature,
                            reasoning_effort=(
                                None if class_name in self._full_reasoning_classes
                                else self._reasoning_effort
                            ),
                        )
                except OpenRouterJobBudgetExceeded:
                    raise
                except Exception as exc:
                    last_error = exc
                    logger.warning("VlmDescribeAgent: model %s failed - %s", model, exc)
                    continue
                if self._usable(raw):
                    break
                logger.warning(
                    "VlmDescribeAgent: model %s returned unparseable/empty JSON",
                    model,
                )
            else:
                if last_error is not None:
                    raise last_error
        except OpenRouterJobBudgetExceeded:
            raise
        except Exception as exc:
            if self._provider == "openrouter" and openrouter_evaluation_enabled():
                if isinstance(exc, OpenRouterEvaluationTerminalError):
                    raise
                raise OpenRouterEvaluationTerminalError(
                    "OpenRouter evaluation describe call failed",
                    stage="describe",
                    model=self._model,
                    kind="api_or_contract_error",
                ) from exc
            logger.warning("VlmDescribeAgent: API call failed - %s", exc)
            return VlmDescribeResult(success=False, error=str(exc))

        latency_ms = (time.perf_counter() - t0) * 1000
        parsed = _parse_json(raw)
        features = (
            parse_describe_features(parsed) if self._prompt_mode == "features" else None
        )
        if parsed is None or (self._prompt_mode == "features" and features is None):
            if self._provider == "openrouter" and openrouter_evaluation_enabled():
                raise OpenRouterEvaluationTerminalError(
                    "OpenRouter evaluation describe returned unrecovered JSON",
                    stage="describe",
                    model=self._model,
                    kind="json_parse_failed",
                )
            return VlmDescribeResult(success=False, error="json_parse_failed",
                                     latency_ms=latency_ms, prompt_mode=self._prompt_mode)

        if features is not None:
            return describe_result_from_features(features, class_name, latency_ms)
        return VlmDescribeResult(
            description=parsed.get("description", ""),
            likely_defect=bool(parsed.get("likely_defect", True)),
            suggested_class=parsed.get("suggested_class", class_name),
            severity_estimate=int(parsed.get("severity_estimate", 5)),
            location_in_crop=parsed.get("location_in_crop", "center"),
            latency_ms=latency_ms,
            success=True,
        )


# Backward-compatible class alias for callers that have not been migrated yet.
GemmaDescribeAgent = VlmDescribeAgent


# ---------------------------------------------------------------------------
# QwenJudgeAgent
# ---------------------------------------------------------------------------

class QwenJudgeAgent:
    """Legacy OpenRouter judge adapter used by older lane tests.

    Accepts optional describe-model context to improve accuracy on structural
    defect classes (spine_stress, corner_wear, water_damage). The active
    family-lane harness uses the provider-configured judge path in lanes.py.

    Returns an "abstain" ChallengerOutput when the API key is absent so
    the lane treats the detection as confirmed and the pipeline degrades
    gracefully to YOLO-only mode.
    """

    _JUDGE_PROMPT = (
        "You are a comic book grading expert (CGC standards). Analyze this defect crop.\n\n"
        "Defect type detected: {defect_type}\n"
        "Detection confidence: {confidence:.0%}\n"
        "Location on cover: {location}\n"
        "Severity reported: {severity}/3\n"
        "{describe_context}"
        "{class_hint}"
        "{family_context}"
        "Is this a REAL physical defect, or a clear false positive?\n\n"
        'Respond with ONLY valid JSON:\n'
        '{{"verdict": "confirm" or "reject", "adjusted_severity": 1-3, '
        '"adjusted_confidence": 0.0-1.0, "reason": "brief explanation"}}\n\n'
        "IMPORTANT — Your default should be to CONFIRM. Only reject if you are confident "
        "this is NOT a physical defect. The upstream detector has already filtered obvious "
        "non-defects.\n\n"
        'Rules for "reject" (ALL must apply):\n'
        "- You are confident this is NOT physical damage to the paper/cover\n"
        "- It is clearly artwork, normal printing, a scan artifact, or a binding feature\n"
        "- There is no visible wear, stress, discoloration, or damage in the crop\n\n"
        'Rules for "confirm":\n'
        "- Any visible physical damage, wear, or degradation = confirm\n"
        "- If unsure whether it's a defect or not = confirm with lower adjusted_confidence\n"
        "- Subtle or minor defects still get confirmed (use adjusted_severity=1)\n"
        "Severity: 1=minor, 2=moderate, 3=severe"
    )

    # Per-class visual guidance injected into every judge call.
    # Tells the VLM what to look for and what to reject for each defect type.
    _CLASS_HINTS: dict[str, str] = {
        "corner_wear": (
            "CLASS GUIDANCE — corner_wear:\n"
            "REJECT unless the damage is at one of the four physical corners of the cover. "
            "Corner wear = rounding, fraying, blunting, or edge loss specifically at a corner. "
            "The spine runs vertically along the LEFT edge on front covers and the RIGHT edge "
            "on back covers (see Cover side above). Spine-adjacent damage that is not at a corner "
            "is spine_stress or spine_tick, NOT corner_wear. "
            "Damage in the interior or along a non-corner edge is also NOT corner_wear. "
            "Impostors: dark border art, shadows, printed gradients near edges.\n"
        ),
        "water_damage": (
            "CLASS GUIDANCE — water_damage:\n"
            "Look for tide lines — the ring-shaped or gradient boundary staining left when water "
            "dries on paper. The key signature is a distinct stain boundary/ring, often yellowish-brown. "
            "REJECT if the discoloration has no tide-line boundary (that is stain or foxing instead). "
            "Impostors: general soiling, foxing spots, printed color gradients.\n"
        ),
        "foxing": (
            "CLASS GUIDANCE — foxing:\n"
            "Foxing is ALWAYS small, round, discrete brownish spots scattered across the surface — "
            "an oxidation/mold pattern. REJECT if the discoloration is continuous, smeared, or "
            "forms a solid patch (that is stain or water_damage). "
            "Impostors: halftone printing dots, printed texture, scan noise.\n"
        ),
        "writing_marking": (
            "CLASS GUIDANCE — writing_marking:\n"
            "Confirm only handwritten text, pencil/pen marks, price stickers, ownership stamps, "
            "or library stamps added AFTER printing. "
            "REJECT if the marks could plausibly be part of the original printed artwork — "
            "artist signatures printed on the cover, decorative text, or design elements. "
            "When in doubt, REJECT — this class has high false-positive risk from printed art.\n"
        ),
        "tape": (
            "CLASS GUIDANCE — tape:\n"
            "Look for (a) actual tape still present — always rectangular in shape, often slightly "
            "shiny or discolored, or (b) tape residue/staining after removal — a rectangular "
            "outline of discoloration or adhesive residue. "
            "REJECT if there is no rectangular shape or residue outline visible. "
            "Impostors: stickers, labels, printed rectangular design elements.\n"
        ),
        "surface_wear": (
            "CLASS GUIDANCE — surface_wear:\n"
            "General age and handling degradation anywhere on the cover except the spine "
            "(spine defects use spine_tick/spine_stress). Includes color rubbing, scuffing, "
            "light handling creases, stress lines, and general paper fatigue. Very common on "
            "older books. REJECT only if the crop shows no visible wear at all — even subtle "
            "surface degradation should be confirmed.\n"
        ),
        "spine_tick": (
            "CLASS GUIDANCE — spine_tick:\n"
            "Short, fine horizontal stress marks running across the spine — often appearing as "
            "a series of parallel thin lines breaking the spine's color. They are small "
            "(typically a few millimeters wide). "
            "The spine is the LEFT edge on front covers and the RIGHT edge on back covers "
            "(see Cover side above). "
            "REJECT if the marks are not on the spine or if they are broader rolling/buckling "
            "(that is spine_stress). Impostors: printed spine text, barcode lines, scanner streaks.\n"
        ),
        "spine_stress": (
            "CLASS GUIDANCE — spine_stress:\n"
            "Broader rolling, buckling, crushing, or deformation of the spine — not just thin "
            "tick marks. Includes staple stress marks visible from the spine. "
            "The spine is the LEFT edge on front covers and the RIGHT edge on back covers "
            "(see Cover side above). "
            "REJECT if the damage is on the cover face rather than the spine, or if it is "
            "clearly printed design. Impostors: spine title text, color bands, scan edge artifacts.\n"
        ),
        "chip": (
            "CLASS GUIDANCE — chip:\n"
            "A small notch of missing cover material at an edge or corner — the paper has "
            "physically broken away leaving a small gap. Chips are SMALL (a few mm). "
            "If the missing area is larger, use missing_piece instead. "
            "REJECT if the paper is intact with no material actually missing. "
            "Impostors: corner_wear (wear without missing paper), scan edge cutoff.\n"
        ),
        "missing_piece": (
            "CLASS GUIDANCE — missing_piece:\n"
            "A larger area of cover material that is absent — you can see the inner page "
            "(lighter color, different paper texture) showing through where the cover is gone. "
            "The difference in paper texture/color between the printed cover and the exposed "
            "inner page is the key visual tell. "
            "REJECT if the cover surface is intact with no exposed inner page visible.\n"
        ),
        "crease_bend": (
            "CLASS GUIDANCE — crease_bend:\n"
            "A fold, crease, or bend in the cover paper — anywhere except the spine. "
            "Ranges from a light surface impression to a color-breaking fold. "
            "REJECT if the line is a printed design element, scan artifact, or staple stain. "
            "Impostors: print registration lines, design borders, page curvature from scanning.\n"
        ),
        "stain": (
            "CLASS GUIDANCE — stain:\n"
            "Discoloration from a substance (food, ink, oil, unknown liquid) — a solid or "
            "irregular patch. NOT foxing (foxing is spotted), NOT water_damage (water has tide lines). "
            "REJECT if the discoloration matches a tide-line pattern (water_damage) or "
            "spotted/dotted pattern (foxing). Impostors: printed color fills, aged paper toning.\n"
        ),
        "detached_cover": (
            "CLASS GUIDANCE — detached_cover:\n"
            "The cover is partially or fully separated from the interior pages — visible as a "
            "gap or split at the spine hinge. REJECT if the cover is firmly attached. "
            "Impostors: spine shadow, scan gap between cover and pages.\n"
        ),
        "staple_issue": (
            "CLASS GUIDANCE — staple_issue:\n"
            "Rust, damage, misalignment, or pull-through on a staple that is still attached. "
            "Look for orange/brown rust discoloration around the staple or torn paper around it. "
            "REJECT if the staple appears intact, correctly positioned, and rust-free.\n"
        ),
        "spine_issue": (
            "CLASS GUIDANCE — spine_issue:\n"
            "An actual crack, tear, or split along the spine where the paper physically separates. "
            "More severe than spine_stress. REJECT if the spine is intact with no separation. "
            "Impostors: spine shadow, deep color change at spine fold, scan edge.\n"
        ),
        "color_fading": (
            "CLASS GUIDANCE — color_fading:\n"
            "An area where printed color has bleached or faded — appears lighter or washed out "
            "compared to surrounding areas. Common on spines exposed to light. "
            "REJECT if the lighter area is part of the original artwork design. "
            "Impostors: white/light artwork panels, intentional color gradients in the design.\n"
        ),
    }

    def __init__(
        self,
        model: str = "qwen/qwen2.5-vl-32b-instruct",
        api_key: Optional[str] = None,
        max_tokens: int = 200,
        temperature: float = 0.1,
    ) -> None:
        self._model = model
        self._api_key = api_key or os.environ.get("OPENROUTER_API_KEY", "")
        self._max_tokens = max_tokens
        self._temperature = temperature

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def judge(
        self,
        detection: DetectorOutput,
        crop_artifact: CropArtifact,
        describe_result: Optional[VlmDescribeResult] = None,
        family_context: Optional[str] = None,
        view_slot: Optional[ViewSlot] = None,
        **legacy_kwargs: Any,
    ) -> ChallengerOutput:
        """Run Qwen judge on a single detection crop.

        Args:
            detection:     The detector output to challenge.
            crop_artifact: Pre-extracted crop from CropService.
            describe_result: Optional describe-model output to inject as context.
            family_context: Optional rubric-based guidance string.
            view_slot:     Which photo slot this crop came from (front_flat,
                           back_flat, etc.).  Used to correctly orient spine-
                           relative location descriptions — spine is on the LEFT
                           for front covers and on the RIGHT for back covers.

        Returns:
            ``ChallengerOutput`` with verdict "confirm", "reject", or "abstain".
        """
        if describe_result is None and "gemma_result" in legacy_kwargs:
            describe_result = legacy_kwargs["gemma_result"]

        if not self._api_key:
            if openrouter_evaluation_enabled():
                raise OpenRouterEvaluationTerminalError(
                    "OpenRouter evaluation API key is missing",
                    stage="primary_judge",
                    model=self._model,
                    kind="missing_api_key",
                )
            logger.debug("QwenJudgeAgent: no API key - abstaining for %s", detection.class_name)
            return ChallengerOutput(
                detection_id=detection.detection_id,
                verdict="abstain",
                adjusted_confidence=detection.confidence,
                adjusted_severity=2,
                reason="no_api_key",
            )

        b64 = _pil_to_b64(crop_artifact.image)
        location = _describe_location(
            detection.bbox,
            crop_artifact.image_width,
            crop_artifact.image_height,
            view_slot=view_slot,
        )
        is_back = view_slot is not None and "back" in str(view_slot).lower()
        cover_ctx = (
            f"Cover side: {'back (spine is on the RIGHT edge)' if is_back else 'front (spine is on the LEFT edge)'}\n"
        )

        # Build describe-model context block.
        describe_ctx = ""
        if describe_result and describe_result.success:
            likely = "likely defect" if describe_result.likely_defect else "likely false positive"
            describe_ctx = (
                f"\nDescribe model description: \"{describe_result.description}\"\n"
                f"Describe model assessment: {likely}, severity={describe_result.severity_estimate}/10\n"
            )

        # Inject per-class visual guidance when available
        raw_hint = self._CLASS_HINTS.get(detection.class_name, "")
        class_hint = f"\n{raw_hint}\n" if raw_hint else ""

        prompt = self._JUDGE_PROMPT.format(
            defect_type=detection.class_name,
            confidence=detection.confidence,
            location=location,
            severity=2,  # heuristic default before severity stage
            describe_context=describe_ctx,
            class_hint=cover_ctx + class_hint,
            family_context=family_context or "",
        )

        t0 = time.perf_counter()
        try:
            raw = await _openrouter_call(
                api_key=self._api_key,
                model=self._model,
                system="You are an expert comic book grading judge. Respond with ONLY valid JSON.",
                user_text=prompt,
                image_b64=b64,
                max_tokens=self._max_tokens,
                temperature=self._temperature,
            )
        except OpenRouterJobBudgetExceeded:
            raise
        except Exception as exc:
            if openrouter_evaluation_enabled():
                if isinstance(exc, OpenRouterEvaluationTerminalError):
                    raise
                raise OpenRouterEvaluationTerminalError(
                    "OpenRouter evaluation primary judge call failed",
                    stage="primary_judge",
                    model=self._model,
                    kind="api_or_contract_error",
                ) from exc
            logger.warning("QwenJudgeAgent: API call failed for %s - %s",
                           detection.class_name, exc)
            return ChallengerOutput(
                detection_id=detection.detection_id,
                verdict="abstain",
                adjusted_confidence=detection.confidence,
                adjusted_severity=2,
                reason=f"api_error:{exc}",
                latency_ms=(time.perf_counter() - t0) * 1000,
            )

        latency_ms = (time.perf_counter() - t0) * 1000
        parsed = _parse_json(raw)

        if parsed is None:
            if openrouter_evaluation_enabled():
                raise OpenRouterEvaluationTerminalError(
                    "OpenRouter evaluation primary judge returned unrecovered JSON",
                    stage="primary_judge",
                    model=self._model,
                    kind="json_parse_failed",
                )
            # JSON parse failed — default confirm to preserve recall
            return ChallengerOutput(
                detection_id=detection.detection_id,
                verdict="confirm",
                adjusted_confidence=detection.confidence,
                adjusted_severity=2,
                reason="judge_json_parse_failed",
                latency_ms=latency_ms,
            )

        verdict = parsed.get("verdict", "confirm")
        if verdict not in ("confirm", "reject"):
            verdict = "confirm"

        adj_conf = float(parsed.get("adjusted_confidence", detection.confidence))
        adj_conf = max(0.0, min(1.0, adj_conf))
        adj_sev = int(parsed.get("adjusted_severity", 2))
        adj_sev = max(1, min(3, adj_sev))

        output = ChallengerOutput(
            detection_id=detection.detection_id,
            verdict=verdict,
            adjusted_confidence=adj_conf,
            adjusted_severity=adj_sev,
            reason=parsed.get("reason", ""),
            latency_ms=latency_ms,
        )

        # Attach legacy audit fields for downstream artifact compatibility.
        if describe_result and describe_result.success:
            output.gemma_description = describe_result.description
            output.gemma_likely_defect = describe_result.likely_defect
            output.gemma_severity_estimate = describe_result.severity_estimate
            output.gemma_location = describe_result.location_in_crop

        return output


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def judge_wire_image(img: Image.Image, max_dim: int = 768) -> Image.Image:
    """Use the serializer's geometry for cached staged reviewer sheets."""
    w, h = img.size
    if max(w, h) > max_dim:
        scale = max_dim / max(w, h)
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
    return img


def _pil_to_b64(img: Image.Image, max_dim: int = 768) -> str:
    """Encode a PIL image as base64 JPEG, resizing if needed."""
    buf = io.BytesIO()
    judge_wire_image(img, max_dim).save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode("utf-8")


def _describe_location(
    bbox: List[float],
    img_w: int,
    img_h: int,
    view_slot: Optional["ViewSlot"] = None,
) -> str:
    """Human-readable location from COCO [x, y, w, h] bbox.

    Spine is on the LEFT for front covers and on the RIGHT for back covers.
    ``view_slot`` is used to correctly label spine-adjacent regions.
    """
    x, y, w, h = bbox
    cx = (x + w / 2) / max(img_w, 1)
    cy = (y + h / 2) / max(img_h, 1)

    # Determine which horizontal edge is the spine
    is_back = view_slot is not None and "back" in str(view_slot).lower()
    spine_near_right = is_back  # back cover: spine on right; front cover: spine on left

    # Corner detection (within 15% of both edges)
    near_left  = cx < 0.15
    near_right = cx > 0.85
    near_top   = cy < 0.15
    near_bot   = cy > 0.85

    if near_left and near_top:
        return "top-left corner" + (" (spine corner)" if not spine_near_right else "")
    if near_right and near_top:
        return "top-right corner" + (" (spine corner)" if spine_near_right else "")
    if near_left and near_bot:
        return "bottom-left corner" + (" (spine corner)" if not spine_near_right else "")
    if near_right and near_bot:
        return "bottom-right corner" + (" (spine corner)" if spine_near_right else "")

    # Spine edge (within 12% of the spine side)
    if not spine_near_right and cx < 0.12:
        return "spine edge (left)"
    if spine_near_right and cx > 0.88:
        return "spine edge (right)"

    h_pos = "left" if cx < 0.33 else "center" if cx < 0.67 else "right"
    v_pos = "top" if cy < 0.33 else "middle" if cy < 0.67 else "bottom"
    return f"{v_pos}-{h_pos}"


def _parse_json(text: Any) -> Optional[Dict[str, Any]]:
    """Parse JSON from a VLM response, tolerating common model wrappers."""
    if not isinstance(text, str):
        return None
    text = text.strip()
    if not text:
        return None
    for candidate in _json_candidates(text):
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            repaired = _light_json_repair(candidate)
            if repaired == candidate:
                continue
            try:
                parsed = json.loads(repaired)
            except json.JSONDecodeError:
                continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _json_candidates(text: str) -> List[str]:
    candidates = [text]
    candidates.extend(
        match.group(1).strip()
        for match in re.finditer(r"```(?:json)?\s*(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    )
    balanced = _first_balanced_json_object(text)
    if balanced:
        candidates.append(balanced)
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])

    unique: List[str] = []
    seen: Set[str] = set()
    for candidate in candidates:
        candidate = candidate.strip()
        if candidate and candidate not in seen:
            seen.add(candidate)
            unique.append(candidate)
    return unique


def _first_balanced_json_object(text: str) -> Optional[str]:
    start: Optional[int] = None
    depth = 0
    in_string = False
    escape = False
    for idx, char in enumerate(text):
        if start is None:
            if char == "{":
                start = idx
                depth = 1
            continue
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : idx + 1]
    return None


def _light_json_repair(text: str) -> str:
    repaired = text.strip()
    repaired = re.sub(r",\s*([}\]])", r"\1", repaired)
    repaired = repaired.replace("“", '"').replace("”", '"')
    repaired = repaired.replace("‘", "'").replace("’", "'")
    return repaired


def _write_openrouter_usage_row(
    *,
    model: str,
    response_payload: Dict[str, Any],
    latency_ms: float,
    attempts: int = 1,
    retry_sleep_ms: float = 0.0,
    error: Optional[str] = None,
    request_metadata: Optional[Dict[str, Any]] = None,
) -> None:
    """Record OpenRouter token/cost telemetry for the active premium job."""
    from app.harness.usage_context import write_openrouter_usage_row

    try:
        write_openrouter_usage_row(
            model=model,
            response_payload=response_payload,
            latency_ms=latency_ms,
            attempts=attempts,
            retry_sleep_ms=retry_sleep_ms,
            error=error,
            request_metadata=request_metadata,
        )
    except Exception:  # pragma: no cover - telemetry should never fail inference
        logger.exception("Failed to write OpenRouter usage telemetry")


def _openrouter_max_attempts() -> int:
    raw = os.environ.get("PREMIUM_OPENROUTER_MAX_ATTEMPTS", "2").strip()
    try:
        return max(1, int(raw))
    except ValueError:
        logger.warning("Invalid PREMIUM_OPENROUTER_MAX_ATTEMPTS=%r; using 2", raw)
        return 2


def _openrouter_timeout_seconds() -> float:
    raw = os.environ.get(_OPENROUTER_TIMEOUT_ENV, str(_VLM_TIMEOUT_SEC)).strip()
    try:
        return max(1.0, float(raw))
    except ValueError:
        logger.warning("Invalid %s=%r; using %s", _OPENROUTER_TIMEOUT_ENV, raw, _VLM_TIMEOUT_SEC)
        return float(_VLM_TIMEOUT_SEC)


def _openrouter_retry_delay(attempt: int) -> float:
    raw = os.environ.get("PREMIUM_OPENROUTER_RETRY_BASE_DELAY_SEC", "1.5").strip()
    try:
        base = max(0.0, float(raw))
    except ValueError:
        logger.warning("Invalid PREMIUM_OPENROUTER_RETRY_BASE_DELAY_SEC=%r; using 1.5", raw)
        base = 1.5
    return base * max(1, attempt)


def _openrouter_retry_after_max_delay() -> float:
    raw = os.environ.get("PREMIUM_OPENROUTER_RETRY_AFTER_MAX_DELAY_SEC", "45").strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        logger.warning(
            "Invalid PREMIUM_OPENROUTER_RETRY_AFTER_MAX_DELAY_SEC=%r; using 45",
            raw,
        )
        return 45.0


def _openrouter_retry_after_seconds(headers: Any, *, now: Optional[float] = None) -> Optional[float]:
    """Return a bounded Retry-After delay in seconds, if OpenRouter supplied one."""
    if headers is None:
        return None
    try:
        raw = headers.get("Retry-After") or headers.get("retry-after")
    except AttributeError:
        raw = None
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None

    delay: Optional[float]
    try:
        delay = float(text)
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(text)
            if retry_at.tzinfo is None:
                delay = retry_at.timestamp() - (now if now is not None else time.time())
            else:
                delay = retry_at.timestamp() - (now if now is not None else time.time())
        except (TypeError, ValueError, OverflowError):
            return None

    if delay is None:
        return None
    cap = _openrouter_retry_after_max_delay()
    return min(max(0.0, delay), cap)


def _openrouter_rate_limit_reset_seconds(
    response: Any, *, now: Optional[float] = None
) -> Optional[float]:
    """Seconds until an OpenRouter 429 window resets (X-RateLimit-Reset, epoch ms).

    OpenRouter sends the reset as a header or only inside the error body's
    metadata.headers; either way it is bounded like Retry-After.
    """
    raw = None
    try:
        raw = response.headers.get("X-RateLimit-Reset")
    except AttributeError:
        pass
    if raw is None:
        try:
            raw = (((response.json() or {}).get("error") or {}).get("metadata") or {}).get(
                "headers", {}
            ).get("X-RateLimit-Reset")
        except Exception:  # noqa: BLE001 - a missing or odd body just means no hint
            raw = None
    try:
        reset_at = float(raw) / 1000.0
    except (TypeError, ValueError):
        return None
    delay = reset_at - (now if now is not None else time.time())
    return min(max(0.0, delay), _openrouter_retry_after_max_delay())


_MODEL_RATE_LOCK = threading.Lock()
_MODEL_NEXT_SLOT: Dict[str, float] = {}


def _openrouter_model_provider_order(model: str) -> Optional[List[str]]:
    """Preferred providers for a model from PREMIUM_OPENROUTER_PROVIDER_ORDER.

    Format: model=Provider A|Provider B;model2=Provider C. A BYOK key only applies
    to its own provider (an AI Studio key is unused when a Gemini call is routed
    to Vertex), so pinning the order is what makes the key take effect.
    """
    for item in os.environ.get("PREMIUM_OPENROUTER_PROVIDER_ORDER", "").split(";"):
        name, _, providers = item.strip().partition("=")
        if name.strip() == model:
            order = [p.strip() for p in providers.split("|") if p.strip()]
            return order or None
    return None


def _openrouter_model_rpm(model: str) -> Optional[float]:
    """Requests-per-minute cap for a model from PREMIUM_OPENROUTER_MODEL_RPM (model=rpm,...)."""
    for item in os.environ.get("PREMIUM_OPENROUTER_MODEL_RPM", "").split(","):
        name, _, value = item.strip().partition("=")
        if name.strip() == model:
            try:
                rpm = float(value)
            except ValueError:
                return None
            return rpm if rpm > 0 else None
    return None


async def _openrouter_wait_for_rate_slot(model: str) -> float:
    """Space requests to a capped model evenly so they queue instead of hitting 429s."""
    rpm = _openrouter_model_rpm(model)
    if rpm is None:
        return 0.0
    with _MODEL_RATE_LOCK:
        now = time.monotonic()
        slot = max(now, _MODEL_NEXT_SLOT.get(model, now))
        _MODEL_NEXT_SLOT[model] = slot + 60.0 / rpm
    delay = slot - now
    if delay > 0:
        await asyncio.sleep(delay)
    return delay


def _openrouter_should_retry_status(status_code: int) -> bool:
    return status_code == 429 or 500 <= status_code <= 599


def _openrouter_eval_binding(model: str) -> Optional[Dict[str, Any]]:
    """Resolve and validate the optional evaluation-only model binding.

    The environment value is JSON rather than a path so the evaluator can
    archive the exact runtime snapshot without a mutable file lookup at call
    time. Merely setting the variable activates fail-closed behavior: malformed
    contracts and models omitted from ``models`` are hard errors.
    """

    raw = os.environ.get(_OPENROUTER_EVAL_CONTRACT_ENV)
    if raw is None or not raw.strip():
        return None
    try:
        contract = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"{_OPENROUTER_EVAL_CONTRACT_ENV} is not valid JSON"
        ) from exc
    if not isinstance(contract, dict):
        raise RuntimeError(f"{_OPENROUTER_EVAL_CONTRACT_ENV} must be a JSON object")
    if contract.get("schema_version") != "openrouter_eval_contract.v1":
        raise RuntimeError("unsupported OpenRouter evaluation contract schema")
    models = contract.get("models")
    if not isinstance(models, dict) or not isinstance(models.get(model), dict):
        raise RuntimeError(
            f"OpenRouter model {model!r} is not registered in the evaluation contract"
        )
    binding = dict(models[model])
    if "seed" not in binding:
        binding["seed"] = contract.get("seed")
    binding["top_p"] = contract.get("top_p")
    required = {
        "top_p",
        "provider_order",
        "allow_fallbacks",
        "require_parameters",
        "expected_response_model",
        "expected_provider",
    }
    missing = sorted(key for key in required if binding.get(key) is None)
    if "seed" not in binding:
        missing.append("seed")
    if missing:
        raise RuntimeError(
            "OpenRouter evaluation binding is incomplete for "
            f"{model!r}: missing {missing}"
        )
    if not isinstance(binding["provider_order"], list) or not binding["provider_order"]:
        raise RuntimeError("OpenRouter evaluation provider_order must be a non-empty list")
    if binding["allow_fallbacks"] is not False:
        raise RuntimeError("OpenRouter evaluation contract must disable provider fallbacks")
    if binding["require_parameters"] is not True:
        raise RuntimeError("OpenRouter evaluation contract must require request parameters")
    try:
        binding["top_p"] = float(binding["top_p"])
    except (TypeError, ValueError) as exc:
        raise RuntimeError("OpenRouter evaluation top_p must be numeric") from exc
    if binding["seed"] is not None:
        try:
            binding["seed"] = int(binding["seed"])
        except (TypeError, ValueError) as exc:
            raise RuntimeError(
                "OpenRouter evaluation seed must be an integer or null"
            ) from exc
    if not 0.0 <= binding["top_p"] <= 1.0:
        raise RuntimeError("OpenRouter evaluation top_p must be in [0, 1]")
    return binding


def _openrouter_response_evidence(value: Any) -> Dict[str, Any]:
    """Return non-secret response identity/usage safe for failure telemetry."""

    if not isinstance(value, dict):
        return {}
    usage = value.get("usage")
    return {
        "id": value.get("id"),
        "model": value.get("model"),
        "provider": value.get("provider"),
        "usage": dict(usage) if isinstance(usage, dict) else {},
    }


def _openrouter_response_content(value: Any) -> str:
    """Validate the complete chat-completion body before success accounting."""

    if not isinstance(value, dict):
        raise RuntimeError("OpenRouter response body must be a JSON object")
    choices = value.get("choices")
    if not isinstance(choices, list) or not choices:
        raise RuntimeError("OpenRouter response body lacks choices")
    first = choices[0]
    if not isinstance(first, dict):
        raise RuntimeError("OpenRouter response first choice is invalid")
    message = first.get("message")
    if not isinstance(message, dict):
        raise RuntimeError("OpenRouter response choice lacks a message")
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        content = message.get("reasoning") or message.get("reasoning_content")
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("OpenRouter response message has no text content")
    return content


async def _openrouter_sleep_before_retry(
    *,
    model: str,
    attempt: int,
    max_attempts: int,
    reason: str,
    retry_after_sec: Optional[float] = None,
) -> float:
    delay = _openrouter_retry_delay(attempt)
    if retry_after_sec is not None:
        delay = max(delay, retry_after_sec)
    logger.warning(
        "OpenRouter %s attempt %d/%d failed with %s; retrying after %.1fs",
        model,
        attempt,
        max_attempts,
        reason,
        delay,
    )
    await asyncio.sleep(delay)
    return delay


def _stray_cancellation_fails_the_call(what: str):
    """A CancelledError raised under a call while the awaiting task was not cancelled (the client
    dropped the call) is that call's own failure, so the caller's fallbacks handle it; a real
    cancellation of the task still propagates. See app.harness.cancellation."""

    def decorate(func):
        @functools.wraps(func)
        async def guarded(*args: Any, **kwargs: Any):
            return await fail_on_stray_cancellation(func(*args, **kwargs), what)

        return guarded

    return decorate


@_stray_cancellation_fails_the_call("OpenRouter call")
async def _openrouter_call(
    api_key: str,
    model: str,
    system: str,
    user_text: str,
    image_b64: str,
    max_tokens: int,
    temperature: float,
    image_b64s: Optional[List[str]] = None,
    seed: Optional[int] = None,
    top_p: Optional[float] = None,
    provider_order: Optional[List[str]] = None,
    allow_fallbacks: Optional[bool] = None,
    require_parameters: Optional[bool] = None,
    response_metadata: Optional[Dict[str, Any]] = None,
    reasoning_effort: Optional[str] = None,
) -> str:
    """Make a single OpenRouter chat completions call with a vision message.

    Returns the raw text content of the first assistant message.
    Raises httpx.HTTPError on non-2xx responses.

    ``seed`` and provider routing controls are eval-scoped opt-ins. Their
    ``None`` defaults intentionally preserve the production request payload.
    Callers that need routing evidence may pass a mutable ``response_metadata``
    mapping, which is populated from OpenRouter's response without changing
    the function's legacy string return type.
    """
    eval_binding = _openrouter_eval_binding(model)
    if eval_binding is not None:
        expected_values = {
            "seed": eval_binding["seed"],
            "top_p": eval_binding["top_p"],
            "provider_order": [str(value) for value in eval_binding["provider_order"]],
            "allow_fallbacks": False,
            "require_parameters": True,
        }
        supplied_values = {
            "seed": seed,
            "top_p": top_p,
            "provider_order": provider_order,
            "allow_fallbacks": allow_fallbacks,
            "require_parameters": require_parameters,
        }
        conflicts = {
            key: {"supplied": value, "required": expected_values[key]}
            for key, value in supplied_values.items()
            if value is not None and value != expected_values[key]
        }
        if conflicts:
            raise RuntimeError(
                f"OpenRouter call conflicts with evaluation contract: {conflicts}"
            )
        seed = expected_values["seed"]
        top_p = expected_values["top_p"]
        provider_order = expected_values["provider_order"]
        allow_fallbacks = expected_values["allow_fallbacks"]
        require_parameters = expected_values["require_parameters"]

    if eval_binding is None and provider_order is None:
        provider_order = _openrouter_model_provider_order(model)
    image_parts = image_b64s if image_b64s is not None else ([image_b64] if image_b64 else [])
    content: List[Dict[str, Any]] = []
    for b64 in image_parts:
        if not b64:
            continue
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
            }
        )
    content.append({"type": "text", "text": user_text})

    payload = {
        "model": model,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": content},
        ],
    }
    if seed is not None:
        payload["seed"] = int(seed)
    if top_p is not None:
        payload["top_p"] = float(top_p)
    if (
        provider_order is not None
        or allow_fallbacks is not None
        or require_parameters is not None
    ):
        provider: Dict[str, Any] = {}
        if provider_order is not None:
            provider["order"] = [str(value) for value in provider_order]
        if allow_fallbacks is not None:
            provider["allow_fallbacks"] = bool(allow_fallbacks)
        if require_parameters is not None:
            provider["require_parameters"] = bool(require_parameters)
        payload["provider"] = provider
    request_metadata = {
        "temperature": float(temperature),
        "top_p": float(top_p) if top_p is not None else None,
        "seed": int(seed) if seed is not None else None,
        "max_tokens": int(max_tokens),
        "provider_order": (
            [str(value) for value in provider_order]
            if provider_order is not None
            else None
        ),
        "allow_fallbacks": allow_fallbacks,
        "require_parameters": require_parameters,
    }
    reasoning_exclude = os.environ.get("PREMIUM_OPENROUTER_REASONING_EXCLUDE", "").lower()
    if reasoning_effort == "off":
        # Some models (MiMo) ignore effort levels; only disabling reasoning shortens them.
        payload["reasoning"] = {"enabled": False}
    elif reasoning_effort:
        # Per-call effort (e.g. the describer's) takes precedence over the global switch.
        payload["reasoning"] = {"effort": str(reasoning_effort), "exclude": True}
    elif (
        reasoning_exclude in {"1", "true", "yes", "on"}
        or model.startswith("openai/gpt-5")
        or model.startswith("moonshotai/kimi-k")
    ):
        payload["reasoning"] = {
            "effort": os.environ.get("PREMIUM_OPENROUTER_REASONING_EFFORT", "minimal"),
            "exclude": True,
        }

    max_attempts = _openrouter_max_attempts()
    data: Dict[str, Any] = {}
    started = time.time()
    retry_sleep_total = 0.0
    attempts_used = 0
    for attempt in range(1, max_attempts + 1):
        from app.harness.usage_context import (
            OpenRouterKeyProblem,
            job_api_key,
            key_failure_kind,
            note_key_problem,
            reserve_openrouter_attempt,
        )

        await reserve_openrouter_attempt()
        attempts_used = attempt
        await _openrouter_wait_for_rate_slot(model)
        try:
            async with httpx.AsyncClient(timeout=_openrouter_timeout_seconds()) as client:
                resp = await client.post(
                    _OPENROUTER_URL,
                    json=payload,
                    headers={
                        # A job that runs on its owner's key uses that key (alpha M2.10); every other
                        # job uses the key this worker started with.
                        "Authorization": f"Bearer {job_api_key(api_key)}",
                        "Content-Type": "application/json",
                    },
                )
                try:
                    resp.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    body = resp.text[:500].replace("\n", " ")
                    enriched_exc = httpx.HTTPStatusError(
                        f"{exc}; body={body}",
                        request=exc.request,
                        response=exc.response,
                    )
                    try:
                        refusal = resp.json()
                    except (ValueError, json.JSONDecodeError):
                        refusal = {}
                    key_problem = key_failure_kind(resp.status_code, refusal)
                    if key_problem and note_key_problem(key_problem):
                        # The provider refused the job's own key. Not tried again: the job stops and
                        # its owner is told what to put right (the worker ends it as a pause).
                        _write_openrouter_usage_row(
                            model=model,
                            response_payload={},
                            latency_ms=(time.time() - started) * 1000,
                            attempts=attempts_used,
                            retry_sleep_ms=retry_sleep_total * 1000,
                            error=f"own key refused: {key_problem} (HTTP {resp.status_code})",
                            request_metadata=request_metadata,
                        )
                        raise OpenRouterKeyProblem(key_problem) from exc
                    # A 402 with no key problem is the provider's passing shortage while other requests
                    # settle; it says how long to wait.
                    passing_shortage = resp.status_code == 402 and key_problem is None
                    if (
                        attempt < max_attempts
                        and (_openrouter_should_retry_status(resp.status_code) or passing_shortage)
                    ):
                        retry_after = _openrouter_retry_after_seconds(resp.headers)
                        if retry_after is None and resp.status_code == 429:
                            retry_after = _openrouter_rate_limit_reset_seconds(resp)
                        retry_sleep_total += await _openrouter_sleep_before_retry(
                            model=model,
                            attempt=attempt,
                            max_attempts=max_attempts,
                            reason=f"HTTP {resp.status_code}",
                            retry_after_sec=retry_after,
                        )
                        continue
                    _write_openrouter_usage_row(
                        model=model,
                        response_payload={},
                        latency_ms=(time.time() - started) * 1000,
                        attempts=attempts_used,
                        retry_sleep_ms=retry_sleep_total * 1000,
                        error=str(enriched_exc),
                        request_metadata=request_metadata,
                    )
                    raise enriched_exc from exc
                try:
                    decoded = resp.json()
                except (ValueError, json.JSONDecodeError) as exc:
                    error = "OpenRouter returned a non-JSON success body"
                    _write_openrouter_usage_row(
                        model=model,
                        response_payload={},
                        latency_ms=(time.time() - started) * 1000,
                        attempts=attempts_used,
                        retry_sleep_ms=retry_sleep_total * 1000,
                        error=error,
                        request_metadata=request_metadata,
                    )
                    raise RuntimeError(error) from exc
                data = decoded
                break
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
            if attempt >= max_attempts:
                _write_openrouter_usage_row(
                    model=model,
                    response_payload={},
                    latency_ms=(time.time() - started) * 1000,
                    attempts=attempts_used,
                    retry_sleep_ms=retry_sleep_total * 1000,
                    error=str(exc),
                    request_metadata=request_metadata,
                )
                raise
            retry_sleep_total += await _openrouter_sleep_before_retry(
                model=model,
                attempt=attempt,
                max_attempts=max_attempts,
                reason=exc.__class__.__name__,
            )
    if not data:
        _write_openrouter_usage_row(
            model=model,
            response_payload={},
            latency_ms=(time.time() - started) * 1000,
            attempts=attempts_used,
            retry_sleep_ms=retry_sleep_total * 1000,
            error="OpenRouter returned no response payload",
            request_metadata=request_metadata,
        )
        raise RuntimeError(f"OpenRouter {model} returned no response payload")

    try:
        if eval_binding is not None:
            response_model = str(data.get("model") or "")
            serving_provider = str(data.get("provider") or "")
            expected_model = str(eval_binding["expected_response_model"])
            expected_provider = str(eval_binding["expected_provider"])
            if response_model != expected_model or serving_provider != expected_provider:
                raise RuntimeError(
                    "OpenRouter evaluation response identity mismatch: "
                    f"requested={model!r}, response_model={response_model!r} "
                    f"(expected {expected_model!r}), provider={serving_provider!r} "
                    f"(expected {expected_provider!r})"
                )
        content_text = _openrouter_response_content(data)
    except Exception as exc:
        _write_openrouter_usage_row(
            model=model,
            response_payload=_openrouter_response_evidence(data),
            latency_ms=(time.time() - started) * 1000,
            attempts=attempts_used,
            retry_sleep_ms=retry_sleep_total * 1000,
            error=str(exc),
            request_metadata=request_metadata,
        )
        raise
    _write_openrouter_usage_row(
        model=model,
        response_payload=data,
        latency_ms=(time.time() - started) * 1000,
        attempts=attempts_used,
        retry_sleep_ms=retry_sleep_total * 1000,
        request_metadata=request_metadata,
    )

    if response_metadata is not None:
        choices = data.get("choices")
        first_choice = choices[0] if isinstance(choices, list) and choices else {}
        if not isinstance(first_choice, dict):
            first_choice = {}
        response_metadata.update(
            {
                "generation_id": data.get("id"),
                "response_model": data.get("model"),
                "serving_provider": data.get("provider"),
                "requested_seed": seed,
                "requested_top_p": top_p,
                "requested_provider_order": (
                    [str(value) for value in provider_order]
                    if provider_order is not None
                    else None
                ),
                "requested_allow_fallbacks": allow_fallbacks,
                "requested_require_parameters": require_parameters,
                "finish_reason": first_choice.get("finish_reason"),
                "native_finish_reason": first_choice.get("native_finish_reason"),
                "usage": dict(data.get("usage") or {}),
            }
        )

    return content_text


async def _lmstudio_call(
    base_url: str,
    model: str,
    system: str,
    user_text: str,
    image_b64: str,
    max_tokens: int,
    temperature: float,
    image_b64s: Optional[List[str]] = None,
    json_schema: Optional[Dict[str, Any]] = None,
    timeout_sec: Optional[float] = None,
) -> str:
    """Make one LM Studio OpenAI-compatible chat completions call."""
    content: List[Dict[str, Any]] = [{"type": "text", "text": user_text}]
    images = [image for image in (image_b64s or []) if image]
    if not images and image_b64:
        images = [image_b64]
    for image in images:
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{image}"},
            }
        )

    payload: Dict[str, Any] = {
        "model": model,
        "stream": False,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": content},
        ],
    }
    if json_schema is not None:
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": "comic_grader_response",
                "schema": json_schema,
                "strict": False,
            },
        }
    else:
        payload["response_format"] = {"type": "text"}

    if timeout_sec is None:
        raw_timeout = os.getenv("PREMIUM_LMSTUDIO_JUDGE_TIMEOUT_SEC", "300").strip()
        try:
            timeout_sec = max(1.0, float(raw_timeout))
        except ValueError:
            timeout_sec = 300.0
    timeout = httpx.Timeout(connect=10.0, read=timeout_sec, write=30.0, pool=10.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(f"{base_url.rstrip('/')}/v1/chat/completions", json=payload)
        try:
            resp.raise_for_status()
        except httpx.HTTPStatusError as exc:
            body = resp.text[:500].replace("\n", " ")
            raise httpx.HTTPStatusError(
                f"{exc}; body={body}",
                request=exc.request,
                response=exc.response,
            ) from exc
        data = resp.json()

    message = data.get("choices", [{}])[0].get("message", {})
    content_text = message.get("content")
    if not content_text:
        content_text = message.get("reasoning_content")
    return str(content_text or "")


async def _ollama_call(
    base_url: str,
    model: str,
    system: str,
    user_text: str,
    image_b64: str,
    max_tokens: int,
    temperature: float,
    json_format: bool = True,
    image_b64s: Optional[List[str]] = None,
) -> str:
    """Make a single local/cloud Ollama chat call with a vision message."""
    options = {
        "temperature": temperature,
        "num_predict": max_tokens,
    }
    num_ctx = _optional_positive_int_env("PREMIUM_OLLAMA_NUM_CTX", 4096)
    num_batch = _optional_positive_int_env("PREMIUM_OLLAMA_NUM_BATCH", 128)
    if num_ctx is not None:
        options["num_ctx"] = num_ctx
    if num_batch is not None:
        options["num_batch"] = num_batch

    user_message: Dict[str, Any] = {
        "role": "user",
        "content": _ollama_user_text_for_model(model, user_text),
    }
    images = [image for image in (image_b64s or []) if image]
    if not images and image_b64:
        images = [image_b64]
    if images:
        user_message["images"] = images
    payload = {
        "model": model,
        "stream": False,
        "think": False,
        "messages": [
            {"role": "system", "content": system},
            user_message,
        ],
        "options": options,
    }
    if json_format:
        payload["format"] = "json"
    timeout = httpx.Timeout(connect=10.0, read=180.0, write=20.0, pool=10.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(f"{base_url.rstrip('/')}/api/chat", json=payload)
        try:
            resp.raise_for_status()
        except httpx.HTTPStatusError as exc:
            body = resp.text[:500].replace("\n", " ")
            raise httpx.HTTPStatusError(
                f"{exc}; body={body}",
                request=exc.request,
                response=exc.response,
            ) from exc
        data = resp.json()

    return data.get("message", {}).get("content", "")


async def _codex_cli_call(
    *,
    model: str,
    user_text: str,
    images: List[Image.Image],
    cwd: str,
    timeout_sec: int,
    local_provider: str = "ollama",
    ignore_user_config: bool = False,
) -> str:
    """Run a local model through the Codex CLI and return the final message.

    This intentionally mirrors the June 22 smoke runner: Codex is the wrapper,
    the configured local provider serves the model, and images are attached with repeated
    ``--image`` flags.
    """
    local_provider = (local_provider or "ollama").strip().lower()
    with tempfile.TemporaryDirectory(prefix="comic-grader-codex-") as tmp_dir:
        tmp_path = Path(tmp_dir)
        output_path = tmp_path / "last_message.txt"
        image_paths: List[Path] = []
        for index, image in enumerate(images, start=1):
            image_path = tmp_path / f"image_{index:02d}.jpg"
            image.convert("RGB").save(image_path, quality=92)
            image_paths.append(image_path)

        cmd = [
            "codex",
            "exec",
            "--oss",
            "--local-provider",
            local_provider,
            "-m",
            model,
            "--ephemeral",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "-C",
            cwd,
            "--output-last-message",
            str(output_path),
            "--color",
            "never",
        ]
        if ignore_user_config:
            cmd.extend(["--ignore-user-config", "--ignore-rules"])
        for image_path in image_paths:
            cmd.extend(["--image", str(image_path)])
        cmd.extend(["--", "-"])

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(user_text.encode("utf-8")),
                timeout=timeout_sec,
            )
        except asyncio.TimeoutError as exc:
            proc.kill()
            await proc.communicate()
            raise TimeoutError(f"codex exec timed out after {timeout_sec}s") from exc

        if output_path.exists():
            text = output_path.read_text(encoding="utf-8")
        else:
            text = stdout.decode("utf-8", errors="replace")
        if proc.returncode != 0 and not text.strip():
            stderr_text = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"codex exec failed exit={proc.returncode}: {stderr_text[-600:]}")
        if proc.returncode != 0:
            logger.warning("codex exec exited with %s; using captured final message", proc.returncode)
        return text
