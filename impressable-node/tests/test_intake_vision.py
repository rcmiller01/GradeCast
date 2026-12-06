from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from PIL import Image

from app.models.premium import (
    IntakeBookFormat,
    IntakeViewSide,
    IntakeVisionEvidence,
    ViewSlot,
)
from app.services.intake_vision import (
    IntakeVisionService,
    build_canonical_filename,
    evidence_from_result,
    normalize_canonical_slab_grade,
    slab_metadata_from_intake,
)
from app.services.slab_ocr import OpenRouterGemmaSlabOCRProvider, parse_slab_ocr_payload


class _RecordingProvider:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    async def read_label_fields(self, crop_paths):
        self.calls.append(dict(crop_paths))
        return parse_slab_ocr_payload(self.payload)


def _result(payload):
    return parse_slab_ocr_payload(payload)


def test_confirmed_slab_requires_holder_and_label_context() -> None:
    evidence = evidence_from_result(
        _result(
            {
                "book_format": "slab",
                "format_confidence": 0.98,
                "view_side": "front",
                "view_confidence": 0.99,
                "visual_cues": {
                    "holder_present": True,
                    "slab_label_present": True,
                    "currency_or_price_context": False,
                    "upc_context": False,
                },
                "slab_service": "cgc",
                "fields": {
                    "series_title": {"text": "Action Comics", "confidence": 0.97},
                    "issue_number": {"text": "#16", "confidence": 0.96},
                    "grade": {"text": "3.0", "confidence": 0.99},
                    "cert_no": {"text": "1234567890", "confidence": 0.95},
                },
            }
        ),
        declared_view=ViewSlot.FRONT_FLAT,
    )

    assert evidence.book_format == IntakeBookFormat.SLAB
    assert evidence.view_side == IntakeViewSide.FRONT
    assert evidence.issue_number == "16"
    assert evidence.grade == "3.0"
    assert evidence.cert_no == "1234567890"
    assert evidence.slab_service == "cgc"
    assert "visible_holder_and_grading_label" in evidence.decision_reasons


def test_slab_verdict_without_context_is_uncertain() -> None:
    evidence = evidence_from_result(
        _result(
            {
                "book_format": "slab",
                "format_confidence": 0.92,
                "visual_cues": {
                    "holder_present": False,
                    "slab_label_present": False,
                },
                "fields": {"grade": {"text": "9.8", "confidence": 0.99}},
            }
        ),
        declared_view=ViewSlot.FRONT_FLAT,
    )

    assert evidence.book_format == IntakeBookFormat.UNCERTAIN
    assert evidence.grade is None
    assert "slab_context_unconfirmed" in evidence.rejection_reasons


def test_raw_price_is_not_promoted_to_slab_grade() -> None:
    evidence = evidence_from_result(
        _result(
            {
                "book_format": "raw",
                "format_confidence": 0.97,
                "view_side": "front",
                "view_confidence": 0.94,
                "visual_cues": {
                    "holder_present": False,
                    "slab_label_present": False,
                    "currency_or_price_context": True,
                    "upc_context": True,
                },
                "fields": {
                    "series_title": {"text": "Action Comics", "confidence": 0.9},
                    "issue_number": {"text": "114", "confidence": 0.9},
                    "cover_price": {"text": "$1.00", "confidence": 0.99},
                    "grade": {"text": "1.0", "confidence": 0.4},
                },
            }
        ),
        declared_view=ViewSlot.FRONT_FLAT,
    )

    assert evidence.book_format == IntakeBookFormat.RAW
    assert evidence.grade is None
    assert evidence.cover_price == "$1.00"
    assert evidence.currency_or_price_context is True


@pytest.mark.parametrize(
    "value",
    ["0.0", "9.1", "9.7", "10.1", "$9.8", "168", "price 3.0", "G/VG"],
)
def test_only_canonical_slab_grades_are_accepted(value: str) -> None:
    assert normalize_canonical_slab_grade(value) is None


@pytest.mark.parametrize(
    "value",
    [
        "0.5",
        ".5",
        "1.8",
        "9.8",
        "10",
        "grade 3.0",
        "G/VG 3.0",
        "G/NG 3.0",
        "grade G/VG 3.0",
    ],
)
def test_canonical_slab_grades_are_normalized(value: str) -> None:
    assert normalize_canonical_slab_grade(value) in {
        "0.5",
        "1.8",
        "9.8",
        "10.0",
        "3.0",
    }


def test_slab_metadata_uses_original_filename_as_conflict_checked_grade_fallback() -> None:
    evidence = IntakeVisionEvidence(
        book_format=IntakeBookFormat.SLAB,
        provider_book_format=IntakeBookFormat.SLAB,
        holder_present=True,
        slab_label_present=True,
        slab_service="cgc",
        grade=None,
    )

    fallback = slab_metadata_from_intake(
        evidence,
        filename="Amazing_Fantasy_(1962_Marvel)_15_CGC_0.5_front.jpg",
    )
    assert fallback is not None
    assert fallback.label_grade == "0.5"
    assert fallback.grade_mismatch is False

    evidence.grade = "3.0"
    label_wins = slab_metadata_from_intake(
        evidence,
        filename="All_Select_Comics_5_CGC_9.8_front.jpg",
    )
    assert label_wins is not None
    assert label_wins.label_grade == "3.0"
    assert label_wins.grade_mismatch is True


@pytest.mark.asyncio
async def test_one_provider_call_receives_full_image_and_top_region(tmp_path: Path) -> None:
    image_path = tmp_path / "front.jpg"
    Image.new("RGB", (1000, 1400), "white").save(image_path)
    provider = _RecordingProvider(
        {
            "book_format": "raw",
            "format_confidence": 0.9,
            "view_side": "back",
            "view_confidence": 0.91,
            "visual_cues": {
                "holder_present": False,
                "slab_label_present": False,
            },
        }
    )

    evidence = await IntakeVisionService(provider=provider).analyze(
        image_path=image_path,
        declared_view=ViewSlot.FRONT_FLAT,
    )

    assert len(provider.calls) == 1
    assert set(provider.calls[0]) == {"full_native_image", "top_label_or_cover_region"}
    assert Path(provider.calls[0]["top_label_or_cover_region"]).exists()
    assert evidence.view_mismatch is True
    assert evidence.declared_side == IntakeViewSide.FRONT


def test_canonical_filename_preserves_an_unidentified_raw_fallback() -> None:
    filename = build_canonical_filename(
        comic_id="bulk:job/123",
        view=ViewSlot.BACK_FLAT,
        book_format=IntakeBookFormat.RAW,
        series_name="",
        issue_number="",
    )

    assert filename == "unidentified_raw_bulk_job_123_back.jpg"


@pytest.mark.asyncio
async def test_provider_preserves_parse_failure_and_custom_token_budget(tmp_path: Path) -> None:
    image_path = tmp_path / "front.jpg"
    Image.new("RGB", (1000, 1400), "white").save(image_path)
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        seen["max_tokens"] = payload["max_tokens"]
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "truncated non-json response"}}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OpenRouterGemmaSlabOCRProvider(
            api_key="test-key",
            client=client,
            max_tokens=1200,
        )
        result = await provider.read_label_fields({"full_native_image": image_path})

    assert seen["max_tokens"] == 1200
    assert result.error == "unparseable_json"
    # Response text can contain sensitive source content. The current OCR
    # contract retains bounded, content-free diagnostics instead of raw text.
    assert result.raw_payload == {}
    assert result.response_diagnostics is not None
    assert result.response_diagnostics.category == "malformed_json"
    assert result.response_diagnostics.max_tokens == 1200
