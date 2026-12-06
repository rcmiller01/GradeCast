"""
Metadata Extractor and Web Detection provider interfaces + concrete implementations.

Provider interfaces:
  MetadataExtractorProvider  —  extract cover image metadata signals (year range, publisher, format)
  WebDetectionProvider       —  run web image detection, return entity strings

Concrete implementations:
  GeminiMetadataExtractor   (requires GOOGLE_GEMINI_API_KEY + google-generativeai package)
  CloudVisionWebDetector    (requires GOOGLE_VISION_API_KEY)

Null implementations are returned when feature flags are off or providers unavailable.
"""

import logging
import os
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Provider interfaces
# ---------------------------------------------------------------------------


class MetadataExtractorProvider(ABC):
    """Extract metadata signals from a comic cover image."""

    @abstractmethod
    def is_available(self) -> bool:
        """Return True when the provider is configured and ready."""
        ...

    @abstractmethod
    def extract(self, image_s3_key: str, user_text: str) -> Dict[str, Any]:
        """
        Analyse the cover image and return signals dict:
          likely_series_start_year_range: [int, int] | None
          inferred_publisher: "Marvel Comics" | "DC Comics" | "Image Comics" | "Other" | None
          publisher_confidence: float (0.0 – 1.0)
          inferred_format: "regular" | "annual" | "facsimile" | "reprint" | "special" | None
          reasoning: str (debug-only, ignored by scoring)
        """
        ...


class WebDetectionProvider(ABC):
    """Run web image detection to gather entity strings for re-ranking."""

    @abstractmethod
    def is_available(self) -> bool:
        ...

    @abstractmethod
    def detect(self, image_s3_key: str) -> List[str]:
        """Return list of web entity description strings that matched this image."""
        ...


# ---------------------------------------------------------------------------
# Null / disabled implementations
# ---------------------------------------------------------------------------


class _NullMetadataExtractor(MetadataExtractorProvider):
    def is_available(self) -> bool:
        return False

    def extract(self, image_s3_key: str, user_text: str) -> Dict[str, Any]:
        return {}


class _NullWebDetector(WebDetectionProvider):
    def is_available(self) -> bool:
        return False

    def detect(self, image_s3_key: str) -> List[str]:
        return []


# ---------------------------------------------------------------------------
# Gemini metadata extractor
# ---------------------------------------------------------------------------

_GEMINI_API_KEY: Optional[str] = os.getenv("GOOGLE_GEMINI_API_KEY") or os.getenv(
    "GEMINI_API_KEY"
)

_GEMINI_PROMPT = """\
You are a comic book expert. Carefully examine this comic book cover image.

Return ONLY a valid JSON object — no markdown, no explanation, no code fences. \
The object must contain exactly these keys:
{
  "likely_series_start_year_range": [<start_year_int>, <end_year_int>],
  "inferred_publisher": "<Marvel Comics|DC Comics|Image Comics|Dark Horse Comics|Other|null>",
  "publisher_confidence": <float 0-1>,
  "inferred_format": "<regular|annual|facsimile|reprint|special|null>",
  "reasoning": "<one sentence, for debug only>"
}

If a value cannot be determined, use null (not a string "null").
"""


class GeminiMetadataExtractor(MetadataExtractorProvider):
    """Extracts metadata signals from a comic cover using Gemini 2.0 Flash."""

    def __init__(self, api_key: Optional[str] = None):
        self._api_key = api_key or _GEMINI_API_KEY
        self._model = None

    def _get_model(self):
        if self._model:
            return self._model
        try:
            import google.generativeai as genai  # type: ignore

            genai.configure(api_key=self._api_key)
            self._model = genai.GenerativeModel("gemini-2.0-flash-exp")
            return self._model
        except Exception as e:
            logger.warning(f"Gemini model init failed: {e}")
            return None

    def is_available(self) -> bool:
        return bool(self._api_key)

    def extract(self, image_s3_key: str, user_text: str) -> Dict[str, Any]:
        model = self._get_model()
        if not model:
            return {}
        try:
            image_bytes = _load_image_bytes(image_s3_key)
            if not image_bytes:
                return {}
            import google.generativeai as genai  # type: ignore

            image_part = {"mime_type": "image/jpeg", "data": image_bytes}
            prompt = f"{_GEMINI_PROMPT}\n\nUser query: {user_text}"
            response = model.generate_content([prompt, image_part])
            text = response.text.strip()
            # Strip accidental markdown code fences
            if text.startswith("```"):
                lines = text.split("\n")
                text = "\n".join(
                    ln for ln in lines if not ln.strip().startswith("```")
                )
            import json

            return json.loads(text)
        except Exception as e:
            logger.warning(f"Gemini extraction error for key={image_s3_key}: {e}")
            return {}


# ---------------------------------------------------------------------------
# Cloud Vision Web Detection
# ---------------------------------------------------------------------------

_GOOGLE_VISION_KEY: Optional[str] = os.getenv("GOOGLE_VISION_API_KEY") or os.getenv(
    "GOOGLE_CLOUD_API_KEY"
)


class CloudVisionWebDetector(WebDetectionProvider):
    """Web Detection via Google Cloud Vision REST API (no SDK required)."""

    def __init__(self, api_key: Optional[str] = None):
        self._api_key = api_key or _GOOGLE_VISION_KEY

    def is_available(self) -> bool:
        return bool(self._api_key)

    def detect(self, image_s3_key: str) -> List[str]:
        try:
            import base64
            import json

            import httpx

            image_bytes = _load_image_bytes(image_s3_key)
            if not image_bytes:
                return []

            b64 = base64.b64encode(image_bytes).decode()
            payload = {
                "requests": [
                    {
                        "image": {"content": b64},
                        "features": [
                            {"type": "WEB_DETECTION", "maxResults": 20}
                        ],
                    }
                ]
            }
            url = f"https://vision.googleapis.com/v1/images:annotate?key={self._api_key}"
            resp = httpx.post(url, json=payload, timeout=10.0)
            resp.raise_for_status()
            data = resp.json()
            annotation = data["responses"][0].get("webDetection", {})
            entities: List[str] = [
                e["description"]
                for e in annotation.get("webEntities", [])
                if e.get("description")
            ]
            # Also include best guess labels and pages with matching images
            for label in annotation.get("bestGuessLabels", []):
                if label.get("label"):
                    entities.append(label["label"])
            return entities
        except Exception as e:
            logger.warning(f"Cloud Vision Web Detection error for key={image_s3_key}: {e}")
            return []


# ---------------------------------------------------------------------------
# Image loading helper (S3 → local fallback)
# ---------------------------------------------------------------------------


def _load_image_bytes(s3_key: str) -> Optional[bytes]:
    """Load image bytes from S3. Falls back to local dev upload directory."""
    try:
        from .s3_client import S3_BUCKET, _get_s3_client  # type: ignore

        if S3_BUCKET:
            s3 = _get_s3_client()
            if s3:
                resp = s3.get_object(Bucket=S3_BUCKET, Key=s3_key)
                return resp["Body"].read()  # type: ignore[no-any-return]
    except Exception:
        pass

    # Local filesystem fallback (dev mode)
    local_path = os.path.join("data", "premium_uploads", s3_key)
    if os.path.isfile(local_path):
        with open(local_path, "rb") as f:
            return f.read()
    return None


# ---------------------------------------------------------------------------
# Singletons
# ---------------------------------------------------------------------------

_gemini_extractor: Optional[MetadataExtractorProvider] = None
_web_detector: Optional[WebDetectionProvider] = None


def get_gemini_extractor() -> MetadataExtractorProvider:
    global _gemini_extractor
    if _gemini_extractor is None:
        _gemini_extractor = (
            GeminiMetadataExtractor() if _GEMINI_API_KEY else _NullMetadataExtractor()
        )
    return _gemini_extractor


def get_web_detector() -> WebDetectionProvider:
    global _web_detector
    if _web_detector is None:
        _web_detector = (
            CloudVisionWebDetector() if _GOOGLE_VISION_KEY else _NullWebDetector()
        )
    return _web_detector
