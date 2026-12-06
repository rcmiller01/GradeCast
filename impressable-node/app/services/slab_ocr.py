"""OCR providers for slab label-field crops."""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Mapping, Optional

import httpx
from PIL import Image
from pydantic import BaseModel, Field

from app.models.ocr_diagnostics import OCRResponseDiagnostics
from app.services.ocr_response_diagnostics import classify_completion, completion_text, exception_diagnostics
from app.core.config import settings
from app.harness.usage_context import (
    OpenRouterJobBudgetExceeded,
    job_api_key,
    reserve_openrouter_attempt,
    write_openrouter_usage_row,
)
from app.models.premium import SlabMetadata, SlabMetadataSource, SlabService
from app.services.slab_metadata import (
    normalize_cert_no,
    normalize_grade,
    resolve_slab_metadata,
    validate_cert_no_candidate,
)

logger = logging.getLogger(__name__)

OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"
SLAB_OCR_MODEL_DEFAULT = "google/gemma-3-27b-it"
SLAB_OCR_MAX_TOKENS = 500
SLAB_OCR_TIMEOUT_SEC = 45
LMSTUDIO_SLAB_OCR_BASE_URL_DEFAULT = "http://localhost:1234/v1"
LMSTUDIO_SLAB_OCR_MODEL_FALLBACK = "lmstudio"

_PAGE_QUALITY_PATTERNS = (
    "white pages",
    "off-white to white pages",
    "off-white pages",
    "cream to off-white pages",
    "cream pages",
    "tan pages",
    "brown pages",
)
_VARIANT_NOTE_RE = re.compile(
    r"(mark jewelers|variant|newsstand|direct edition|pedigree|signature|signed|qualified|"
    r"price variant|second print|third print)",
    re.I,
)


class SlabOCRField(BaseModel):
    """OCR text for one detected slab field crop."""

    text: str = ""
    confidence: float = Field(0.0, ge=0.0, le=1.0)


class SlabOCRResult(BaseModel):
    """Structured slab-label OCR result."""

    fields: dict[str, SlabOCRField] = Field(default_factory=dict)
    raw_lines: list[str] = Field(default_factory=list)
    confidence: float = Field(0.0, ge=0.0, le=1.0)
    model: str = "local_stub"
    latency_ms: float = 0.0
    error: Optional[str] = None
    response_diagnostics: OCRResponseDiagnostics | None = None
    raw_payload: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Full parsed JSON payload from the provider, verbatim. Callers "
            "built on this transport seam whose response shape goes beyond "
            "fields/raw_lines (e.g. cover_identity_validation's "
            "same_issue/different_issue verdict JSON) read their extra keys "
            "from here instead of the OCR-shaped fields dict."
        ),
    )


class SlabOCRProvider(ABC):
    """Reads detected slab label-field crops into structured metadata."""

    @abstractmethod
    async def read_label_fields(
        self,
        crop_paths: Mapping[str, str | Path],
    ) -> SlabOCRResult:
        """Read label fields from crop paths keyed by field name."""
        ...


class LocalStubSlabOCRProvider(SlabOCRProvider):
    """Pure-local OCR fallback.

    If a fixture JSON is supplied, returns that deterministic OCR payload.
    Otherwise it returns an empty result while preserving crop paths for audit.
    """

    def __init__(
        self,
        *,
        fixture_path: str | Path | None = None,
        result: SlabOCRResult | Mapping[str, Any] | None = None,
    ) -> None:
        self.fixture_path = Path(fixture_path) if fixture_path else None
        self.result = result

    async def read_label_fields(
        self,
        crop_paths: Mapping[str, str | Path],
    ) -> SlabOCRResult:
        if self.result is not None:
            return _coerce_ocr_result(self.result)
        if self.fixture_path and self.fixture_path.exists():
            return parse_slab_ocr_payload(json.loads(self.fixture_path.read_text()))
        return SlabOCRResult(model="local_stub")


class OpenRouterGemmaSlabOCRProvider(SlabOCRProvider):
    """Hosted slab-label OCR through OpenRouter Gemma describe model."""

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        client: Optional[httpx.AsyncClient] = None,
        prompt: Optional[str] = None,
        max_tokens: Optional[int] = None,
    ) -> None:
        self.api_key = api_key or getattr(settings, "OPENROUTER_API_KEY", None)
        self.model = model or getattr(
            settings,
            "SLAB_OCR_MODEL",
            getattr(settings, "GEMMA_DESCRIBE_MODEL", SLAB_OCR_MODEL_DEFAULT),
        )
        self._client = client
        # Defaults to the slab-label prompt; cover_identity_ocr passes its
        # raw-cover identity prompt through this seam instead.
        self.prompt = prompt if prompt is not None else _SLAB_OCR_PROMPT
        self.max_tokens = max(1, int(max_tokens or SLAB_OCR_MAX_TOKENS))

    async def read_label_fields(
        self,
        crop_paths: Mapping[str, str | Path],
    ) -> SlabOCRResult:
        if not self.api_key:
            return SlabOCRResult(model=self.model, error="openrouter_api_key_missing", response_diagnostics=OCRResponseDiagnostics(category="configuration_error"))

        t0 = time.monotonic()
        attempt_reserved = False
        usage_written = False
        response = None
        try:
            content: list[dict[str, Any]] = [{"type": "text", "text": self.prompt}]
            for field_name, crop_path in crop_paths.items():
                image_b64 = _image_path_to_base64(Path(crop_path))
                content.append({"type": "text", "text": f"Field crop: {field_name}"})
                content.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"},
                    }
                )

            client = self._client or httpx.AsyncClient(
                timeout=httpx.Timeout(SLAB_OCR_TIMEOUT_SEC, connect=10.0)
            )
            close_client = self._client is None
            try:
                await reserve_openrouter_attempt()
                attempt_reserved = True
                response = await client.post(
                    OPENROUTER_API_URL,
                    headers={
                        "Authorization": f"Bearer {job_api_key(self.api_key)}",   # the job's own key, if it has one (M2.10)
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": self.model,
                        "messages": [{"role": "user", "content": content}],
                        "max_tokens": self.max_tokens,
                        "temperature": 0.0,
                    },
                )
                response.raise_for_status()
                data = response.json()
                text = completion_text(data)
                parsed_payload = _parse_json_from_text(text) if text is not None else None
                diagnostics = classify_completion(data, text, parsed_payload, max_tokens=self.max_tokens, response_body=response.content)
                write_openrouter_usage_row(
                    model=self.model,
                    response_payload=data if isinstance(data, Mapping) else {},
                    latency_ms=(time.monotonic() - t0) * 1000,
                    error=None if diagnostics.category == "success" else diagnostics.category,
                )
                usage_written = True
            finally:
                if close_client:
                    await client.aclose()

            if diagnostics.category != "success":
                return SlabOCRResult(
                    model=self.model,
                    latency_ms=(time.monotonic() - t0) * 1000,
                    error="unparseable_json" if diagnostics.category == "malformed_json" else diagnostics.category,
                    response_diagnostics=diagnostics,
                )
            result = parse_slab_ocr_payload(parsed_payload)
            result.response_diagnostics = diagnostics
            result.model = self.model
            result.latency_ms = (time.monotonic() - t0) * 1000
            return result
        except OpenRouterJobBudgetExceeded:
            raise
        except Exception as exc:
            diagnostics = exception_diagnostics(exc, max_tokens=self.max_tokens, response=response)
            if attempt_reserved and not usage_written:
                write_openrouter_usage_row(
                    model=self.model,
                    response_payload={},
                    latency_ms=(time.monotonic() - t0) * 1000,
                    error=diagnostics.category,
                )
            logger.warning("Slab OCR failed: %s", diagnostics.category)
            return SlabOCRResult(
                model=self.model,
                latency_ms=(time.monotonic() - t0) * 1000,
                error=diagnostics.category,
                response_diagnostics=diagnostics,
            )


class LMStudioSlabOCRProvider(SlabOCRProvider):
    """Local slab-label OCR through LM Studio's OpenAI-compatible API."""

    def __init__(
        self,
        *,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        client: Optional[httpx.AsyncClient] = None,
        prompt: Optional[str] = None,
        max_tokens: Optional[int] = None,
    ) -> None:
        configured_base_url = (
            base_url
            or os.getenv("LMSTUDIO_BASE_URL")
            or getattr(settings, "LMSTUDIO_BASE_URL", None)
            or LMSTUDIO_SLAB_OCR_BASE_URL_DEFAULT
        )
        configured_model = (
            model
            or os.getenv("SLAB_OCR_LMSTUDIO_MODEL")
            or getattr(settings, "SLAB_OCR_LMSTUDIO_MODEL", None)
        )
        self.base_url = _normalize_lmstudio_base_url(str(configured_base_url))
        self.model = str(configured_model).strip() if configured_model else None
        self._resolved_model: Optional[str] = self.model
        self._client = client
        # Defaults to the slab-label prompt; cover_identity_ocr passes its
        # raw-cover identity prompt through this seam instead.
        self.prompt = prompt if prompt is not None else _SLAB_OCR_PROMPT
        self.max_tokens = max(1, int(max_tokens or SLAB_OCR_MAX_TOKENS))

    async def read_label_fields(
        self,
        crop_paths: Mapping[str, str | Path],
    ) -> SlabOCRResult:
        t0 = time.monotonic()
        client = self._client or httpx.AsyncClient(
            timeout=httpx.Timeout(SLAB_OCR_TIMEOUT_SEC, connect=5.0)
        )
        close_client = self._client is None
        model_for_error = self._resolved_model or self.model or LMSTUDIO_SLAB_OCR_MODEL_FALLBACK
        response = None

        try:
            model_id, model_error = await self._resolve_model_id(client)
            if model_error or not model_id:
                return SlabOCRResult(
                    model=model_for_error,
                    latency_ms=(time.monotonic() - t0) * 1000,
                    error=model_error or "lmstudio_model_unresolved",
                    response_diagnostics=OCRResponseDiagnostics(category="transport_error" if model_error and model_error.startswith("lmstudio_unreachable:") else "provider_error" if model_error and model_error.startswith("lmstudio_http_error:") else "configuration_error"),
                )
            model_for_error = model_id

            content: list[dict[str, Any]] = [
                {"type": "text", "text": self.prompt},
            ]
            for field_name, crop_path in crop_paths.items():
                image_b64 = _image_path_to_base64(Path(crop_path))
                content.append({"type": "text", "text": f"Field crop: {field_name}"})
                content.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"},
                    }
                )

            response = await client.post(
                _lmstudio_api_url(self.base_url, "chat/completions"),
                json={
                    "model": model_id,
                    "messages": [{"role": "user", "content": content}],
                    "max_tokens": self.max_tokens,
                    "temperature": 0.0,
                },
            )
            response.raise_for_status()
            data = response.json()
            text = completion_text(data)
            parsed_payload = _parse_json_from_text(text) if text is not None else None
            diagnostics = classify_completion(data, text, parsed_payload, max_tokens=self.max_tokens, response_body=response.content)
            if diagnostics.category != "success":
                return SlabOCRResult(
                    model=model_id,
                    latency_ms=(time.monotonic() - t0) * 1000,
                    error="unparseable_json" if diagnostics.category == "malformed_json" else diagnostics.category,
                    response_diagnostics=diagnostics,
                )
            result = parse_slab_ocr_payload(parsed_payload)
            result.response_diagnostics = diagnostics
            result.model = model_id
            result.latency_ms = (time.monotonic() - t0) * 1000
            return result
        except httpx.HTTPStatusError as exc:
            logger.warning("LM Studio slab OCR HTTP status: %s", exc.response.status_code)
            return SlabOCRResult(
                model=model_for_error,
                latency_ms=(time.monotonic() - t0) * 1000,
                error=f"lmstudio_http_error:{exc.response.status_code}",
                response_diagnostics=exception_diagnostics(exc, max_tokens=self.max_tokens),
            )
        except httpx.RequestError as exc:
            logger.warning("LM Studio slab OCR request failed: %s", exception_diagnostics(exc).category)
            return SlabOCRResult(
                model=model_for_error,
                latency_ms=(time.monotonic() - t0) * 1000,
                error=f"lmstudio_unreachable:{exception_diagnostics(exc).category}",
                response_diagnostics=exception_diagnostics(exc, max_tokens=self.max_tokens),
            )
        except Exception as exc:
            logger.warning("LM Studio slab OCR failed: %s", exception_diagnostics(exc).category)
            return SlabOCRResult(
                model=model_for_error,
                latency_ms=(time.monotonic() - t0) * 1000,
                error=f"lmstudio_error:{exception_diagnostics(exc).category}",
                response_diagnostics=exception_diagnostics(exc, max_tokens=self.max_tokens, response=response),
            )
        finally:
            if close_client:
                await client.aclose()

    async def preflight(self) -> tuple[Optional[str], Optional[str]]:
        """Verify LM Studio is reachable and return the model id to use."""
        client = self._client or httpx.AsyncClient(
            timeout=httpx.Timeout(SLAB_OCR_TIMEOUT_SEC, connect=5.0)
        )
        close_client = self._client is None
        try:
            loaded_model_ids, error = await self._list_loaded_model_ids(client)
            if error:
                return None, error
            if self.model:
                return self.model, None
            model_id = _select_lmstudio_model_id(loaded_model_ids)
            if not model_id:
                return None, "lmstudio_no_models_loaded"
            self._resolved_model = model_id
            return model_id, None
        finally:
            if close_client:
                await client.aclose()

    async def _resolve_model_id(
        self,
        client: httpx.AsyncClient,
    ) -> tuple[Optional[str], Optional[str]]:
        if self._resolved_model:
            return self._resolved_model, None

        loaded_model_ids, error = await self._list_loaded_model_ids(client)
        if error:
            return None, error

        model_id = _select_lmstudio_model_id(loaded_model_ids)
        if not model_id:
            return None, "lmstudio_no_models_loaded"
        self._resolved_model = model_id
        return model_id, None

    async def _list_loaded_model_ids(
        self,
        client: httpx.AsyncClient,
    ) -> tuple[list[str], Optional[str]]:
        try:
            response = await client.get(_lmstudio_api_url(self.base_url, "models"))
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as exc:
            return [], f"lmstudio_http_error:{exc.response.status_code}"
        except httpx.RequestError as exc:
            return [], f"lmstudio_unreachable:{exception_diagnostics(exc).category}"
        except Exception as exc:
            return [], f"lmstudio_models_error:{exception_diagnostics(exc).category}"

        model_ids = _lmstudio_model_ids(data)
        return model_ids, None


def parse_slab_ocr_payload(payload: Mapping[str, Any]) -> SlabOCRResult:
    fields: dict[str, SlabOCRField] = {}
    for name, value in dict(payload.get("fields") or {}).items():
        if isinstance(value, Mapping):
            text = str(value.get("text") or "")
            confidence = _float_confidence(value.get("confidence"), default=0.0)
        else:
            text = str(value or "")
            confidence = 0.0
        fields[str(name)] = SlabOCRField(text=text, confidence=confidence)

    for name in ("cert_no", "grade", "page_quality", "restoration", "variant_notes"):
        if name in fields or name not in payload:
            continue
        value = payload.get(name)
        if isinstance(value, Mapping):
            text = str(value.get("text") or "")
            confidence = _float_confidence(value.get("confidence"), default=0.0)
        elif isinstance(value, list):
            text = "; ".join(str(item).strip() for item in value if str(item).strip())
            confidence = 0.0
        else:
            text = str(value or "")
            confidence = 0.0
        fields[name] = SlabOCRField(text=text, confidence=confidence)

    raw_lines = [str(line).strip() for line in payload.get("raw_lines") or [] if str(line).strip()]
    if not raw_lines:
        raw_lines = [field.text.strip() for field in fields.values() if field.text.strip()]

    return SlabOCRResult(
        fields=fields,
        raw_lines=raw_lines,
        confidence=_float_confidence(payload.get("confidence"), default=_mean_confidence(fields)),
        model=str(payload.get("model") or "local_stub"),
        latency_ms=float(payload.get("latency_ms") or 0.0),
        error=payload.get("error"),
        raw_payload=dict(payload),
    )


def slab_metadata_from_ocr(
    result: SlabOCRResult,
    *,
    crop_paths: Mapping[str, str | Path] | None = None,
) -> Optional[SlabMetadata]:
    """Convert structured OCR output into authoritative slab metadata."""
    crop_map = {
        str(key): str(value)
        for key, value in (crop_paths or {}).items()
        if value
    }
    raw_lines = list(result.raw_lines)
    text_blob = "\n".join(raw_lines)
    fields = {key: value.text for key, value in result.fields.items()}
    cert_no, rejected_cert_candidates = _resolve_cert_no(fields, text_blob)

    metadata = resolve_slab_metadata(
        label_ocr={
            "is_slabbed": True,
            "slab_service": _infer_service(text_blob, fields, crop_map),
            "cert_no": cert_no,
            "label_grade": fields.get("grade") or _extract_grade(text_blob),
            "label_page_quality": _extract_page_quality(fields, text_blob),
            "label_restoration": fields.get("restoration") or _extract_restoration(text_blob),
            "label_variant_notes": _extract_variant_notes(raw_lines),
            "label_raw_lines": raw_lines,
            "label_confidence": result.confidence,
            "label_crop_paths": crop_map,
        },
        filename=None,
        user=None,
    )
    if metadata:
        metadata.metadata_source = SlabMetadataSource.LABEL_OCR
        metadata.rejected_cert_candidates = rejected_cert_candidates
    return metadata


def _resolve_cert_no(
    fields: Mapping[str, str],
    text_blob: str,
) -> tuple[Optional[str], list[str]]:
    """Validate the OCR cert_no candidate(s) for plausibility (WO-2026-07-10-G).

    Slab label OCR is authoritative in this system, so a wrong cert is
    worse than a missing one: a candidate must clear
    validate_cert_no_candidate's minimum-digit-count check before being
    accepted. Tries the model's structured cert_no field first, then the
    free-text _extract_cert_no fallback; anything rejected along the way
    is recorded for the SlabMetadata.rejected_cert_candidates audit trail
    instead of silently becoming (or falling back to) a fabricated cert.
    A missing cert must surface as missing -- never backfilled from issue
    text.
    """
    rejected: list[str] = []
    cert_no, rejected_candidate = validate_cert_no_candidate(fields.get("cert_no"))
    if rejected_candidate:
        rejected.append(rejected_candidate)
    if cert_no:
        return cert_no, rejected

    cert_no, rejected_candidate = validate_cert_no_candidate(_extract_cert_no(text_blob))
    if rejected_candidate:
        rejected.append(rejected_candidate)
    return cert_no, rejected


def get_default_slab_ocr_provider() -> SlabOCRProvider:
    provider = str(_setting_or_env("SLAB_OCR_PROVIDER", "openrouter")).lower()
    if provider == "lmstudio":
        return LMStudioSlabOCRProvider()
    if provider == "openrouter" and getattr(settings, "OPENROUTER_API_KEY", None):
        return OpenRouterGemmaSlabOCRProvider()
    return LocalStubSlabOCRProvider()


def _coerce_ocr_result(value: SlabOCRResult | Mapping[str, Any]) -> SlabOCRResult:
    if isinstance(value, SlabOCRResult):
        return value
    return parse_slab_ocr_payload(value)


def _image_path_to_base64(path: Path) -> str:
    with Image.open(path) as image:
        image = image.convert("RGB")
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=88)
    return base64.b64encode(buffer.getvalue()).decode("utf-8")


def _parse_json_from_text(text: str) -> Optional[dict[str, Any]]:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", text, flags=re.S)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            return None
    return None


def _chat_completion_message_text(data: Mapping[str, Any]) -> str:
    content = data["choices"][0]["message"]["content"]
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, Mapping):
                value = item.get("text")
                if value is not None:
                    parts.append(str(value))
            elif item is not None:
                parts.append(str(item))
        return "\n".join(parts)
    return str(content or "")


def _setting_or_env(name: str, default: Any = None) -> Any:
    value = os.getenv(name)
    if value is not None:
        return value
    return getattr(settings, name, default)


def _normalize_lmstudio_base_url(base_url: str) -> str:
    normalized = base_url.rstrip("/")
    if not normalized:
        return LMSTUDIO_SLAB_OCR_BASE_URL_DEFAULT
    return normalized


def _lmstudio_api_url(base_url: str, path: str) -> str:
    normalized_path = path.strip("/")
    if base_url.rstrip("/").endswith("/v1"):
        return f"{base_url.rstrip('/')}/{normalized_path}"
    return f"{base_url.rstrip('/')}/v1/{normalized_path}"


def _lmstudio_model_ids(data: Any) -> list[str]:
    if isinstance(data, Mapping):
        raw_models = data.get("data") or data.get("models") or []
    elif isinstance(data, list):
        raw_models = data
    else:
        raw_models = []

    model_ids: list[str] = []
    for item in raw_models:
        if isinstance(item, Mapping):
            model_id = item.get("id") or item.get("name") or item.get("model")
        else:
            model_id = item
        if model_id:
            model_ids.append(str(model_id))
    return model_ids


def _select_lmstudio_model_id(model_ids: list[str]) -> Optional[str]:
    for model_id in model_ids:
        if "qwen3-vl" in model_id.lower():
            return model_id
    return model_ids[0] if model_ids else None


def _extract_cert_no(text: str) -> Optional[str]:
    match = re.search(r"(?:cert(?:ification)?(?: no\\.)?|cert #|#)\s*(\d[\d\s-]{6,})", text, re.I)
    return normalize_cert_no(match.group(1)) if match else None


def _extract_grade(text: str) -> Optional[str]:
    for pattern in (
        r"(?:grade|cgc|cbcs|pgx)\s*(10(?:\.0)?|[0-9](?:\.[0-9])?)",
        r"(?m)^\s*(10(?:\.0)?|[0-9]\.[0-9])\s*$",
    ):
        match = re.search(pattern, text, re.I)
        if match:
            return normalize_grade(match.group(1))
    return None


def _extract_page_quality(fields: Mapping[str, str], text: str) -> Optional[str]:
    explicit = fields.get("page_quality")
    if explicit:
        return explicit.strip()
    lower = text.lower()
    for phrase in _PAGE_QUALITY_PATTERNS:
        if phrase in lower:
            return phrase.replace(" pages", "")
    return None


def _extract_restoration(text: str) -> Optional[str]:
    lower = text.lower()
    if "restored" in lower or "restoration" in lower:
        return "restored"
    if "conserved" in lower:
        return "conserved"
    return None


def _extract_variant_notes(raw_lines: list[str]) -> list[str]:
    notes = []
    for line in raw_lines:
        if _VARIANT_NOTE_RE.search(line):
            notes.append(line)
    return notes


def _infer_service(
    text: str,
    fields: Mapping[str, str],
    crop_paths: Mapping[str, str],
) -> Optional[str]:
    # Slab service is primarily a detector signal. OCR may infer it only from
    # visible text, never from crop filenames, because mixed service detections
    # should be resolved by top confidence in the detector lane.
    haystack = " ".join([text, " ".join(fields.values())])
    lower = haystack.lower()
    for service in SlabService:
        if service.value in lower:
            return service.value
    return None


def _float_confidence(value: Any, *, default: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, parsed))


def _mean_confidence(fields: Mapping[str, SlabOCRField]) -> float:
    values = [field.confidence for field in fields.values() if field.confidence > 0]
    if not values:
        return 0.0
    return sum(values) / len(values)


_SLAB_OCR_PROMPT = """You are reading CGC/CBCS/PGX comic slab label crops.

Return ONLY valid JSON:
{
  "fields": {
    "cert_no": {"text": "", "confidence": 0.0},
    "grade": {"text": "", "confidence": 0.0},
    "page_quality": {"text": "", "confidence": 0.0},
    "restoration": {"text": "", "confidence": 0.0},
    "variant_notes": {"text": "", "confidence": 0.0}
  },
  "raw_lines": [],
  "confidence": 0.0
}

Preserve raw label text lines exactly enough to capture variant and specialty notes such as Mark Jewelers, pedigree, signature, qualified, or price variant. Use empty strings when a field is not visible."""
