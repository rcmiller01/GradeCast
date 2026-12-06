"""Slab metadata precedence and normalization helpers."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Optional

from app.models.premium import (
    SlabCertLookupEvidence,
    SlabMetadata,
    SlabMetadataSource,
    SlabService,
)
from app.services.slab_cert_lookup import CertLookupResult

_CERT_RE = re.compile(r"(?:cert(?:ification)?|cgc|cbcs|pgx)[^\d]*(\d{7,20})", re.I)
_GRADE_AFTER_KEY_RE = re.compile(
    r"(?:cgc|cbcs|pgx|grade|graded|slab)[\s._-]*(10(?:\.0)?|[0-9](?:\.[0-9])?)",
    re.I,
)
_GRADE_TOKEN_RE = re.compile(r"(?:^|[\s._-])(10(?:\.0)?|[0-9]\.[0-9])(?:$|[\s._-])")

# CGC/CBCS/PGX certification numbers are long numeric ids (10 digits is
# typical); a bare issue number like "168" must never pass as one
# (WO-2026-07-10-G).
MIN_CERT_NO_DIGITS = 7

_TITLE_ISSUE_RE = re.compile(r"^(?=.*[A-Za-z])(.+?)\s*#\s*(\d{1,5})[A-Za-z]?\s*$")
_PUBLISHER_YEAR_RE = re.compile(r"^(?=.*[A-Za-z])(.+?),\s*(\d{1,2})/(\d{2,4})\s*$")


def normalize_grade(value: Any) -> Optional[str]:
    """Return a one-decimal CGC-style grade string when one can be parsed."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    match = re.search(r"(?<!\d)(10(?:\.0)?|[0-9](?:\.[0-9])?)(?!\d)", text)
    if not match:
        return None
    try:
        grade = Decimal(match.group(1))
    except InvalidOperation:
        return None
    if grade < Decimal("0.0") or grade > Decimal("10.0"):
        return None
    return f"{grade.quantize(Decimal('0.1')):.1f}"


def grades_match(left: Any, right: Any) -> bool:
    """Compare grade-like values after normalization."""
    left_grade = normalize_grade(left)
    right_grade = normalize_grade(right)
    return left_grade is not None and left_grade == right_grade


def normalize_cert_no(value: Any) -> Optional[str]:
    """Normalize a certificate number by keeping digits only."""
    if value is None:
        return None
    digits = re.sub(r"\D", "", str(value))
    return digits or None


def validate_cert_no_candidate(value: Any) -> tuple[Optional[str], Optional[str]]:
    """Accept a cert_no candidate only when it is service-plausible.

    CGC/CBCS/PGX certs are long numeric ids -- enforce a minimum of
    `MIN_CERT_NO_DIGITS` digits after stripping spaces/dashes
    (WO-2026-07-10-G). Slab label OCR is treated as ground truth
    elsewhere in this system, so a fabricated cert (e.g. an issue number
    the model mistook for a cert_no) is worse than a missing one: a
    candidate that fails this check is dropped to None rather than
    accepted, never backfilled from other text.

    Returns `(accepted_cert_no, rejected_raw_candidate)` -- at most one is
    set. The rejected value is returned verbatim (pre-normalization) so
    callers can record it for audit (see SlabMetadata.rejected_cert_candidates).
    """
    if value is None:
        return None, None
    text = str(value).strip()
    if not text:
        return None, None
    normalized = normalize_cert_no(text)
    if normalized and len(normalized) >= MIN_CERT_NO_DIGITS:
        return normalized, None
    return None, text


def normalize_slab_service(value: Any) -> Optional[SlabService]:
    if isinstance(value, SlabService):
        return value
    if value is None:
        return None
    text = str(value).strip().lower()
    for service in SlabService:
        if service.value == text:
            return service
    return None


def _normalize_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value).strip()).lower()
    return text or None


def _lookup_values_match(field_name: str, left: Any, right: Any) -> bool:
    if field_name == "grade":
        return grades_match(left, right)
    return _normalize_text(left) == _normalize_text(right)


def _year_from_text(value: Any) -> Optional[int]:
    if value is None:
        return None
    match = re.search(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)", str(value))
    if not match:
        return None
    return int(match.group(1))


def _dedupe_preserve_order(values: list[str]) -> list[str]:
    seen = set()
    result = []
    for value in values:
        text = str(value).strip()
        if not text or text.lower() in seen:
            continue
        seen.add(text.lower())
        result.append(text)
    return result


def _cert_lookup_evidence_from_payload(
    value: Mapping[str, Any] | SlabCertLookupEvidence | None,
) -> Optional[SlabCertLookupEvidence]:
    if value is None:
        return None
    if isinstance(value, SlabCertLookupEvidence):
        return value
    try:
        return SlabCertLookupEvidence(**dict(value))
    except Exception:
        return None


def _should_replace_cert_lookup(
    existing: SlabCertLookupEvidence | None,
    incoming: SlabCertLookupEvidence | None,
) -> bool:
    if incoming is None:
        return False
    if existing is None:
        return True
    existing_success = existing.status == "success"
    incoming_success = incoming.status == "success"
    if existing_success and not incoming_success:
        return False
    if incoming_success and not existing_success:
        return True
    return True


def slab_metadata_from_mapping(
    data: Mapping[str, Any] | SlabMetadata | None,
    *,
    source: SlabMetadataSource,
) -> Optional[SlabMetadata]:
    """Build `SlabMetadata` from loose user/filename/OCR mappings."""
    if data is None:
        return None
    if isinstance(data, SlabMetadata):
        payload = data.model_dump()
    else:
        payload = dict(data)

    service = normalize_slab_service(
        payload.get("slab_service") or payload.get("slab_company")
    )
    cert_no = normalize_cert_no(
        payload.get("cert_no")
        or payload.get("slab_cert_number")
        or payload.get("slab_cert")
        or payload.get("cert")
    )
    grade = normalize_grade(
        payload.get("label_grade")
        or payload.get("slab_grade")
        or payload.get("grade")
        or payload.get("raw_grade")
    )
    raw_lines = [str(line) for line in payload.get("label_raw_lines") or [] if str(line)]
    variant_notes = [
        str(note)
        for note in payload.get("label_variant_notes") or []
        if str(note)
    ]
    crop_paths = {
        str(key): str(value)
        for key, value in (payload.get("label_crop_paths") or {}).items()
        if value
    }
    rejected_cert_candidates = [
        str(candidate)
        for candidate in payload.get("rejected_cert_candidates") or []
        if str(candidate)
    ]
    cert_lookup = _cert_lookup_evidence_from_payload(payload.get("cert_lookup"))
    cert_lookup_mismatches = [
        str(mismatch)
        for mismatch in payload.get("cert_lookup_mismatches") or []
        if str(mismatch)
    ]
    is_slabbed = bool(
        payload.get("is_slabbed")
        or service
        or cert_no
        or grade
        or raw_lines
        or crop_paths
        or cert_lookup
    )
    if not is_slabbed:
        return None

    return SlabMetadata(
        is_slabbed=True,
        slab_service=service,
        cert_no=cert_no,
        label_grade=grade,
        label_page_quality=payload.get("label_page_quality")
        or payload.get("page_quality"),
        label_restoration=payload.get("label_restoration")
        or payload.get("restoration"),
        label_variant_notes=variant_notes,
        label_raw_lines=raw_lines,
        label_confidence=payload.get("label_confidence"),
        metadata_source=source,
        grade_mismatch=bool(payload.get("grade_mismatch", False)),
        label_crop_paths=crop_paths,
        rejected_cert_candidates=rejected_cert_candidates,
        cert_lookup=cert_lookup,
        cert_lookup_mismatches=cert_lookup_mismatches,
    )


def parse_filename_slab_metadata(filename: str | None) -> Optional[SlabMetadata]:
    """Extract low-priority slab hints from a filename."""
    if not filename:
        return None
    stem = Path(filename).stem
    lower = stem.lower()
    service = next(
        (
            service
            for service in SlabService
            if re.search(rf"(?:^|[^a-z0-9]){service.value}(?:$|[^a-z0-9])", lower)
        ),
        None,
    )
    cert_match = _CERT_RE.search(stem)
    grade_match = _GRADE_AFTER_KEY_RE.search(stem) or _GRADE_TOKEN_RE.search(stem)
    cert_no = normalize_cert_no(cert_match.group(1)) if cert_match else None
    grade = normalize_grade(grade_match.group(1)) if grade_match else None
    if not any((service, cert_no, grade)):
        return None
    return SlabMetadata(
        is_slabbed=True,
        slab_service=service,
        cert_no=cert_no,
        label_grade=grade,
        metadata_source=SlabMetadataSource.FILENAME,
    )


def resolve_slab_metadata(
    *,
    label_ocr: Mapping[str, Any] | SlabMetadata | None = None,
    filename: Mapping[str, Any] | SlabMetadata | str | None = None,
    user: Mapping[str, Any] | SlabMetadata | None = None,
) -> Optional[SlabMetadata]:
    """Resolve slab metadata with label_ocr > filename > user precedence."""
    label_meta = slab_metadata_from_mapping(
        label_ocr, source=SlabMetadataSource.LABEL_OCR
    )
    if isinstance(filename, str) or filename is None:
        filename_meta = parse_filename_slab_metadata(filename)
    else:
        filename_meta = slab_metadata_from_mapping(
            filename, source=SlabMetadataSource.FILENAME
        )
    user_meta = slab_metadata_from_mapping(user, source=SlabMetadataSource.USER)

    ordered = [meta for meta in (label_meta, filename_meta, user_meta) if meta]
    if not ordered:
        return None

    result = SlabMetadata(is_slabbed=True, metadata_source=ordered[0].metadata_source)
    for field_name in (
        "slab_service",
        "cert_no",
        "label_grade",
        "label_page_quality",
        "label_restoration",
        "label_confidence",
    ):
        for meta in ordered:
            value = getattr(meta, field_name)
            if value is not None:
                setattr(result, field_name, value)
                break

    for meta in ordered:
        if meta.label_variant_notes and not result.label_variant_notes:
            result.label_variant_notes = list(meta.label_variant_notes)
        if meta.label_raw_lines and not result.label_raw_lines:
            result.label_raw_lines = list(meta.label_raw_lines)
        if meta.rejected_cert_candidates and not result.rejected_cert_candidates:
            result.rejected_cert_candidates = list(meta.rejected_cert_candidates)
        if meta.cert_lookup and result.cert_lookup is None:
            result.cert_lookup = meta.cert_lookup
        result.cert_lookup_mismatches = _dedupe_preserve_order(
            result.cert_lookup_mismatches + meta.cert_lookup_mismatches
        )
        result.label_crop_paths.update(meta.label_crop_paths)

    if label_meta and label_meta.label_grade:
        lower_priority_grades = [
            meta.label_grade for meta in (filename_meta, user_meta) if meta and meta.label_grade
        ]
        result.grade_mismatch = any(
            not grades_match(label_meta.label_grade, grade)
            for grade in lower_priority_grades
        )
    return result


def merge_slab_metadata(
    existing: Mapping[str, Any] | SlabMetadata | None,
    incoming: Mapping[str, Any] | SlabMetadata | None,
) -> Optional[SlabMetadata]:
    """Merge metadata from multiple slab views without lowering precedence."""
    existing_meta = slab_metadata_from_mapping(
        existing, source=SlabMetadataSource.LABEL_OCR
    )
    incoming_meta = slab_metadata_from_mapping(
        incoming, source=SlabMetadataSource.LABEL_OCR
    )
    if existing_meta is None:
        return incoming_meta
    if incoming_meta is None:
        return existing_meta

    merged = existing_meta.model_copy(deep=True)
    for field_name in (
        "slab_service",
        "cert_no",
        "label_grade",
        "label_page_quality",
        "label_restoration",
    ):
        value = getattr(incoming_meta, field_name)
        if value is not None:
            setattr(merged, field_name, value)
    if incoming_meta.label_confidence is not None:
        if merged.label_confidence is None:
            merged.label_confidence = incoming_meta.label_confidence
        else:
            merged.label_confidence = max(
                merged.label_confidence,
                incoming_meta.label_confidence,
            )
    merged.label_variant_notes = _dedupe(
        merged.label_variant_notes + incoming_meta.label_variant_notes
    )
    merged.label_raw_lines = _dedupe(
        merged.label_raw_lines + incoming_meta.label_raw_lines
    )
    merged.rejected_cert_candidates = _dedupe(
        merged.rejected_cert_candidates + incoming_meta.rejected_cert_candidates
    )
    if _should_replace_cert_lookup(merged.cert_lookup, incoming_meta.cert_lookup):
        merged.cert_lookup = incoming_meta.cert_lookup
    merged.cert_lookup_mismatches = _dedupe(
        merged.cert_lookup_mismatches + incoming_meta.cert_lookup_mismatches
    )
    merged.label_crop_paths.update(incoming_meta.label_crop_paths)
    merged.grade_mismatch = merged.grade_mismatch or incoming_meta.grade_mismatch
    return merged


def cert_lookup_skip_metadata(
    metadata: SlabMetadata,
    *,
    status: str,
    error: str | None = None,
) -> SlabMetadata:
    """Return metadata with visible cert-lookup skip/error evidence attached."""
    result = metadata.model_copy(deep=True)
    result.cert_lookup = SlabCertLookupEvidence(
        status=status,
        cert_no=result.cert_no,
        service=result.slab_service.value if result.slab_service else None,
        error=error,
    )
    return result


def apply_cert_lookup_result(
    metadata: SlabMetadata,
    lookup_result: CertLookupResult,
) -> SlabMetadata:
    """Apply CGC lookup evidence without silently replacing OCR values."""
    result = metadata.model_copy(deep=True)
    summary = None
    raw_text = lookup_result.raw.get("text") if isinstance(lookup_result.raw, dict) else None
    if raw_text:
        summary = str(raw_text)[:500]
    evidence = SlabCertLookupEvidence(
        status="success",
        cert_no=lookup_result.cert_no,
        service=lookup_result.service,
        title=lookup_result.title,
        issue_no=lookup_result.issue_no,
        publisher=lookup_result.publisher,
        issue_date=lookup_result.issue_date,
        grade=lookup_result.grade,
        page_quality=lookup_result.page_quality,
        restoration=lookup_result.restoration,
        raw=dict(lookup_result.raw or {}),
        summary_text=summary,
    )

    field_map = (
        ("grade", "label_grade", lookup_result.grade),
        ("page_quality", "label_page_quality", lookup_result.page_quality),
        ("restoration", "label_restoration", lookup_result.restoration),
    )
    mismatches = list(result.cert_lookup_mismatches)
    for lookup_field, metadata_field, lookup_value in field_map:
        if not lookup_value:
            continue
        current = getattr(result, metadata_field)
        if current:
            if not _lookup_values_match(lookup_field, current, lookup_value):
                mismatches.append(
                    f"{lookup_field}: label_ocr={current!r} cert_lookup={lookup_value!r}"
                )
            continue
        setattr(result, metadata_field, lookup_value)
        evidence.filled_fields.append(metadata_field)

    label_identity = parse_slab_label_identity(result.label_raw_lines)
    identity_pairs = (
        ("title", "series_name", lookup_result.title),
        ("issue_no", "issue_number", lookup_result.issue_no),
        ("publisher", "publisher", lookup_result.publisher),
    )
    for lookup_field, parsed_field, lookup_value in identity_pairs:
        current = label_identity.get(parsed_field)
        if current and lookup_value and not _lookup_values_match(
            lookup_field, current, lookup_value
        ):
            mismatches.append(
                f"{lookup_field}: label_ocr={current!r} cert_lookup={lookup_value!r}"
            )
    label_year = label_identity.get("year")
    lookup_year = _year_from_text(lookup_result.issue_date)
    if label_year and lookup_year and int(label_year) != int(lookup_year):
        mismatches.append(
            f"issue_date: label_ocr_year={label_year!r} cert_lookup={lookup_result.issue_date!r}"
        )

    result.cert_lookup = evidence
    result.cert_lookup_mismatches = _dedupe_preserve_order(mismatches)
    return result


def _dedupe(values: list[str]) -> list[str]:
    seen = set()
    result = []
    for value in values:
        key = value.strip()
        if not key or key.lower() in seen:
            continue
        seen.add(key.lower())
        result.append(value)
    return result


def _expand_two_digit_year(year_token: str) -> Optional[int]:
    """Expand a slab-label date token's year to a 4-digit year.

    A 4+ digit token is returned as-is. A 2-digit token is expanded per
    this WO's own convention (no prior 2-digit-year rule exists elsewhere
    in this codebase, WO-2026-07-10-G): slab-graded comics are
    overwhelmingly Golden/Silver/Bronze/Copper age (1930s-1990s), so
    30-99 expands to 19xx; 00-29 expands to 20xx, since CGC/CBCS/PGX
    slabbing itself only began around 2000 and low two-digit tokens are
    far more likely to be a modern-age cover date than a pre-1930 one.
    """
    if len(year_token) >= 4:
        try:
            return int(year_token)
        except ValueError:
            return None
    try:
        two_digit_year = int(year_token)
    except ValueError:
        return None
    return 1900 + two_digit_year if two_digit_year >= 30 else 2000 + two_digit_year


def parse_slab_label_identity(raw_lines: list[str] | None) -> dict[str, Any]:
    """Parse series/issue/publisher/year out of slab label OCR raw lines.

    The slab label crop detector emits title_1/title_2/header/publisher/
    issue_no/issue_date field crops (see
    slab_intake.SLAB_LABEL_FIELD_NAMES), but the shared slab OCR prompt
    (slab_ocr._SLAB_OCR_PROMPT, unmodified by this WO) only asks the
    model for cert_no/grade/page_quality/restoration/variant_notes as
    structured JSON fields -- title/publisher/date text lands in
    raw_lines free text instead, shaped like "Action Comics #168"
    (title + trailing "#<issue>") and "DC Comics, 5/52" (publisher +
    M/YY cover date). Returns only the keys it was able to parse; an
    empty dict means no identity signal was found in this label read.
    """
    result: dict[str, Any] = {}
    for line in raw_lines or []:
        text = str(line).strip()
        if not text:
            continue
        if "series_name" not in result:
            match = _TITLE_ISSUE_RE.match(text)
            if match:
                series = match.group(1).strip(" -,")
                if series:
                    result["series_name"] = series
                    result["issue_number"] = match.group(2)
        if "publisher" not in result:
            match = _PUBLISHER_YEAR_RE.match(text)
            if match:
                publisher = match.group(1).strip(" -,")
                if publisher:
                    result["publisher"] = publisher
                    year = _expand_two_digit_year(match.group(3))
                    if year is not None:
                        result["year"] = year
    return result
