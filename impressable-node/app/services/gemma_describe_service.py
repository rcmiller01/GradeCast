"""
Gemma Describe Service — Class-Selective VLM Description for Defect Crops.

Adds natural-language descriptions and severity estimates to YOLO detections
using Google Gemma 3 27B via OpenRouter. Descriptions are passed to downstream
VLM judges (Qwen) to improve their confirm/deny accuracy.

Based on eval_vlm_describe.py full-run results (487 images, 5,196 detections):
  - Gemma descriptions HELP structural classes: spine_stress (+0.051 AP50),
    corner_wear (+0.062), water_damage (+0.215)
  - Gemma descriptions HURT texture classes: writing_marking (-0.085),
    crease_bend (-0.081), surface_wear (-0.073), stain (-0.098)

Class-selective mode only processes classes where descriptions demonstrably
improve downstream judgment accuracy.

Usage:
    from app.services.gemma_describe_service import gemma_describe_service

    # Check availability
    if gemma_describe_service.is_available:
        results = await gemma_describe_service.describe_detections(
            detections, image, img_w, img_h
        )
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

import httpx
from PIL import Image

from app.core.config import settings
from app.harness.usage_context import (
    OpenRouterJobBudgetExceeded,
    reserve_openrouter_attempt,
    write_openrouter_usage_row,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Default: only describe classes where eval showed clear AP50 improvement
GEMMA_DESCRIBE_CLASSES_DEFAULT: Set[str] = {
    "spine_stress",   # A→D: +0.051 AP50 (+56%)
    "corner_wear",    # A→D: +0.062 AP50 (+13%)
    "water_damage",   # A→D: +0.215 AP50 (+63%)
}

# Classes where Gemma descriptions hurt downstream accuracy — never describe
GEMMA_SKIP_CLASSES: Set[str] = {
    "writing_marking",  # A→D: -0.085 AP50
    "crease_bend",      # A→D: -0.081 AP50
    "surface_wear",     # A→D: -0.073 AP50
    "stain",            # A→D: -0.098 AP50
}

# OpenRouter API
OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"
GEMMA_MODEL_DEFAULT = "google/gemma-3-27b-it"

# Gemma pricing (per M tokens, OpenRouter)
GEMMA_INPUT_COST_PER_MTOK = 0.10
GEMMA_OUTPUT_COST_PER_MTOK = 0.10

# VLM call settings
GEMMA_MAX_TOKENS = 250
GEMMA_TEMPERATURE = 0.1
GEMMA_TIMEOUT_SEC = 30
GEMMA_MAX_CONCURRENT = 8  # max parallel API calls
GEMMA_CROP_MAX_DIM = 768  # max dimension for base64-encoded crop

# ROI context ratio (matches ROIExtractor default)
GEMMA_CROP_CONTEXT_RATIO = 0.3
GEMMA_CROP_MIN_PX = 64

# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------

DESCRIBE_PROMPT = """You're an expert comic book grader (CGC standards). An object detector flagged this crop as a potential '{defect_class}' defect.

Describe what you actually see in this crop:
1. Is there a real '{defect_class}' defect, or is this normal art/printing/binding?
2. If a defect IS present, describe its appearance, location within the crop, and approximate severity.
3. If NOT a defect, explain what you see instead (art style, printing, etc).

Return ONLY valid JSON (no markdown):
{{"description": "2-3 sentence description of what you observe", "likely_defect": true, "suggested_class": "{defect_class}", "severity_estimate": 5, "location_in_crop": "center-right"}}

If no real defect: {{"description": "what you see instead", "likely_defect": false, "suggested_class": "none", "severity_estimate": 0, "location_in_crop": "n/a"}}"""


# ---------------------------------------------------------------------------
# Dataclass
# ---------------------------------------------------------------------------

@dataclass
class GemmaDescribeResult:
    """Result from Gemma describe call for a single detection crop."""
    description: str = ""
    likely_defect: bool = True
    suggested_class: str = ""
    severity_estimate: int = 5
    location_in_crop: str = "center"
    raw_response: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    success: bool = False
    error: Optional[str] = None


@dataclass
class GemmaDescribeTelemetry:
    """Telemetry for a batch of Gemma describe calls."""
    total_calls: int = 0
    successful_calls: int = 0
    failed_calls: int = 0
    skipped_class: int = 0  # detections skipped (class not in describe set)
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_cost_usd: float = 0.0
    total_latency_ms: float = 0.0
    per_class_counts: Dict[str, int] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Helper Functions
# ---------------------------------------------------------------------------

def _pil_to_base64(img: Image.Image, max_dim: int = GEMMA_CROP_MAX_DIM) -> str:
    """Convert PIL image to base64-encoded JPEG, resizing if needed."""
    w, h = img.size
    if max(w, h) > max_dim:
        scale = max_dim / max(w, h)
        img = img.resize((int(w * scale), int(h * scale)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode("utf-8")


def _extract_roi_crop(
    img: Image.Image,
    bbox: List[float],
    context_ratio: float = GEMMA_CROP_CONTEXT_RATIO,
    min_crop_px: int = GEMMA_CROP_MIN_PX,
) -> Image.Image:
    """Extract ROI crop with context padding (matches ROIExtractor logic)."""
    img_w, img_h = img.size
    x, y, w, h = bbox

    # Add context padding
    pad_x = w * context_ratio
    pad_y = h * context_ratio
    x1 = max(0, int(x - pad_x))
    y1 = max(0, int(y - pad_y))
    x2 = min(img_w, int(x + w + pad_x))
    y2 = min(img_h, int(y + h + pad_y))

    # Enforce minimum crop size
    crop_w = x2 - x1
    crop_h = y2 - y1
    if crop_w < min_crop_px or crop_h < min_crop_px:
        cx = (x1 + x2) / 2
        cy = (y1 + y2) / 2
        half = max(min_crop_px, crop_w, crop_h) / 2
        x1 = max(0, int(cx - half))
        y1 = max(0, int(cy - half))
        x2 = min(img_w, int(cx + half))
        y2 = min(img_h, int(cy + half))

    return img.crop((x1, y1, x2, y2))


def _parse_json_response(text: str) -> Optional[Dict[str, Any]]:
    """Parse JSON from VLM response, handling markdown code blocks."""
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Fallback: find first JSON-like object
    match = re.search(r"\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", text)
    if match:
        try:
            return json.loads(match.group())
        except json.JSONDecodeError:
            pass
    return None


# ---------------------------------------------------------------------------
# Service Class
# ---------------------------------------------------------------------------

class GemmaDescribeService:
    """Class-selective Gemma describe service for defect crop enrichment.

    Only runs on classes where Gemma descriptions demonstrably improve
    downstream VLM judgment accuracy. Configurable via environment variables:
      - ENABLE_GEMMA_DESCRIBE: "off" | "log" | "active" (default: "off")
      - GEMMA_DESCRIBE_CLASSES: comma-separated class list (overrides default)
      - GEMMA_DESCRIBE_MODEL: model identifier (default: google/gemma-3-27b-it)
    """

    def __init__(self):
        self._client: Optional[httpx.AsyncClient] = None
        self._describe_classes: Optional[Set[str]] = None
        self._model: Optional[str] = None

    @property
    def mode(self) -> str:
        """Current operational mode: 'off', 'log', or 'active'."""
        return getattr(settings, "ENABLE_GEMMA_DESCRIBE", "off").lower()

    @property
    def is_enabled(self) -> bool:
        """Whether Gemma describe is enabled (log or active mode)."""
        return self.mode in ("log", "active")

    @property
    def is_active(self) -> bool:
        """Whether Gemma descriptions are injected into the pipeline."""
        return self.mode == "active"

    @property
    def is_available(self) -> bool:
        """Whether OpenRouter API key is configured."""
        api_key = getattr(settings, "OPENROUTER_API_KEY", None)
        return bool(api_key) and self.is_enabled

    @property
    def describe_classes(self) -> Set[str]:
        """Set of defect classes that should get Gemma descriptions."""
        if self._describe_classes is None:
            raw = getattr(settings, "GEMMA_DESCRIBE_CLASSES", "")
            if raw:
                self._describe_classes = {c.strip() for c in raw.split(",") if c.strip()}
            else:
                self._describe_classes = GEMMA_DESCRIBE_CLASSES_DEFAULT.copy()
        return self._describe_classes

    @property
    def model(self) -> str:
        """Gemma model identifier for OpenRouter."""
        if self._model is None:
            self._model = getattr(settings, "GEMMA_DESCRIBE_MODEL", GEMMA_MODEL_DEFAULT)
        return self._model

    def should_describe(self, defect_class: str) -> bool:
        """Check if a defect class should receive Gemma description."""
        return defect_class in self.describe_classes

    async def _get_client(self) -> httpx.AsyncClient:
        """Lazy-init async HTTP client."""
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(GEMMA_TIMEOUT_SEC, connect=10.0),
                limits=httpx.Limits(
                    max_connections=GEMMA_MAX_CONCURRENT + 2,
                    max_keepalive_connections=GEMMA_MAX_CONCURRENT,
                ),
            )
        return self._client

    async def _call_gemma(
        self,
        image_b64: str,
        prompt: str,
    ) -> Tuple[str, int, int]:
        """Call Gemma via OpenRouter API. Returns (text, input_tokens, output_tokens)."""
        client = await self._get_client()
        api_key = settings.OPENROUTER_API_KEY
        started = time.monotonic()
        await reserve_openrouter_attempt()
        try:
            resp = await client.post(
                OPENROUTER_API_URL,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self.model,
                    "messages": [{
                        "role": "user",
                        "content": [
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:image/jpeg;base64,{image_b64}",
                                },
                            },
                            {"type": "text", "text": prompt},
                        ],
                    }],
                    "max_tokens": GEMMA_MAX_TOKENS,
                    "temperature": GEMMA_TEMPERATURE,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            write_openrouter_usage_row(
                model=self.model,
                response_payload=data,
                latency_ms=(time.monotonic() - started) * 1000,
            )
        except OpenRouterJobBudgetExceeded:
            raise
        except Exception as exc:
            write_openrouter_usage_row(
                model=self.model,
                response_payload={},
                latency_ms=(time.monotonic() - started) * 1000,
                error=str(exc),
            )
            raise

        text = data["choices"][0]["message"]["content"]
        usage = data.get("usage", {})
        return (
            text,
            usage.get("prompt_tokens", 0),
            usage.get("completion_tokens", 0),
        )

    async def describe_crop(
        self,
        crop: Image.Image,
        defect_class: str,
    ) -> GemmaDescribeResult:
        """Describe a single defect crop using Gemma.

        Args:
            crop: PIL Image of the ROI crop (with context padding).
            defect_class: Expected defect class from YOLO.

        Returns:
            GemmaDescribeResult with description, severity, and metadata.
        """
        result = GemmaDescribeResult(suggested_class=defect_class)
        t0 = time.monotonic()

        try:
            image_b64 = _pil_to_base64(crop)
            prompt = DESCRIBE_PROMPT.format(defect_class=defect_class)
            text, in_tok, out_tok = await self._call_gemma(image_b64, prompt)

            result.raw_response = text
            result.input_tokens = in_tok
            result.output_tokens = out_tok
            result.cost_usd = (
                in_tok * GEMMA_INPUT_COST_PER_MTOK / 1_000_000
                + out_tok * GEMMA_OUTPUT_COST_PER_MTOK / 1_000_000
            )

            # Parse structured response
            parsed = _parse_json_response(text)
            if parsed:
                result.description = parsed.get("description", "")
                result.likely_defect = parsed.get("likely_defect", True)
                result.suggested_class = parsed.get("suggested_class", defect_class)
                result.severity_estimate = int(parsed.get("severity_estimate", 5))
                result.location_in_crop = parsed.get("location_in_crop", "center")
                result.success = True
            else:
                result.description = text[:200]  # raw text fallback
                result.success = True
                result.error = "json_parse_failed"
                logger.warning(
                    "Gemma response parse failed for %s: %.80s",
                    defect_class, text,
                )

        except OpenRouterJobBudgetExceeded:
            raise
        except httpx.TimeoutException:
            result.error = "timeout"
            logger.warning("Gemma describe timeout for %s", defect_class)
        except httpx.HTTPStatusError as e:
            result.error = f"http_{e.response.status_code}"
            logger.warning("Gemma describe HTTP error for %s: %s", defect_class, e)
        except Exception as e:
            result.error = str(e)[:100]
            logger.warning("Gemma describe failed for %s: %s", defect_class, e)
        finally:
            result.latency_ms = (time.monotonic() - t0) * 1000

        return result

    async def describe_detections(
        self,
        detections: List[Dict[str, Any]],
        image: Image.Image,
        img_w: int,
        img_h: int,
        yolo_class_names: Optional[List[str]] = None,
    ) -> GemmaDescribeTelemetry:
        """Run Gemma describe on eligible detections in a batch.

        Modifies detections IN-PLACE by adding:
          - gemma_description: str
          - gemma_severity: int (1-10)
          - gemma_likely_defect: bool
          - gemma_location: str
          - gemma_suggested_class: str

        Args:
            detections: List of detection dicts (YOLO output format).
            image: Full PIL image for crop extraction.
            img_w: Image width.
            img_h: Image height.
            yolo_class_names: Optional class name list for ID→name mapping.

        Returns:
            GemmaDescribeTelemetry with aggregate stats.
        """
        telemetry = GemmaDescribeTelemetry()

        if not self.is_available:
            logger.debug("Gemma describe not available (mode=%s)", self.mode)
            return telemetry

        # Build list of (detection, defect_class) pairs to process
        eligible: List[Tuple[Dict[str, Any], str]] = []
        for d in detections:
            class_name = d.get("class_name")
            if class_name is None and yolo_class_names:
                class_id = d.get("class_id", 0)
                if 0 <= class_id < len(yolo_class_names):
                    class_name = yolo_class_names[class_id]
            if class_name is None:
                class_name = f"class_{d.get('class_id', 0)}"

            if self.should_describe(class_name):
                eligible.append((d, class_name))
                telemetry.per_class_counts[class_name] = (
                    telemetry.per_class_counts.get(class_name, 0) + 1
                )
            else:
                telemetry.skipped_class += 1

        if not eligible:
            logger.info(
                "Gemma describe: 0 eligible detections (skipped=%d)",
                telemetry.skipped_class,
            )
            return telemetry

        logger.info(
            "Gemma describe: %d eligible of %d total (classes: %s)",
            len(eligible), len(detections),
            ", ".join(f"{k}={v}" for k, v in sorted(telemetry.per_class_counts.items())),
        )

        # Extract crops and run Gemma in parallel (bounded concurrency)
        sem = asyncio.Semaphore(GEMMA_MAX_CONCURRENT)

        async def _describe_one(det: Dict[str, Any], cls: str) -> GemmaDescribeResult:
            async with sem:
                bbox = det.get("bbox", [0, 0, 10, 10])
                crop = _extract_roi_crop(image, bbox)
                return await self.describe_crop(crop, cls)

        tasks = [_describe_one(d, cls) for d, cls in eligible]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        # Process results and enrich detections
        for (det, cls), result in zip(eligible, results):
            if isinstance(result, OpenRouterJobBudgetExceeded):
                raise result
            if isinstance(result, Exception):
                logger.warning("Gemma describe exception for %s: %s", cls, result)
                telemetry.failed_calls += 1
                telemetry.total_calls += 1
                continue

            telemetry.total_calls += 1
            telemetry.total_input_tokens += result.input_tokens
            telemetry.total_output_tokens += result.output_tokens
            telemetry.total_cost_usd += result.cost_usd
            telemetry.total_latency_ms += result.latency_ms

            if result.success:
                telemetry.successful_calls += 1

                # Enrich detection dict with Gemma fields
                det["gemma_description"] = result.description
                det["gemma_severity"] = result.severity_estimate
                det["gemma_likely_defect"] = result.likely_defect
                det["gemma_location"] = result.location_in_crop
                det["gemma_suggested_class"] = result.suggested_class

                # In active mode, also populate vlm_description for
                # downstream Qwen judge to receive as context
                if self.is_active and result.description:
                    # Compose description that Qwen judge prompt expects
                    det["gemma_describe_text"] = result.description
                    det["gemma_describe_severity"] = result.severity_estimate
                    det["gemma_describe_location"] = result.location_in_crop
            else:
                telemetry.failed_calls += 1

        logger.info(
            "Gemma describe complete: %d/%d success, %d skipped, "
            "cost=$%.4f, latency=%.1fs",
            telemetry.successful_calls,
            telemetry.total_calls,
            telemetry.skipped_class,
            telemetry.total_cost_usd,
            telemetry.total_latency_ms / 1000,
        )

        return telemetry

    async def close(self):
        """Clean up HTTP client."""
        if self._client and not self._client.is_closed:
            await self._client.aclose()
            self._client = None


# ---------------------------------------------------------------------------
# Module-Level Singleton
# ---------------------------------------------------------------------------

gemma_describe_service = GemmaDescribeService()
