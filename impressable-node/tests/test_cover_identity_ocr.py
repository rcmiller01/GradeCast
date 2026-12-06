import json
from pathlib import Path
from typing import Mapping

import httpx
import pytest
from PIL import Image

from app.core.config import settings
from app.services.cover_identity_ocr import (
    OCR_GROUNDED_RAW_COVER_PROMPT,
    RAW_COVER_OCR_PROMPT,
    CoverIdentityEvidence,
    extract_cover_identity,
    get_default_cover_identity_ocr_provider,
    intake_identity_ocr_fusion_enabled,
    normalize_issue_number,
    rescue_issue_number_from_cover_date,
    separate_cover_price_from_issue,
    strip_issue_prefix,
    word_number_to_digits,
)
from app.services.local_ocr import BarcodeDecode, LocalCoverOCRRun
from app.services.ocr_providers import BoundingBox, OCRRegion, OCRResult
from app.services.slab_ocr import (
    _SLAB_OCR_PROMPT,
    LMStudioSlabOCRProvider,
    OpenRouterGemmaSlabOCRProvider,
    SlabOCRField,
    SlabOCRProvider,
    SlabOCRResult,
)


@pytest.fixture(autouse=True)
def _legacy_fusion_default_for_existing_tests(monkeypatch):
    """Keep pre-promotion tests on the explicit rollback path."""
    monkeypatch.setenv("INTAKE_IDENTITY_OCR_FUSION_ENABLED", "0")


def _front_image(path: Path, *, width: int = 800, height: int = 1200) -> Path:
    Image.new("RGB", (width, height), color=(230, 230, 230)).save(path, "JPEG")
    return path


class _StubProvider(SlabOCRProvider):
    """Records calls and returns a scripted SlabOCRResult per crop-key mode."""

    def __init__(self, results_by_mode: Mapping[str, SlabOCRResult]):
        self.results_by_mode = dict(results_by_mode)
        self.calls: list[str] = []

    async def read_label_fields(self, crop_paths: Mapping[str, "str | Path"]) -> SlabOCRResult:
        mode = "+".join(crop_paths)
        self.calls.append(mode)
        return self.results_by_mode.get("combined", SlabOCRResult())


class _LocalProvider:
    def __init__(self, run: LocalCoverOCRRun):
        self.run = run
        self.calls = []

    def read_cover(self, image_path):
        self.calls.append(Path(image_path))
        return self.run


def _result(**fields: tuple[str, float]) -> SlabOCRResult:
    return SlabOCRResult(
        fields={name: SlabOCRField(text=text, confidence=conf) for name, (text, conf) in fields.items()},
        raw_lines=[text for text, _ in fields.values() if text],
        confidence=0.8,
    )


def _local_run() -> LocalCoverOCRRun:
    regions = [
        OCRRegion(
            text="BATMAN",
            bounding_box=BoundingBox(x=10, y=20, width=200, height=60),
            normalized_bounding_box=BoundingBox(x=0.01, y=0.02, width=0.2, height=0.06),
            confidence=0.98,
            type="title",
            source_pass="full_cover",
        ),
        OCRRegion(
            text="Number Sixteen",
            bounding_box=BoundingBox(x=300, y=20, width=150, height=30),
            normalized_bounding_box=BoundingBox(x=0.3, y=0.02, width=0.15, height=0.03),
            confidence=0.91,
            type="issue",
            source_pass="title_band",
        ),
        OCRRegion(
            text="JAN 1971",
            bounding_box=BoundingBox(x=500, y=20, width=100, height=30),
            normalized_bounding_box=BoundingBox(x=0.5, y=0.02, width=0.1, height=0.03),
            confidence=0.88,
            type="date",
            source_pass="title_band",
        ),
    ]
    result = OCRResult(
        full_text="BATMAN\nNumber Sixteen\nJAN 1971",
        regions=regions,
        confidence=0.92,
        engine="rapidocr/test",
        latency_ms=123.4,
    )
    return LocalCoverOCRRun(
        result=result,
        engine_identity="rapidocr/3.9.2+onnxruntime/1.27.0;models_sha256=abc",
        latency_ms=123.4,
        barcode=BarcodeDecode("EAN13", "1234567890123", "bottom_band"),
    )


def _fusion_result() -> SlabOCRResult:
    payload = {
        "fields": {
            "series_title": {
                "text": "BATMAN",
                "confidence": 0.95,
                "provenance": "ocr_exact",
            },
            "issue_number": {
                "text": "Number Sixteen",
                "confidence": 0.91,
                "provenance": "ocr_normalized",
            },
            "publisher": {
                "text": "DC",
                "confidence": 0.8,
                "provenance": "visual_only",
            },
            "cover_date": {
                "text": "October 2007",
                "confidence": 0.7,
                "provenance": "ocr_exact",
            },
        },
        "raw_lines": ["BATMAN", "Number Sixteen", "JAN 1971"],
        "confidence": 0.9,
    }
    from app.services.slab_ocr import parse_slab_ocr_payload

    return parse_slab_ocr_payload(payload)


# ---------------------------------------------------------------------------
# Title-band primary / full fallback selection
# ---------------------------------------------------------------------------

class TestModeSelection:
    @pytest.mark.asyncio
    async def test_full_cover_and_title_band_are_sent_in_one_call(self, tmp_path):
        front_path = _front_image(tmp_path / "front.jpg")
        provider = _StubProvider(
            {
                "combined": _result(
                    series_title=("Amazing Spider-Man", 0.9),
                    issue_number=("#300", 0.85),
                ),
            }
        )

        evidence = await extract_cover_identity(front_path, provider=provider)

        assert provider.calls == ["front_full_context+front_title_band_detail"]
        assert evidence.mode_used == "full_plus_title_band"
        assert evidence.series_title == "Amazing Spider-Man"
        assert evidence.issue_number == "300"

    @pytest.mark.asyncio
    async def test_combined_read_can_use_full_cover_context(self, tmp_path):
        front_path = _front_image(tmp_path / "front.jpg")
        provider = _StubProvider(
            {
                "combined": _result(
                    series_title=("Detective Comics", 0.7),
                    issue_number=("No. 27", 0.6),
                ),
            }
        )

        evidence = await extract_cover_identity(front_path, provider=provider)

        assert provider.calls == ["front_full_context+front_title_band_detail"]
        assert evidence.mode_used == "full_plus_title_band"
        assert evidence.series_title == "Detective Comics"
        assert evidence.issue_number == "27"

    @pytest.mark.asyncio
    async def test_combined_read_preserves_partial_evidence(self, tmp_path):
        front_path = _front_image(tmp_path / "front.jpg")
        provider = _StubProvider(
            {
                "combined": _result(series_title=("Batman", 0.8)),
            }
        )

        evidence = await extract_cover_identity(front_path, provider=provider)

        assert provider.calls == ["front_full_context+front_title_band_detail"]
        assert evidence.series_title == "Batman"

    @pytest.mark.asyncio
    async def test_low_trust_fields_default_to_cover_date(self, tmp_path):
        front_path = _front_image(tmp_path / "front.jpg")
        provider = _StubProvider({"combined": _result(series_title=("X", 0.5))})

        evidence = await extract_cover_identity(front_path, provider=provider)

        assert evidence.low_trust_fields == ["cover_date"]

    @pytest.mark.asyncio
    async def test_ocr_failure_never_raises_and_records_error(self, tmp_path):
        front_path = _front_image(tmp_path / "front.jpg")

        class _RaisingProvider(SlabOCRProvider):
            async def read_label_fields(self, crop_paths):
                raise RuntimeError("boom")

        evidence = await extract_cover_identity(front_path, provider=_RaisingProvider())

        assert isinstance(evidence, CoverIdentityEvidence)
        assert evidence.error is not None
        assert "RuntimeError" in evidence.error
        assert "boom" not in evidence.error
        assert evidence.response_diagnostics.category == "internal_error"


# ---------------------------------------------------------------------------
# Word-number normalization (table-driven)
# ---------------------------------------------------------------------------

WORD_NUMBER_CASES = [
    ("Number Sixteen", "16"),
    ("Sixteen", "16"),
    ("Number One", "1"),
    ("Twenty", "20"),
    ("Twenty-One", "21"),
    ("Twenty One", "21"),
    ("Ninety-Nine", "99"),
    ("No. Twelve", "12"),
    ("Issue Eight", "8"),
]


class TestWordNumberNormalization:
    @pytest.mark.parametrize("raw,expected", WORD_NUMBER_CASES)
    def test_word_number_to_digits(self, raw, expected):
        assert word_number_to_digits(raw) == expected

    @pytest.mark.parametrize("raw,expected", WORD_NUMBER_CASES)
    def test_normalize_issue_number_converts_word_numbers(self, raw, expected):
        assert normalize_issue_number(raw) == expected

    def test_word_number_to_digits_returns_none_for_non_word_number(self):
        assert word_number_to_digits("300") is None
        assert word_number_to_digits("300N") is None
        assert word_number_to_digits("") is None

    def test_normalize_issue_number_preserves_numeric_variant_suffix(self):
        assert normalize_issue_number("300N") == "300N"
        assert normalize_issue_number("#300") == "300"
        assert normalize_issue_number("No. 608B") == "608B"

    def test_normalize_issue_number_empty_input(self):
        assert normalize_issue_number("") == ""
        assert normalize_issue_number(None) == ""


class TestIssuePrefixStripping:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("#16", "16"),
            ("No. 16", "16"),
            ("Issue #16", "16"),
            ("Number Sixteen", "Sixteen"),
            ("16", "16"),
        ],
    )
    def test_strip_issue_prefix(self, raw, expected):
        assert strip_issue_prefix(raw) == expected


# ---------------------------------------------------------------------------
# Issue-number rescue from cover_date
# ---------------------------------------------------------------------------

class TestIssueNumberRescue:
    @pytest.mark.parametrize(
        "cover_date,expected",
        [
            ("NO. 300", "300"),
            ("#233", "233"),
            ("Number 16", "16"),
            ("May 1988", None),
            ("", None),
        ],
    )
    def test_rescue_issue_number_from_cover_date(self, cover_date, expected):
        assert rescue_issue_number_from_cover_date(cover_date) == expected

    @pytest.mark.asyncio
    async def test_extract_cover_identity_rescues_issue_from_cover_date(self, tmp_path):
        front_path = _front_image(tmp_path / "front.jpg")
        provider = _StubProvider(
            {
                "combined": _result(
                    series_title=("Superman", 0.9),
                    cover_date=("NO. 233", 0.4),
                ),
            }
        )

        evidence = await extract_cover_identity(front_path, provider=provider)

        assert evidence.issue_number == "233"
        assert evidence.cover_date == "NO. 233"

    @pytest.mark.asyncio
    async def test_extract_cover_identity_does_not_rescue_when_issue_number_present(
        self, tmp_path
    ):
        front_path = _front_image(tmp_path / "front.jpg")
        provider = _StubProvider(
            {
                "combined": _result(
                    series_title=("Superman", 0.9),
                    issue_number=("#4", 0.9),
                    cover_date=("NO. 233", 0.4),
                ),
            }
        )

        evidence = await extract_cover_identity(front_path, provider=provider)

        assert evidence.issue_number == "4"


# ---------------------------------------------------------------------------
# Provider selection
# ---------------------------------------------------------------------------

class TestProviderSelection:
    def test_default_provider_selects_lmstudio_with_raw_cover_prompt(self, monkeypatch):
        monkeypatch.setenv("SLAB_OCR_PROVIDER", "lmstudio")

        provider = get_default_cover_identity_ocr_provider()

        assert isinstance(provider, LMStudioSlabOCRProvider)
        assert provider.prompt == RAW_COVER_OCR_PROMPT

    def test_default_provider_selects_openrouter_with_raw_cover_prompt(self, monkeypatch):
        monkeypatch.setenv("SLAB_OCR_PROVIDER", "openrouter")
        monkeypatch.setenv("INTAKE_RAW_OCR_MODEL", "qwen/raw-ocr-test")
        monkeypatch.setattr(settings, "OPENROUTER_API_KEY", "test-key", raising=False)

        provider = get_default_cover_identity_ocr_provider()

        assert isinstance(provider, OpenRouterGemmaSlabOCRProvider)
        assert provider.prompt == RAW_COVER_OCR_PROMPT
        assert provider.model == "qwen/raw-ocr-test"

    def test_default_provider_falls_back_to_stub_without_openrouter_key(self, monkeypatch):
        monkeypatch.setenv("SLAB_OCR_PROVIDER", "openrouter")
        monkeypatch.setattr(settings, "OPENROUTER_API_KEY", None, raising=False)

        from app.services.slab_ocr import LocalStubSlabOCRProvider

        provider = get_default_cover_identity_ocr_provider()

        assert isinstance(provider, LocalStubSlabOCRProvider)


# ---------------------------------------------------------------------------
# OCR-grounded fusion (WO-2026-07-22-A)
# ---------------------------------------------------------------------------


class TestOCRGroundedFusion:
    def test_fusion_flag_defaults_on(self, monkeypatch):
        monkeypatch.delenv("INTAKE_IDENTITY_OCR_FUSION_ENABLED", raising=False)
        assert intake_identity_ocr_fusion_enabled() is True

    @pytest.mark.asyncio
    async def test_flag_off_never_invokes_local_provider(self, monkeypatch, tmp_path):
        monkeypatch.setenv("INTAKE_IDENTITY_OCR_FUSION_ENABLED", "0")
        front_path = _front_image(tmp_path / "front.jpg")
        provider = _StubProvider({"combined": _result(series_title=("Batman", 0.9))})

        class _ForbiddenLocalProvider:
            def read_cover(self, image_path):
                raise AssertionError("local OCR must stay dark while fusion is off")

        evidence = await extract_cover_identity(
            front_path,
            provider=provider,
            local_provider=_ForbiddenLocalProvider(),
        )

        assert evidence.series_title == "Batman"
        assert evidence.ocr_engine == ""
        assert evidence.ocr_regions == []
        assert evidence.field_provenance == {}
        assert evidence.low_trust_fields == ["cover_date"]

    @pytest.mark.asyncio
    async def test_local_fusion_failure_falls_back_to_hosted_identity_read(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("INTAKE_IDENTITY_OCR_FUSION_ENABLED", "1")
        front_path = _front_image(tmp_path / "front.jpg")
        provider = _StubProvider({"combined": _result(series_title=("Batman", 0.9))})

        class _BrokenLocalProvider:
            def read_cover(self, _image_path):
                raise PermissionError("cache unavailable")

        evidence = await extract_cover_identity(
            front_path,
            provider=provider,
            local_provider=_BrokenLocalProvider(),
        )

        assert evidence.series_title == "Batman"
        assert evidence.error is None
        assert evidence.fusion_fallback_reason.startswith("local_ocr_error:PermissionError")

    @pytest.mark.asyncio
    async def test_fusion_carries_ocr_packet_and_verifies_provenance(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("INTAKE_IDENTITY_OCR_FUSION_ENABLED", "1")
        front_path = _front_image(tmp_path / "front.jpg")
        local = _LocalProvider(_local_run())
        provider = _StubProvider({"combined": _fusion_result()})

        evidence = await extract_cover_identity(
            front_path,
            provider=provider,
            local_provider=local,
        )

        assert local.calls == [front_path]
        assert evidence.series_title == "BATMAN"
        assert evidence.issue_number == "16"
        assert evidence.field_provenance == {
            "series_title": "ocr_exact",
            "issue_number": "ocr_normalized",
            "publisher": "visual_only",
            # The VLM claimed ocr_exact, but classic OCR cannot support it.
            "cover_date": "visual_only",
        }
        assert evidence.low_trust_fields == ["publisher", "cover_date"]
        assert evidence.ocr_engine.startswith("rapidocr/3.9.2")
        assert evidence.ocr_latency_ms == 123.4
        assert len(evidence.ocr_regions) == 3
        assert evidence.ocr_regions[1].source_pass == "title_band"
        assert evidence.barcode is not None
        assert evidence.barcode.digits == "1234567890123"

    @pytest.mark.asyncio
    async def test_price_digit_cannot_falsely_ground_issue_number(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("INTAKE_IDENTITY_OCR_FUSION_ENABLED", "1")
        front_path = _front_image(tmp_path / "front.jpg")
        local_run = _local_run()
        local_run.result.regions = [
            OCRRegion(
                text="15c",
                bounding_box=BoundingBox(x=10, y=20, width=50, height=20),
                normalized_bounding_box=BoundingBox(
                    x=0.01, y=0.02, width=0.05, height=0.02
                ),
                confidence=0.95,
                type="price",
                source_pass="title_band",
            )
        ]
        local_run.result.full_text = "15c"
        result = _result(issue_number=("1", 0.9))
        result.raw_payload = {
            "fields": {
                "issue_number": {
                    "text": "1",
                    "confidence": 0.9,
                    "provenance": "ocr_exact",
                }
            }
        }

        evidence = await extract_cover_identity(
            front_path,
            provider=_StubProvider({"combined": result}),
            local_provider=_LocalProvider(local_run),
        )

        assert evidence.issue_number == "1"
        assert evidence.field_provenance["issue_number"] == "visual_only"
        assert "issue_number" in evidence.low_trust_fields

    @pytest.mark.asyncio
    async def test_default_provider_receives_grounded_prompt(self, monkeypatch, tmp_path):
        monkeypatch.setenv("INTAKE_IDENTITY_OCR_FUSION_ENABLED", "1")
        front_path = _front_image(tmp_path / "front.jpg")
        seen = {}
        provider = _StubProvider({"combined": _fusion_result()})

        def factory(*, prompt=None):
            seen["prompt"] = prompt
            return provider

        monkeypatch.setattr(
            "app.services.cover_identity_ocr.get_default_cover_identity_ocr_provider",
            factory,
        )

        await extract_cover_identity(
            front_path,
            local_provider=_LocalProvider(_local_run()),
        )

        prompt = seen["prompt"]
        assert prompt.startswith(OCR_GROUNDED_RAW_COVER_PROMPT)
        assert '"source_pass": "title_band"' in prompt
        assert '"digits": "1234567890123"' in prompt
        assert "rapidocr/3.9.2+onnxruntime/1.27.0" in prompt

    def test_pre_wo_evidence_payload_still_parses_and_round_trips(self):
        payload = {
            "series_title": "Batman",
            "issue_number": "608",
            "publisher": "DC",
            "cover_date": "",
            "cover_price": "$2.25",
            "variant_notes": "Direct Sales",
            "raw_lines": ["BATMAN", "608"],
            "field_confidence": {"series_title": 0.9},
            "mode_used": "full_plus_title_band",
            "low_trust_fields": ["cover_date"],
            "error": None,
        }

        evidence = CoverIdentityEvidence.model_validate(payload)

        assert evidence.series_title == payload["series_title"]
        assert evidence.issue_number == payload["issue_number"]
        assert evidence.ocr_engine == ""
        assert evidence.ocr_regions == []
        assert evidence.ocr_latency_ms == 0.0
        assert evidence.barcode is None
        assert evidence.field_provenance == {}


class TestProviderPromptParametrization:
    """The prompt seam: cover identity swaps the prompt, slab keeps its default."""

    def _ocr_response_json(self) -> dict:
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "fields": {
                                    "series_title": {"text": "Batman", "confidence": 0.9},
                                    "issue_number": {"text": "#608", "confidence": 0.8},
                                },
                                "raw_lines": ["BATMAN", "#608"],
                                "confidence": 0.85,
                            }
                        )
                    }
                }
            ]
        }

    @pytest.mark.asyncio
    async def test_openrouter_cover_identity_uses_raw_cover_prompt(self, tmp_path):
        image_path = _front_image(tmp_path / "front.jpg")
        seen: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content.decode("utf-8"))
            seen["prompt"] = payload["messages"][0]["content"][0]["text"]
            return httpx.Response(200, json=self._ocr_response_json())

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = OpenRouterGemmaSlabOCRProvider(
                api_key="test-key",
                client=client,
                prompt=RAW_COVER_OCR_PROMPT,
            )
            evidence = await extract_cover_identity(image_path, provider=provider)

        assert seen["prompt"] == RAW_COVER_OCR_PROMPT
        assert "raw comic book cover" in seen["prompt"]
        assert evidence.series_title == "Batman"
        assert evidence.issue_number == "608"

    @pytest.mark.asyncio
    async def test_lmstudio_cover_identity_uses_raw_cover_prompt(self, tmp_path):
        image_path = _front_image(tmp_path / "front.jpg")
        seen: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": "qwen/qwen3-vl-8b"}]})
            payload = json.loads(request.content.decode("utf-8"))
            seen["prompt"] = payload["messages"][0]["content"][0]["text"]
            return httpx.Response(200, json=self._ocr_response_json())

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = LMStudioSlabOCRProvider(
                base_url="http://lmstudio.test/v1",
                client=client,
                prompt=RAW_COVER_OCR_PROMPT,
            )
            evidence = await extract_cover_identity(image_path, provider=provider)

        assert seen["prompt"] == RAW_COVER_OCR_PROMPT
        assert evidence.series_title == "Batman"
        assert evidence.issue_number == "608"

    @pytest.mark.asyncio
    async def test_openrouter_slab_path_still_uses_slab_prompt_by_default(self, tmp_path):
        image_path = _front_image(tmp_path / "label.jpg")
        seen: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content.decode("utf-8"))
            seen["prompt"] = payload["messages"][0]["content"][0]["text"]
            return httpx.Response(200, json=self._ocr_response_json())

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = OpenRouterGemmaSlabOCRProvider(api_key="test-key", client=client)
            await provider.read_label_fields({"grade": image_path})

        assert seen["prompt"] == _SLAB_OCR_PROMPT
        assert "CGC/CBCS/PGX comic slab label" in seen["prompt"]

    @pytest.mark.asyncio
    async def test_lmstudio_slab_path_still_uses_slab_prompt_by_default(self, tmp_path):
        image_path = _front_image(tmp_path / "label.jpg")
        seen: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": "qwen/qwen3-vl-8b"}]})
            payload = json.loads(request.content.decode("utf-8"))
            seen["prompt"] = payload["messages"][0]["content"][0]["text"]
            return httpx.Response(200, json=self._ocr_response_json())

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = LMStudioSlabOCRProvider(
                base_url="http://lmstudio.test/v1",
                client=client,
            )
            await provider.read_label_fields({"grade": image_path})

        assert seen["prompt"] == _SLAB_OCR_PROMPT
        assert "CGC/CBCS/PGX comic slab label" in seen["prompt"]


class TestCoverPriceIsNotTheIssueNumber:
    """Robert, 13 Nov 2026: three Amazing Spider-Man covers were named #12, #1270 and #12-62. The corner box prints
    the price (12 cents) above the issue number; OCR drops the cent sign and the price was read as (part of) the issue."""

    @pytest.mark.parametrize(
        "issue,price,tokens,expected",
        [
            ("12", "12\u00a2", ["12", "72", "12", "72"], "72"),      # 11 Nov bfcad64d, ASM #72
            ("1270", "12\u00a2", ["12", "70", "1270"], "70"),        # 13 Nov phone 8177c7bd, ASM #70
            ("12-62", "12\u00a2", ["12", "62"], "62"),               # 13 Nov web c0572db0, ASM #62
            ("12 62", "12c", ["12", "62"], "62"),
            ("25", "25 cents", ["25", "101"], "101"),
            ("72", "12\u00a2", ["12", "72"], "72"),                  # already right
            ("12", "12\u00a2", ["12", "12"], "12"),                  # a real #12 at 12 cents
            ("120", "12\u00a2", ["12", "120"], "120"),               # a real #120: no separate "0" was read
            ("12", "12\u00a2", ["12", "72", "5"], "12"),             # two other numbers: ambiguous, left alone
            ("12", "", ["12", "72"], "12"),                          # no price read: left alone
            ("12", "$1.25", ["12", "72"], "12"),                     # not a cents price: left alone
            ("", "12\u00a2", ["12", "72"], ""),
        ],
    )
    def test_separate_cover_price_from_issue(self, issue, price, tokens, expected):
        assert separate_cover_price_from_issue(issue, price, tokens) == expected

    @pytest.mark.asyncio
    async def test_fusion_read_drops_the_price_from_a_merged_issue(self, monkeypatch, tmp_path):
        monkeypatch.setenv("INTAKE_IDENTITY_OCR_FUSION_ENABLED", "1")
        front_path = _front_image(tmp_path / "front.jpg")
        local_run = _local_run()

        def region(text, kind, x):
            return OCRRegion(text=text, bounding_box=BoundingBox(x=x, y=90, width=50, height=30),
                             normalized_bounding_box=BoundingBox(x=x / 1000, y=0.09, width=0.05, height=0.03),
                             confidence=0.999, type=kind, source_pass="full_cover")

        local_run.result.regions = [region("12", "issue", 60), region("70", "issue", 110), region("1270", "issue", 57),
                                    region("MAR", "title", 120)]
        local_run.result.full_text = "12\n70\n1270\nMAR"
        result = _result(issue_number=("1270", 0.99), cover_price=("12\u00a2", 0.99))
        result.raw_payload = {"fields": {"issue_number": {"text": "1270", "confidence": 0.99, "provenance": "ocr_exact"},
                                         "cover_price": {"text": "12\u00a2", "confidence": 0.99, "provenance": "ocr_normalized"}}}

        evidence = await extract_cover_identity(
            front_path, provider=_StubProvider({"combined": result}), local_provider=_LocalProvider(local_run),
        )

        assert evidence.issue_number == "70"
        assert evidence.cover_price == "12\u00a2"
        assert evidence.field_provenance["issue_number"] == "ocr_exact"
