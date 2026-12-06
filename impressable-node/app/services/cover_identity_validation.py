"""Clean-cover VLM identity validation for premium intake (WO-2026-07-09-D3).

OCR-read cover_date hallucinates at both 8B and 32B local VLM scale (see
dev/slab_ocr_20260709/lmstudio_ocr_raw_covers*/report.md — Batman #608 read
as three different wrong dates across runs), and printed cover titles can
differ from canonical series names. The fix here is visual, not textual:
once the pulled metadata (raw-cover OCR, slab identity, or user input) has
been used to fetch a canonical clean reference cover for the same GCD issue,
a VLM comparison between the user's front photo and that reference confirms
identity independent of any single OCR text read. On confirmation, canonical
GCD title/issue/date values become trusted and the OCR/user-submitted
originals are preserved through the D1 tracked-edit ledger
(PremiumPipelineService.record_metadata_edit).

Reuses the SlabOCRProvider seam — no new transport code. The hosted
(OpenRouter) and local (LM Studio) providers already accept an optional
`prompt` constructor arg and attach images via a `crop_paths` mapping keyed
by field name; this module reuses that mapping for a two-image labeled
comparison (`user_photo`, `clean_reference_cover`) instead of inventing a
new transport path. The identity-match verdict JSON (verdict/confidence/
matched_elements/mismatch_reasons) is not OCR-field-shaped, so this module
reads it off `SlabOCRResult.raw_payload` — a small additive passthrough
field added to the shared transport for exactly this kind of extension.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, List, Mapping, Optional

from app.core.config import settings
from app.models.premium import IdentityMatchVerdict
from app.services.ocr_response_diagnostics import exception_diagnostics, safe_exception_name
from app.services.slab_ocr import (
    LMStudioSlabOCRProvider,
    LocalStubSlabOCRProvider,
    OpenRouterGemmaSlabOCRProvider,
    SlabOCRProvider,
    SlabOCRResult,
    _setting_or_env,
)

__all__ = [
    "IDENTITY_MATCH_ELEMENTS",
    "IDENTITY_VALIDATION_PROMPT",
    "IdentityMatchVerdict",  # canonical home: app.models.premium (re-exported here)
    "get_default_identity_validation_provider",
    "identity_match_min_confidence",
    "validate_identity_against_reference",
]

logger = logging.getLogger(__name__)


IDENTITY_MATCH_ELEMENTS: tuple[str, ...] = (
    "logo_trade_dress",
    "cover_art",
    "issue_number",
    "cover_date",
    "price_box",
)

_VALID_VERDICTS = {"same_issue", "different_issue", "uncertain"}

IDENTITY_VALIDATION_PROMPT = """You are comparing two comic book cover photos to confirm whether they are the SAME issue. This is an identity check, not a condition/grading check.

Two images are attached, in order:
1. "user photo" — a photo of the comic being submitted. It may show wear, creases, stains, foxing, color shift, spine roll, or other condition defects.
2. "clean reference cover" — a canonical clean reference image for the issue this comic is claimed to be.

Wear, defects, and color shift on the user photo must NEVER count against a match. Judge identity only, using: logo/trade dress, cover art, issue number, and the cover date/price box.

If the logo, cover art, and issue number line up with the reference despite condition differences, the verdict is "same_issue". If the cover art, logo, or issue number are clearly for a different comic, the verdict is "different_issue". If framing, cropping, glare, or image quality make it impossible to tell, or the evidence is genuinely mixed, use "uncertain".

Return ONLY valid JSON:
{
  "verdict": "same_issue",
  "confidence": 0.0,
  "matched_elements": [],
  "mismatch_reasons": []
}

matched_elements is a subset of ["logo_trade_dress", "cover_art", "issue_number", "cover_date", "price_box"] — list only elements that visibly match between the two images. mismatch_reasons should be empty for "same_issue" and should give short phrases explaining what differs for "different_issue" or "uncertain"."""


# IdentityMatchVerdict (the verdict schema) lives in app.models.premium so
# the status/export response models can reference it without importing this
# service module; it is re-exported above for existing callers.


# ---------------------------------------------------------------------------
# Confidence floor
# ---------------------------------------------------------------------------

def identity_match_min_confidence() -> float:
    """Confidence floor for treating a same_issue verdict as visually confirmed.

    Env IDENTITY_MATCH_MIN_CONFIDENCE, default 0.7.
    """
    raw = os.getenv("IDENTITY_MATCH_MIN_CONFIDENCE")
    if raw is None:
        return 0.7
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 0.7


# ---------------------------------------------------------------------------
# Provider selection
# ---------------------------------------------------------------------------

def get_default_identity_validation_provider() -> SlabOCRProvider:
    """Resolve the OpenAI-compatible provider for identity-match VLM calls.

    Mirrors get_default_cover_identity_ocr_provider()'s env-driven selection
    (SLAB_OCR_PROVIDER), instantiating the hosted/local providers with the
    identity-match comparison prompt instead of an OCR prompt, so the hosted
    judge profile can back this in production exactly like slab OCR and
    raw-cover identity OCR do.
    """
    provider_name = str(_setting_or_env("SLAB_OCR_PROVIDER", "openrouter")).lower()
    if provider_name == "lmstudio":
        return LMStudioSlabOCRProvider(prompt=IDENTITY_VALIDATION_PROMPT)
    if provider_name == "openrouter" and getattr(settings, "OPENROUTER_API_KEY", None):
        return OpenRouterGemmaSlabOCRProvider(prompt=IDENTITY_VALIDATION_PROMPT)
    return LocalStubSlabOCRProvider()


# ---------------------------------------------------------------------------
# Verdict extraction
# ---------------------------------------------------------------------------

def _string_list(value: Any) -> List[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _float_confidence(value: Any, *, default: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, parsed))


def _verdict_from_result(result: SlabOCRResult) -> IdentityMatchVerdict:
    payload = result.raw_payload or {}

    verdict = str(payload.get("verdict") or "").strip().lower()
    if verdict not in _VALID_VERDICTS:
        verdict = "uncertain"

    matched_elements = [
        element
        for element in _string_list(payload.get("matched_elements"))
        if element in IDENTITY_MATCH_ELEMENTS
    ]
    mismatch_reasons = _string_list(payload.get("mismatch_reasons"))
    confidence = _float_confidence(payload.get("confidence"), default=result.confidence)

    return IdentityMatchVerdict(
        verdict=verdict,
        confidence=confidence,
        matched_elements=matched_elements,
        mismatch_reasons=mismatch_reasons,
        model=result.model,
        latency_ms=result.latency_ms,
        error=result.error,
        response_diagnostics=result.response_diagnostics,
    )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

async def validate_identity_against_reference(
    front_path: str | Path,
    reference_path: str | Path,
    identity: Optional[Mapping[str, Any]] = None,
    *,
    provider: Optional[SlabOCRProvider] = None,
) -> IdentityMatchVerdict:
    """Confirm a user's front cover photo matches a clean reference cover.

    `identity` (series_name/issue_number/etc., typically the session's
    identity dict) is accepted for future prompt context but is not
    currently interpolated into the prompt — the VLM judges purely on the
    two images per the wear-vs-identity instruction above. Never raises:
    transport failures are caught and returned on the verdict's `error`
    field with verdict="uncertain" so callers can leave identity state
    untouched rather than fail the upload.
    """
    del identity  # reserved for future prompt context; not interpolated yet
    provider = provider or get_default_identity_validation_provider()

    try:
        result = await provider.read_label_fields(
            {
                "user_photo": Path(front_path),
                "clean_reference_cover": Path(reference_path),
            }
        )
    except Exception as exc:
        logger.warning("Identity match VLM call failed: %s", safe_exception_name(exc))
        return IdentityMatchVerdict(
            verdict="uncertain",
            error=f"identity_match_error:{safe_exception_name(exc)}",
            response_diagnostics=exception_diagnostics(exc),
        )

    return _verdict_from_result(result)
