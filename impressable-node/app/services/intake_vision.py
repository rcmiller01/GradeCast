"""Format-neutral first-pass visual intake for premium grading.

The first VLM read must not assume that an upload is already a slab.  One
structured call sees the retained native image plus a deterministic top-region
crop, classifies slab/raw/uncertain, validates front/back, and extracts the
visible OCR fields appropriate to that decision.
"""

from __future__ import annotations

import os
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Optional

from PIL import Image, ImageOps

from app.core.config import settings
from app.models.premium import (
    CoverIdentityEvidence,
    IntakeBookFormat,
    IntakeViewSide,
    IntakeVisionEvidence,
    SlabMetadata,
    SlabMetadataSource,
    SlabService,
    ViewSlot,
)
from app.services.cover_identity_ocr import normalize_issue_number, ocr_line_text, separate_cover_price_from_issue
from app.services.slab_metadata import (
    normalize_slab_service,
    resolve_slab_metadata,
    validate_cert_no_candidate,
)
from app.services.slab_ocr import (
    LMStudioSlabOCRProvider,
    LocalStubSlabOCRProvider,
    OpenRouterGemmaSlabOCRProvider,
    SlabOCRProvider,
    SlabOCRResult,
    _setting_or_env,
)


INTAKE_VISION_PROMPT = """You are the first visual-intake router for a comic grading system.

Do not assume this image is a slab. Determine whether it shows a comic inside
a rigid transparent third-party grading holder with a grading label (slab), a
comic without that holder (raw), or whether the format is uncertain. A number
in an upper corner is not sufficient evidence of a slab: raw covers commonly
show prices, cents, issue numbers, dates, and UPC text there. Use visible holder
edges plus an actual grading-company label as the slab context.

Also determine whether the image shows the front or back. Extract only visible
text. For slabs, prioritize the grading label. For raw comics, prioritize the
cover. For series_title, use the publication's actual series masthead or title
logo; do not substitute a featured character name, story title, cover blurb, or
advertising copy. For example, a Superman feature on ACTION COMICS remains
series_title "Action Comics". Do not infer identity from the filename or
outside knowledge.

Return ONLY valid JSON:
{
  "book_format": "slab|raw|uncertain",
  "format_confidence": 0.0,
  "view_side": "front|back|unknown",
  "view_confidence": 0.0,
  "visual_cues": {
    "holder_present": null,
    "slab_label_present": null,
    "currency_or_price_context": null,
    "upc_context": null
  },
  "slab_service": "cgc|cbcs|pgx|",
  "fields": {
    "series_title": {"text": "", "confidence": 0.0},
    "issue_number": {"text": "", "confidence": 0.0},
    "publisher": {"text": "", "confidence": 0.0},
    "cover_date": {"text": "", "confidence": 0.0},
    "cover_price": {"text": "", "confidence": 0.0},
    "variant_notes": {"text": "", "confidence": 0.0},
    "grade": {"text": "", "confidence": 0.0},
    "cert_no": {"text": "", "confidence": 0.0},
    "page_quality": {"text": "", "confidence": 0.0},
    "restoration": {"text": "", "confidence": 0.0}
  },
  "raw_lines": [],
  "decision_reasons": [],
  "rejection_reasons": []
}

Use uncertain when holder/label evidence conflicts or is not visible enough to
make the slab/raw decision. Preserve visible label or cover lines for audit."""


CANONICAL_SLAB_GRADES = frozenset(
    {
        "0.5",
        "1.0",
        "1.5",
        "1.8",
        "2.0",
        "2.5",
        "3.0",
        "3.5",
        "4.0",
        "4.5",
        "5.0",
        "5.5",
        "6.0",
        "6.5",
        "7.0",
        "7.5",
        "8.0",
        "8.5",
        "9.0",
        "9.2",
        "9.4",
        "9.6",
        "9.8",
        "10.0",
    }
)


def intake_vision_enabled() -> bool:
    """Return whether the unified first-pass intake router is active."""

    return os.getenv("INTAKE_VISION_ENABLED", "0").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def get_default_intake_vision_provider() -> SlabOCRProvider:
    """Reuse the existing visual OCR transport with a neutral intake prompt."""

    provider_name = str(_setting_or_env("SLAB_OCR_PROVIDER", "openrouter")).lower()
    configured_model = os.getenv("INTAKE_VISION_MODEL") or None
    max_tokens = _intake_max_tokens()
    if provider_name == "lmstudio":
        return LMStudioSlabOCRProvider(
            model=configured_model,
            prompt=INTAKE_VISION_PROMPT,
            max_tokens=max_tokens,
        )
    if provider_name == "openrouter" and getattr(settings, "OPENROUTER_API_KEY", None):
        return OpenRouterGemmaSlabOCRProvider(
            model=configured_model,
            prompt=INTAKE_VISION_PROMPT,
            max_tokens=max_tokens,
        )
    return LocalStubSlabOCRProvider()


class IntakeVisionService:
    """Run and normalize the unified visual-intake decision."""

    def __init__(self, *, provider: Optional[SlabOCRProvider] = None) -> None:
        self.provider = provider or get_default_intake_vision_provider()

    async def analyze(
        self,
        *,
        image_path: str | Path,
        declared_view: ViewSlot,
    ) -> IntakeVisionEvidence:
        path = Path(image_path)
        inputs = {"full_native_image": str(path)}
        try:
            top_path = _top_region_crop(path)
            inputs["top_label_or_cover_region"] = str(top_path)
        except Exception as exc:  # noqa: BLE001
            crop_error = f"top_region_crop_error:{type(exc).__name__}:{str(exc)[:160]}"
        else:
            crop_error = None

        try:
            result = await self.provider.read_label_fields(inputs)
        except Exception as exc:  # noqa: BLE001
            return IntakeVisionEvidence(
                declared_view=declared_view,
                declared_side=declared_side_for_view(declared_view),
                input_paths=inputs,
                error=f"intake_vision_error:{type(exc).__name__}:{str(exc)[:160]}",
            )

        evidence = evidence_from_result(
            result,
            declared_view=declared_view,
            input_paths=inputs,
        )
        if crop_error:
            evidence.rejection_reasons.append(crop_error)
        return evidence


def evidence_from_result(
    result: SlabOCRResult,
    *,
    declared_view: ViewSlot,
    input_paths: Mapping[str, str] | None = None,
) -> IntakeVisionEvidence:
    """Normalize one provider response into the strict routing contract."""

    payload = dict(result.raw_payload or {})
    cues = payload.get("visual_cues") or payload.get("cues") or {}
    if not isinstance(cues, Mapping):
        cues = {}

    provider_format = _book_format(payload.get("book_format"))
    holder_present = _optional_bool(cues.get("holder_present"))
    slab_label_present = _optional_bool(cues.get("slab_label_present"))
    currency_context = _optional_bool(cues.get("currency_or_price_context"))
    upc_context = _optional_bool(cues.get("upc_context"))
    decision_reasons = _string_list(payload.get("decision_reasons"))
    rejection_reasons = _string_list(payload.get("rejection_reasons"))

    if provider_format == IntakeBookFormat.SLAB:
        if holder_present is True and slab_label_present is True:
            book_format = IntakeBookFormat.SLAB
            decision_reasons.append("visible_holder_and_grading_label")
        else:
            book_format = IntakeBookFormat.UNCERTAIN
            rejection_reasons.append("slab_context_unconfirmed")
    elif provider_format == IntakeBookFormat.RAW:
        if holder_present is True or slab_label_present is True:
            book_format = IntakeBookFormat.UNCERTAIN
            rejection_reasons.append("raw_verdict_conflicts_with_slab_context")
        else:
            book_format = IntakeBookFormat.RAW
            decision_reasons.append("no_visible_grading_holder_or_label")
    else:
        book_format = IntakeBookFormat.UNCERTAIN

    fields = result.fields
    raw_grade = _field_text(fields, "grade")
    grade = normalize_canonical_slab_grade(raw_grade)
    if raw_grade and grade is None:
        rejection_reasons.append(f"noncanonical_grade_token:{raw_grade}")
    if book_format != IntakeBookFormat.SLAB:
        grade = None

    raw_cert = _field_text(fields, "cert_no")
    cert_no, rejected_cert = validate_cert_no_candidate(raw_cert)
    if rejected_cert:
        rejection_reasons.append(f"implausible_cert_no:{rejected_cert}")
    if book_format != IntakeBookFormat.SLAB:
        cert_no = None

    view_side = _view_side(payload.get("view_side"))
    declared_side = declared_side_for_view(declared_view)
    view_confidence = _confidence(payload.get("view_confidence"))
    view_mismatch = (
        view_side not in {IntakeViewSide.UNKNOWN, declared_side}
        and declared_side != IntakeViewSide.UNKNOWN
        and view_confidence >= 0.75
    )
    if view_mismatch:
        rejection_reasons.append(
            f"declared_{declared_side.value}_vlm_{view_side.value}_mismatch"
        )

    service = normalize_slab_service(payload.get("slab_service"))
    if book_format != IntakeBookFormat.SLAB:
        service = None

    issue_number = separate_cover_price_from_issue(
        normalize_issue_number(_field_text(fields, "issue_number")),
        _field_text(fields, "cover_price"),
        [ocr_line_text(line) for line in result.raw_lines],
    )
    return IntakeVisionEvidence(
        book_format=book_format,
        provider_book_format=provider_format,
        format_confidence=_confidence(
            payload.get("format_confidence"),
            default=result.confidence,
        ),
        view_side=view_side,
        view_confidence=view_confidence,
        declared_view=declared_view,
        declared_side=declared_side,
        view_mismatch=view_mismatch,
        holder_present=holder_present,
        slab_label_present=slab_label_present,
        currency_or_price_context=currency_context,
        upc_context=upc_context,
        slab_service=service,
        series_title=_field_text(fields, "series_title"),
        issue_number=issue_number,
        publisher=_field_text(fields, "publisher"),
        cover_date=_field_text(fields, "cover_date"),
        cover_price=_field_text(fields, "cover_price"),
        variant_notes=_field_text(fields, "variant_notes"),
        grade=grade,
        cert_no=cert_no,
        page_quality=_optional_text(fields, "page_quality"),
        restoration=_optional_text(fields, "restoration"),
        raw_lines=list(result.raw_lines),
        field_confidence={
            name: field.confidence
            for name, field in fields.items()
            if field.confidence > 0
        },
        decision_reasons=_dedupe(decision_reasons),
        rejection_reasons=_dedupe(rejection_reasons),
        input_paths=dict(input_paths or {}),
        model=result.model,
        latency_ms=result.latency_ms,
        error=result.error,
        raw_payload=payload,
    )


def cover_identity_from_intake(evidence: IntakeVisionEvidence) -> CoverIdentityEvidence:
    """Project the unified OCR fields into the established cover evidence shape."""

    return CoverIdentityEvidence(
        series_title=evidence.series_title,
        issue_number=evidence.issue_number,
        publisher=evidence.publisher,
        cover_date=evidence.cover_date,
        cover_price=evidence.cover_price,
        variant_notes=evidence.variant_notes,
        raw_lines=list(evidence.raw_lines),
        field_confidence=dict(evidence.field_confidence),
        mode_used="unified_intake",
        error=evidence.error,
    )


def slab_metadata_from_intake(
    evidence: IntakeVisionEvidence,
    *,
    filename: str | None = None,
) -> Optional[SlabMetadata]:
    """Project a confirmed slab intake read into authoritative front metadata."""

    if evidence.book_format != IntakeBookFormat.SLAB:
        return None
    metadata = resolve_slab_metadata(
        label_ocr={
            "is_slabbed": True,
            "slab_service": evidence.slab_service,
            "cert_no": evidence.cert_no,
            "label_grade": evidence.grade,
            "label_page_quality": evidence.page_quality,
            "label_restoration": evidence.restoration,
            "label_variant_notes": [evidence.variant_notes]
            if evidence.variant_notes
            else [],
            "label_raw_lines": list(evidence.raw_lines),
            "label_confidence": evidence.format_confidence,
            "label_crop_paths": dict(evidence.input_paths),
        },
        filename=filename,
        user=None,
    )
    if metadata:
        metadata.metadata_source = SlabMetadataSource.LABEL_OCR
    return metadata


def normalize_canonical_slab_grade(value: Any) -> Optional[str]:
    """Accept only actual CGC-style grade-scale values, never arbitrary decimals."""

    text = str(value or "").strip()
    if not text:
        return None
    qualifier = (
        r"(?:PR|FR|GD|G|G/VG|G/NG|VG|VG/FN|FN|F|FN/VF|VF|VF/NM|"
        r"NM|NM/M|MT|M|GM|POOR|FAIR|GOOD|VERY\s+GOOD|FINE|"
        r"VERY\s+FINE|NEAR\s+MINT|MINT|GEM\s+MINT)[+-]?"
    )
    match = re.fullmatch(
        rf"(?:grade\s*)?(?:{qualifier}\s+)?"
        r"(10(?:\.0)?|[0-9](?:\.[0-9])?|\.[0-9])",
        text,
        re.I,
    )
    if not match:
        return None
    try:
        numeric = match.group(1)
        if numeric.startswith("."):
            numeric = f"0{numeric}"
        normalized = f"{Decimal(numeric).quantize(Decimal('0.1')):.1f}"
    except InvalidOperation:
        return None
    return normalized if normalized in CANONICAL_SLAB_GRADES else None


def declared_side_for_view(view: ViewSlot) -> IntakeViewSide:
    if view in {ViewSlot.FRONT_FLAT, ViewSlot.FRONT_ANGLED}:
        return IntakeViewSide.FRONT
    if view in {ViewSlot.BACK_FLAT, ViewSlot.BACK_ANGLED}:
        return IntakeViewSide.BACK
    return IntakeViewSide.UNKNOWN


def build_canonical_filename(
    *,
    comic_id: str,
    view: ViewSlot,
    book_format: IntakeBookFormat,
    series_name: str | None,
    issue_number: str | None,
    slab_service: SlabService | str | None = None,
    grade: str | None = None,
) -> str:
    """Build a derived display/export filename without renaming native storage."""

    side = declared_side_for_view(view).value
    safe_comic_id = _safe_segment(comic_id) or "session"
    series = _safe_segment(series_name)
    issue = _safe_segment(issue_number)
    if not series or not issue:
        return f"unidentified_{book_format.value}_{safe_comic_id}_{side}.jpg"

    parts = [series, issue]
    if book_format == IntakeBookFormat.SLAB:
        service_value = getattr(slab_service, "value", slab_service)
        parts.append(_safe_segment(service_value) or "slab")
        if grade:
            parts.append(_safe_segment(grade))
    else:
        parts.append("raw")
    parts.append(side)
    return "_".join(part for part in parts if part) + ".jpg"


def _top_region_crop(image_path: Path, *, ratio: float = 0.34) -> Path:
    with Image.open(image_path) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
        height = max(1, round(image.height * ratio))
        crop = image.crop((0, 0, image.width, height))
    destination = image_path.parent / f"{image_path.stem}__intake_top.jpg"
    crop.save(destination, "JPEG", quality=95)
    return destination


def _field_text(fields: Mapping[str, Any], name: str) -> str:
    field = fields.get(name)
    return str(getattr(field, "text", "") or "").strip()


def _optional_text(fields: Mapping[str, Any], name: str) -> Optional[str]:
    return _field_text(fields, name) or None


def _book_format(value: Any) -> IntakeBookFormat:
    text = str(value or "").strip().lower()
    if text in {"slab", "slabbed", "graded", "graded_slab"}:
        return IntakeBookFormat.SLAB
    if text in {"raw", "unslabbed", "ungraded"}:
        return IntakeBookFormat.RAW
    return IntakeBookFormat.UNCERTAIN


def _view_side(value: Any) -> IntakeViewSide:
    text = str(value or "").strip().lower()
    if text.startswith("front"):
        return IntakeViewSide.FRONT
    if text.startswith("back") or text.startswith("rear"):
        return IntakeViewSide.BACK
    return IntakeViewSide.UNKNOWN


def _optional_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "present"}:
        return True
    if text in {"0", "false", "no", "absent"}:
        return False
    return None


def _confidence(value: Any, *, default: float = 0.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = default
    return max(0.0, min(1.0, parsed))


def _intake_max_tokens() -> int:
    try:
        return max(256, int(os.getenv("INTAKE_VISION_MAX_TOKENS", "1200")))
    except ValueError:
        return 1200


def _string_list(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item or "").strip()]


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        key = value.lower()
        if not value or key in seen:
            continue
        seen.add(key)
        result.append(value)
    return result


def _safe_segment(value: Any) -> str:
    text = re.sub(r"[^A-Za-z0-9.]+", "_", str(value or "").strip())
    return text.strip("_.")[:120]


__all__ = [
    "CANONICAL_SLAB_GRADES",
    "INTAKE_VISION_PROMPT",
    "IntakeVisionService",
    "build_canonical_filename",
    "cover_identity_from_intake",
    "declared_side_for_view",
    "evidence_from_result",
    "get_default_intake_vision_provider",
    "intake_vision_enabled",
    "normalize_canonical_slab_grade",
    "slab_metadata_from_intake",
]
