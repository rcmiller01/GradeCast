"""Raw-cover OCR identity-evidence stage for premium intake.

Feature-gated off (INTAKE_IDENTITY_OCR_ENABLED). After the format-neutral
intake router confirms a raw book, this dedicated call reads whatever text is
visible on the front cover — series title, issue number, publisher, cover
date/price, variant notes — as identity EVIDENCE, never ground truth. This
promotes the validated experiment at
scripts/experiments/dry_test_lmstudio_ocr_raw_covers.py into a service:
title-band crop (top ~30%) is the reliable primary read; full-cover is the
fallback for busy cover art. See
dev/slab_ocr_20260709/lmstudio_ocr_raw_covers*/report.md for the smoke
results this promotes, including known failure modes normalized here:
cover_date hallucinates (low-trust), issue numbers sometimes land in the
cover_date field instead of issue_number, and word-number issue values
("Number Sixteen") appear instead of digits.

Reuses the SlabOCRProvider seam — no new transport code. The hosted
(OpenRouter) and local (LM Studio) providers accept an optional `prompt`
constructor arg (defaulting to the slab-label prompt), so this module simply
instantiates the same providers get_default_slab_ocr_provider() would pick
with the raw-cover identity prompt swapped in. The local stub stays as-is
(fixture-driven).
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from PIL import Image, ImageOps

from app.core.config import settings
from app.models.premium import (
    CoverIdentityBarcodeEvidence,
    CoverIdentityEvidence,
    CoverIdentityOCRRegion,
    IdentityFieldProvenance,
)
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
    "RAW_COVER_OCR_PROMPT",
    "OCR_GROUNDED_RAW_COVER_PROMPT",
    "CoverIdentityEvidence",  # canonical home: app.models.premium (re-exported here)
    "build_ocr_grounded_prompt",
    "extract_cover_identity",
    "get_default_cover_identity_ocr_provider",
    "intake_identity_ocr_enabled",
    "intake_identity_ocr_fusion_enabled",
    "normalize_issue_number",
    "rescue_issue_number_from_cover_date",
    "separate_cover_price_from_issue",
    "strip_issue_prefix",
    "word_number_to_digits",
]

logger = logging.getLogger(__name__)

# Raw-cover fusion returns six fields, per-field provenance and visible text.
# The shared 500-token slab-label budget truncates valid identity responses.
# Keep this bounded and separate from the slab/quick-grade provider default.
RAW_COVER_OCR_MAX_TOKENS = 2048


RAW_COVER_OCR_PROMPT = """You are reading a raw comic book cover image for identity evidence.

You receive the full front cover for publication context plus an enlarged top
title band for legibility. Extract only text that is visible in those images.
Do not infer from filename, market knowledge, character names, or lookup
memory. A featured character, story title, cover blurb, or advertisement is not
the series title. Prefer the publication masthead/trade dress; for example, a
Superman feature on ACTION COMICS has series_title "Action Comics". Leave a
field blank when the visible evidence is ambiguous.

Return ONLY valid JSON:
{
  "fields": {
    "series_title": {"text": "", "confidence": 0.0},
    "issue_number": {"text": "", "confidence": 0.0},
    "publisher": {"text": "", "confidence": 0.0},
    "cover_date": {"text": "", "confidence": 0.0},
    "cover_price": {"text": "", "confidence": 0.0},
    "variant_notes": {"text": "", "confidence": 0.0}
  },
  "raw_lines": [],
  "confidence": 0.0
}

Use series_title for the comic title masthead, issue_number for the visible
issue number such as "#300" or "No. 16", publisher for the publisher logo or
imprint, cover_date for visible month/year or publication date, cover_price for
the visible cover price, and variant_notes only for visible edition/variant text
such as newsstand, direct edition, Whitman, variant cover, second print, or
special price text. Preserve raw text lines exactly enough for later audit."""


OCR_GROUNDED_RAW_COVER_PROMPT = """You are structuring identity evidence for a raw comic book cover.

Classic OCR regions and any deterministic UPC/EAN decode are provided below,
alongside the full front cover and enlarged title band. Treat OCR as evidence,
not ground truth. Normalize and disambiguate the OCR using image layout. Use
the image itself only for fields the OCR cannot read, especially a stylized
masthead. Do not use filename knowledge, catalog memory, or character names.
A featured character, story title, cover blurb, or advertisement is not the
series title. Leave ambiguous fields blank.

Every non-empty field MUST include one provenance value:
- ocr_exact: the returned text appears verbatim in the supplied OCR regions.
- ocr_normalized: only case, punctuation, spacing, or a word-number issue value
  was normalized from supplied OCR text (for example Number Sixteen -> 16).
- visual_only: the value was read from the image but is not supported by OCR.

Never mark a field ocr_exact or ocr_normalized unless the supplied OCR payload
supports it. In particular, do not invent a cover date from an issue number.

Return ONLY valid JSON:
{
  "fields": {
    "series_title": {"text": "", "confidence": 0.0, "provenance": "visual_only"},
    "issue_number": {"text": "", "confidence": 0.0, "provenance": "visual_only"},
    "publisher": {"text": "", "confidence": 0.0, "provenance": "visual_only"},
    "cover_date": {"text": "", "confidence": 0.0, "provenance": "visual_only"},
    "cover_price": {"text": "", "confidence": 0.0, "provenance": "visual_only"},
    "variant_notes": {"text": "", "confidence": 0.0, "provenance": "visual_only"}
  },
  "raw_lines": [],
  "confidence": 0.0
}

Use series_title for the publication masthead, issue_number for the visible
issue number, publisher for the publisher logo/imprint, cover_date only for a
visible publication month/year/date, cover_price for visible cover price, and
variant_notes only for visible edition/variant text.
"""


# CoverIdentityEvidence (the evidence schema) lives in app.models.premium so
# the status/export response models can reference it without importing this
# service module; it is re-exported above for existing callers.


# ---------------------------------------------------------------------------
# Normalization helpers (unit-tested)
# ---------------------------------------------------------------------------

_ISSUE_PREFIX_RE = re.compile(r"^\s*(?:issue|number|no)\.?\s*#?\s*", re.I)
_LEADING_HASH_RE = re.compile(r"^\s*#\s*")
_COVER_DATE_ISSUE_RE = re.compile(r"(?:no\.?|number|#)\s*([0-9]+[a-zA-Z]?)\b", re.I)

_ONES_WORDS = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
}
_TENS_WORDS = {
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}


def strip_issue_prefix(text: str) -> str:
    """Strip leading issue/no./number/# prefixes from an issue-number value."""
    if not text:
        return ""
    stripped = _LEADING_HASH_RE.sub("", text)
    stripped = _ISSUE_PREFIX_RE.sub("", stripped)
    stripped = _LEADING_HASH_RE.sub("", stripped)
    return stripped.strip()


def _words_to_int(text: str) -> Optional[int]:
    tokens = [token for token in re.split(r"[\s-]+", text.strip().lower()) if token]
    tokens = [token for token in tokens if token != "and"]
    if not tokens:
        return None

    total = 0
    matched_any = False
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token in _TENS_WORDS:
            total += _TENS_WORDS[token]
            matched_any = True
            i += 1
            if i < len(tokens) and _ONES_WORDS.get(tokens[i], 10) < 10:
                total += _ONES_WORDS[tokens[i]]
                i += 1
        elif token in _ONES_WORDS:
            total += _ONES_WORDS[token]
            matched_any = True
            i += 1
        else:
            return None
    return total if matched_any else None


def word_number_to_digits(text: str) -> Optional[str]:
    """Convert a word-number phrase ("Number Sixteen", "Twenty-One") to digits.

    Returns None when the (prefix-stripped) text isn't a recognizable
    word-number, covering at least one..twenty plus tens compounds
    (twenty-one .. ninety-nine).
    """
    if not text:
        return None
    cleaned = strip_issue_prefix(text)
    if not cleaned:
        return None
    value = _words_to_int(cleaned)
    if value is None:
        return None
    return str(value)


def normalize_issue_number(text: str) -> str:
    """Normalize an OCR'd issue_number value.

    Strips issue/no./number/# prefixes and converts word-numbers
    ("Number Sixteen" -> "16") to digits. Numeric values (including variant
    suffixes such as "300N") are left unchanged apart from prefix stripping.
    """
    if not text:
        return ""
    stripped = strip_issue_prefix(text)
    if not stripped:
        return ""
    digits = word_number_to_digits(stripped)
    if digits is not None:
        return digits
    return stripped


def rescue_issue_number_from_cover_date(cover_date: str) -> Optional[str]:
    """Recover an issue number that landed in the cover_date field.

    Issue numbers sometimes get OCR'd into cover_date instead of
    issue_number (e.g. "NO. 300" or "#233" alongside/instead of a date).
    Returns None when no such token is present.
    """
    if not cover_date:
        return None
    match = _COVER_DATE_ISSUE_RE.search(cover_date)
    if not match:
        return None
    return match.group(1)


_CENTS_PRICE_RE = re.compile(r"^\s*(\d{1,3})\s*(?:\u00a2|c|cents?)\s*$", re.I)
_LINE_TEXT_RE = re.compile(r"""^\{'text':\s*'(.*?)'""")


def ocr_line_text(line: str) -> str:
    """The text of one raw OCR line; some providers record the line as a printed dict."""
    match = _LINE_TEXT_RE.match(line or "")
    return match.group(1) if match else (line or "")


def separate_cover_price_from_issue(issue_number: str, cover_price: str, issue_tokens: Sequence[str]) -> str:
    """Keep a cents cover price out of the issue number.

    Silver and Bronze Age corner boxes print the price above the issue number ("12\u00a2" over "72"). OCR loses
    the cent sign, so both read as bare numbers and the price gets taken for the issue ("12"), or glued to it
    ("1270", "12-62"). Given the price read separately and the numbers OCR read as issue text: when exactly one
    distinct number other than the price was read, the issue is that number. A real issue equal to the price
    (#12 at 12 cents reads only 12) or one that only starts with it (#120, with no separate "0" read) is left
    alone, as is anything ambiguous.
    """
    issue = (issue_number or "").strip()
    match = _CENTS_PRICE_RE.match(cover_price or "")
    if not issue or not match:
        return issue_number
    price = match.group(1)
    numbers = [token for token in (normalize_issue_number(t).strip() for t in issue_tokens) if token.isdigit()]
    if price not in numbers:
        return issue_number
    # Distinct numbers only: the full cover and the title band are read separately, so each appears twice. A token
    # that merges price and issue ("1270" beside "12" and "70") is not a reading of its own.
    candidates = {n for n in numbers if n != price
                  and not (n.startswith(price) and len(n) > len(price) and n[len(price):] in numbers)}
    if issue == price:
        return candidates.pop() if len(candidates) == 1 else issue_number
    glued = re.fullmatch(rf"{re.escape(price)}\s*[-\u2013/ ]?\s*(\d+)", issue)
    if glued and glued.group(1) in candidates:
        return glued.group(1)
    return issue_number


# ---------------------------------------------------------------------------
# Provider selection
# ---------------------------------------------------------------------------

def get_default_cover_identity_ocr_provider(
    *, prompt: Optional[str] = None
) -> SlabOCRProvider:
    """Resolve the OCR provider for raw-cover identity reads.

    Mirrors get_default_slab_ocr_provider()'s env-driven selection
    (SLAB_OCR_PROVIDER), but instantiates the hosted/local providers with
    the raw-cover identity prompt instead of their default slab-label
    prompt. The local stub is fixture-driven and needs no prompt.
    """
    provider_name = str(_setting_or_env("SLAB_OCR_PROVIDER", "openrouter")).lower()
    raw_ocr_model = os.getenv("INTAKE_RAW_OCR_MODEL") or None
    resolved_prompt = RAW_COVER_OCR_PROMPT if prompt is None else prompt
    if provider_name == "lmstudio":
        return LMStudioSlabOCRProvider(
            model=raw_ocr_model,
            prompt=resolved_prompt,
            max_tokens=RAW_COVER_OCR_MAX_TOKENS,
        )
    if provider_name == "openrouter" and getattr(settings, "OPENROUTER_API_KEY", None):
        return OpenRouterGemmaSlabOCRProvider(
            model=(
                raw_ocr_model
                or getattr(settings, "VLM_DESCRIBE_MODEL", None)
                or getattr(settings, "SLAB_OCR_MODEL", None)
            ),
            prompt=resolved_prompt,
            max_tokens=RAW_COVER_OCR_MAX_TOKENS,
        )
    return LocalStubSlabOCRProvider()


# ---------------------------------------------------------------------------
# Feature flag
# ---------------------------------------------------------------------------

def intake_identity_ocr_enabled() -> bool:
    return os.getenv("INTAKE_IDENTITY_OCR_ENABLED", "0").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def intake_identity_ocr_fusion_enabled() -> bool:
    """Return the default-on OCR-grounded fusion gate.

    The parent ``INTAKE_IDENTITY_OCR_ENABLED`` gate still controls whether the
    raw-cover identity stage runs at all. This independent switch remains as a
    fast rollback to the pre-fusion VLM-only behavior.
    """
    return os.getenv("INTAKE_IDENTITY_OCR_FUSION_ENABLED", "1").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


# ---------------------------------------------------------------------------
# Crop + extraction
# ---------------------------------------------------------------------------

def _title_band_crop(image_path: Path, *, band_ratio: float = 0.30) -> Path:
    """Crop the top band of a front cover (title/masthead area).

    Promoted from the raw-cover OCR experiment: the title-band crop is the
    reliable primary read; full-cover is the fallback for busy art.
    """
    with Image.open(image_path) as src:
        image = ImageOps.exif_transpose(src).convert("RGB")
        width, height = image.size
        band_height = max(1, int(round(height * band_ratio)))
        crop = image.crop((0, 0, width, band_height))
        crop_path = image_path.parent / f"{image_path.stem}__title_band.jpg"
        crop.save(crop_path, "JPEG", quality=95)
    return crop_path


def _field_text(result: SlabOCRResult, name: str) -> str:
    field = result.fields.get(name)
    return field.text.strip() if field else ""


def _normalized_evidence_text(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.casefold())


def _requested_provenance(result: SlabOCRResult, name: str) -> str:
    fields = result.raw_payload.get("fields") if isinstance(result.raw_payload, Mapping) else None
    value = fields.get(name) if isinstance(fields, Mapping) else None
    if not isinstance(value, Mapping):
        return IdentityFieldProvenance.VISUAL_ONLY.value
    provenance = str(value.get("provenance") or "").strip().lower()
    if provenance not in {item.value for item in IdentityFieldProvenance}:
        return IdentityFieldProvenance.VISUAL_ONLY.value
    return provenance


def _verified_provenance(
    *,
    value: str,
    requested: str,
    ocr_texts: list[str],
    field_name: str,
) -> IdentityFieldProvenance:
    """Conservatively validate VLM provenance against the classic OCR text."""
    if not value or requested == IdentityFieldProvenance.VISUAL_ONLY.value:
        return IdentityFieldProvenance.VISUAL_ONLY

    exact_value = " ".join(value.casefold().split())
    exact_lines = [" ".join(text.casefold().split()) for text in ocr_texts if text]
    exact_blob = " ".join(exact_lines)
    if field_name == "issue_number":
        expected_issue = normalize_issue_number(value).casefold()
        exact_supported = any(exact_value == line for line in exact_lines)
        normalized_supported = bool(expected_issue) and any(
            normalize_issue_number(text).casefold() == expected_issue
            for text in ocr_texts
            if normalize_issue_number(text)
        )
        if exact_supported:
            return (
                IdentityFieldProvenance.OCR_EXACT
                if requested == IdentityFieldProvenance.OCR_EXACT.value
                else IdentityFieldProvenance.OCR_NORMALIZED
            )
        if normalized_supported:
            return IdentityFieldProvenance.OCR_NORMALIZED
        return IdentityFieldProvenance.VISUAL_ONLY

    exact_supported = any(exact_value == line for line in exact_lines) or (
        bool(exact_value)
        and re.search(rf"(?<!\w){re.escape(exact_value)}(?!\w)", exact_blob) is not None
    )
    if exact_supported:
        return (
            IdentityFieldProvenance.OCR_EXACT
            if requested == IdentityFieldProvenance.OCR_EXACT.value
            else IdentityFieldProvenance.OCR_NORMALIZED
        )

    normalized_value = _normalized_evidence_text(value)
    normalized_blob = _normalized_evidence_text(" ".join(ocr_texts))
    if normalized_value.isdigit():
        normalized_supported = any(
            _normalized_evidence_text(text) == normalized_value for text in ocr_texts
        )
    else:
        normalized_supported = bool(normalized_value) and normalized_value in normalized_blob
    if normalized_supported:
        return IdentityFieldProvenance.OCR_NORMALIZED
    return IdentityFieldProvenance.VISUAL_ONLY


def _local_ocr_prompt_payload(local_run: Any) -> dict[str, Any]:
    regions = []
    for region in local_run.result.regions:
        box = region.normalized_bounding_box
        if box is None:
            continue
        regions.append(
            {
                "text": region.text,
                "normalized_bbox": [
                    round(box.x, 6),
                    round(box.y, 6),
                    round(box.width, 6),
                    round(box.height, 6),
                ],
                "confidence": round(region.confidence, 6),
                "source_pass": region.source_pass,
                "region_type": region.type,
            }
        )
    barcode = None
    if local_run.barcode is not None:
        barcode = {
            "symbology": local_run.barcode.symbology,
            "digits": local_run.barcode.digits,
            "source_crop": local_run.barcode.source_crop,
        }
    return {
        "ocr_engine": local_run.engine_identity,
        "regions": regions,
        "barcode": barcode,
    }


def build_ocr_grounded_prompt(local_run: Any) -> str:
    payload = json.dumps(
        _local_ocr_prompt_payload(local_run), ensure_ascii=False, sort_keys=True
    )
    return f"{OCR_GROUNDED_RAW_COVER_PROMPT}\nClassic OCR evidence JSON:\n{payload}"


def _evidence_from_result(
    result: SlabOCRResult,
    *,
    mode_used: str,
    local_run: Any = None,
) -> CoverIdentityEvidence:
    series_title = _field_text(result, "series_title")
    issue_number = _field_text(result, "issue_number")
    publisher = _field_text(result, "publisher")
    cover_date = _field_text(result, "cover_date")
    cover_price = _field_text(result, "cover_price")
    variant_notes = _field_text(result, "variant_notes")

    if not issue_number and cover_date:
        rescued = rescue_issue_number_from_cover_date(cover_date)
        if rescued:
            issue_number = rescued
    if issue_number:
        issue_number = normalize_issue_number(issue_number)
        if local_run is not None:
            issue_tokens = [region.text for region in local_run.result.regions if region.type == "issue"]
        else:
            issue_tokens = [ocr_line_text(line) for line in result.raw_lines]
        issue_number = separate_cover_price_from_issue(issue_number, cover_price, issue_tokens)

    field_confidence = {
        name: field.confidence for name, field in result.fields.items() if field.confidence
    }

    evidence_kwargs: dict[str, Any] = {}
    if local_run is not None:
        ocr_texts = [region.text for region in local_run.result.regions]
        values = {
            "series_title": series_title,
            "issue_number": issue_number,
            "publisher": publisher,
            "cover_date": cover_date,
            "cover_price": cover_price,
            "variant_notes": variant_notes,
        }
        provenance = {
            name: _verified_provenance(
                value=value,
                requested=_requested_provenance(result, name),
                ocr_texts=ocr_texts,
                field_name=name,
            )
            for name, value in values.items()
            if value
        }
        low_trust = [
            name
            for name, field_provenance in provenance.items()
            if field_provenance == IdentityFieldProvenance.VISUAL_ONLY
        ]
        ocr_regions = []
        for region in local_run.result.regions:
            box = region.normalized_bounding_box
            if box is None:
                continue
            ocr_regions.append(
                CoverIdentityOCRRegion(
                    text=region.text,
                    normalized_bbox=(box.x, box.y, box.width, box.height),
                    confidence=region.confidence,
                    region_type=region.type,
                    source_pass=region.source_pass,
                )
            )
        barcode = None
        if local_run.barcode is not None:
            barcode = CoverIdentityBarcodeEvidence(
                symbology=local_run.barcode.symbology,
                digits=local_run.barcode.digits,
                source_crop=local_run.barcode.source_crop,
            )
        evidence_kwargs.update(
            field_provenance=provenance,
            low_trust_fields=low_trust,
            ocr_engine=local_run.engine_identity,
            ocr_regions=ocr_regions,
            ocr_latency_ms=local_run.latency_ms,
            barcode=barcode,
        )

    return CoverIdentityEvidence(
        series_title=series_title,
        issue_number=issue_number,
        publisher=publisher,
        cover_date=cover_date,
        cover_price=cover_price,
        variant_notes=variant_notes,
        raw_lines=list(result.raw_lines),
        field_confidence=field_confidence,
        mode_used=mode_used,
        error=result.error,
        response_diagnostics=result.response_diagnostics,
        **evidence_kwargs,
    )


async def extract_cover_identity(
    front_path: str | Path,
    *,
    provider: Optional[SlabOCRProvider] = None,
    local_provider: Any = None,
) -> CoverIdentityEvidence:
    """Read comic identity evidence off a raw (non-slabbed) front cover.

    Sends the full cover and title-band detail together in one dedicated VLM
    call. The full image supplies publication context while the enlarged band
    keeps stylized mastheads and small issue boxes legible. Never raises — OCR
    failure is recorded on the returned evidence's `error` field so callers
    can continue the upload regardless.
    """
    path = Path(front_path)

    # This early branch intentionally preserves the pre-WO provider selection,
    # prompt, inputs and identity output shaping when fusion is
    # disabled. Error diagnostics are non-content in both paths. This branch
    # does not import or initialize the local OCR runtime.
    fusion_enabled = intake_identity_ocr_fusion_enabled()
    if not fusion_enabled:
        provider = provider or get_default_cover_identity_ocr_provider()

        try:
            crop_path = _title_band_crop(path)
        except Exception as exc:
            logger.warning("Cover identity title-band crop failed for %s: %s", path, safe_exception_name(exc))
            return CoverIdentityEvidence(
                mode_used="full",
                error=f"crop_error:{safe_exception_name(exc)}",
                response_diagnostics=exception_diagnostics(exc),
            )

        try:
            result = await provider.read_label_fields(
                {
                    "front_full_context": path,
                    "front_title_band_detail": crop_path,
                }
            )
        except Exception as exc:
            logger.warning("Cover identity OCR (title band) failed for %s: %s", path, safe_exception_name(exc))
            return CoverIdentityEvidence(
                mode_used="title_band",
                error=f"ocr_error:{safe_exception_name(exc)}",
                response_diagnostics=exception_diagnostics(exc),
            )

        return _evidence_from_result(result, mode_used="full_plus_title_band")

    try:
        crop_path = _title_band_crop(path)
    except Exception as exc:
        logger.warning("Cover identity title-band crop failed for %s: %s", path, safe_exception_name(exc))
        return CoverIdentityEvidence(
            mode_used="full",
            error=f"crop_error:{safe_exception_name(exc)}",
            response_diagnostics=exception_diagnostics(exc),
        )

    try:
        from app.services.local_ocr import extract_local_cover_ocr

        local_run = await extract_local_cover_ocr(path, provider=local_provider)
    except Exception as exc:
        fallback_reason = f"local_ocr_error:{safe_exception_name(exc)}"
        logger.warning(
            "Local cover OCR failed for %s; using hosted-only identity read: %s",
            path,
            safe_exception_name(exc),
        )
        provider = provider or get_default_cover_identity_ocr_provider()
        try:
            result = await provider.read_label_fields(
                {
                    "front_full_context": path,
                    "front_title_band_detail": crop_path,
                }
            )
        except Exception as hosted_exc:
            logger.warning("Hosted cover identity fallback failed for %s: %s", path, safe_exception_name(hosted_exc))
            return CoverIdentityEvidence(
                mode_used="full_plus_title_band",
                error=f"ocr_error:{safe_exception_name(hosted_exc)}",
                response_diagnostics=exception_diagnostics(hosted_exc),
                fusion_fallback_reason=fallback_reason,
            )
        evidence = _evidence_from_result(result, mode_used="full_plus_title_band")
        evidence.fusion_fallback_reason = fallback_reason
        return evidence

    grounded_prompt = build_ocr_grounded_prompt(local_run)
    provider = provider or get_default_cover_identity_ocr_provider(prompt=grounded_prompt)
    try:
        result = await provider.read_label_fields(
            {
                "front_full_context": path,
                "front_title_band_detail": crop_path,
            }
        )
    except Exception as exc:
        logger.warning("Cover identity OCR (title band) failed for %s: %s", path, safe_exception_name(exc))
        return CoverIdentityEvidence(
            mode_used="title_band",
            error=f"ocr_error:{safe_exception_name(exc)}",
            response_diagnostics=exception_diagnostics(exc),
        )

    return _evidence_from_result(
        result,
        mode_used="full_plus_title_band",
        local_run=local_run,
    )
