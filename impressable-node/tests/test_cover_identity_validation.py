import json
from pathlib import Path
from typing import Mapping

import httpx
import pytest
from PIL import Image

from app.core.config import settings
from app.services.cover_identity_validation import (
    IDENTITY_MATCH_ELEMENTS,
    IDENTITY_VALIDATION_PROMPT,
    IdentityMatchVerdict,
    get_default_identity_validation_provider,
    identity_match_min_confidence,
    validate_identity_against_reference,
)
from app.services.slab_ocr import (
    LMStudioSlabOCRProvider,
    LocalStubSlabOCRProvider,
    OpenRouterGemmaSlabOCRProvider,
    SlabOCRProvider,
    SlabOCRResult,
)


def _image(path: Path, *, color=(200, 200, 200)) -> Path:
    Image.new("RGB", (400, 600), color=color).save(path, "JPEG")
    return path


class _RecordingProvider(SlabOCRProvider):
    """Records the crop_paths mapping it was called with and returns a scripted result."""

    def __init__(self, result: SlabOCRResult):
        self.result = result
        self.calls: list[Mapping[str, "str | Path"]] = []

    async def read_label_fields(self, crop_paths: Mapping[str, "str | Path"]) -> SlabOCRResult:
        self.calls.append(dict(crop_paths))
        return self.result


def _verdict_result(**payload) -> SlabOCRResult:
    from app.services.slab_ocr import parse_slab_ocr_payload

    return parse_slab_ocr_payload(payload)


# ---------------------------------------------------------------------------
# SlabOCRResult.raw_payload passthrough (the shared transport extension this
# module relies on for a non-OCR-shaped response)
# ---------------------------------------------------------------------------

class TestRawPayloadPassthrough:
    def test_parse_slab_ocr_payload_preserves_full_payload(self):
        from app.services.slab_ocr import parse_slab_ocr_payload

        payload = {
            "verdict": "same_issue",
            "confidence": 0.9,
            "matched_elements": ["cover_art"],
            "mismatch_reasons": [],
        }

        result = parse_slab_ocr_payload(payload)

        assert result.raw_payload == payload
        # Existing OCR-shaped fields are unaffected — no "fields" key present.
        assert result.fields == {}

    def test_parse_slab_ocr_payload_still_populates_ocr_fields_as_before(self):
        from app.services.slab_ocr import parse_slab_ocr_payload

        payload = {
            "fields": {"cert_no": {"text": "1234567890", "confidence": 0.9}},
            "raw_lines": ["CGC", "1234567890"],
            "confidence": 0.8,
        }

        result = parse_slab_ocr_payload(payload)

        assert result.fields["cert_no"].text == "1234567890"
        assert result.raw_payload == payload


# ---------------------------------------------------------------------------
# Two-image transport shape
# ---------------------------------------------------------------------------

class TestTwoImageTransport:
    @pytest.mark.asyncio
    async def test_both_images_passed_with_labeled_keys(self, tmp_path):
        front = _image(tmp_path / "front.jpg")
        reference = _image(tmp_path / "reference.jpg")
        provider = _RecordingProvider(_verdict_result(verdict="same_issue", confidence=0.9))

        await validate_identity_against_reference(front, reference, provider=provider)

        assert len(provider.calls) == 1
        crop_paths = provider.calls[0]
        assert set(crop_paths.keys()) == {"user_photo", "clean_reference_cover"}
        assert Path(crop_paths["user_photo"]) == front
        assert Path(crop_paths["clean_reference_cover"]) == reference

    def test_prompt_instructs_ignoring_wear_and_condition(self):
        lowered = IDENTITY_VALIDATION_PROMPT.lower()
        assert "wear" in lowered
        assert "must never count against a match" in lowered
        assert "condition" in lowered

    def test_prompt_labels_images_user_photo_and_clean_reference(self):
        assert '"user photo"' in IDENTITY_VALIDATION_PROMPT
        assert '"clean reference cover"' in IDENTITY_VALIDATION_PROMPT


# ---------------------------------------------------------------------------
# Verdict parsing
# ---------------------------------------------------------------------------

class TestVerdictParsing:
    @pytest.mark.asyncio
    async def test_same_issue_verdict_parsed(self, tmp_path):
        front = _image(tmp_path / "front.jpg")
        reference = _image(tmp_path / "reference.jpg")
        provider = _RecordingProvider(
            _verdict_result(
                verdict="same_issue",
                confidence=0.92,
                matched_elements=["logo_trade_dress", "cover_art", "issue_number"],
                mismatch_reasons=[],
            )
        )

        verdict = await validate_identity_against_reference(front, reference, provider=provider)

        assert isinstance(verdict, IdentityMatchVerdict)
        assert verdict.verdict == "same_issue"
        assert verdict.confidence == pytest.approx(0.92)
        assert verdict.matched_elements == ["logo_trade_dress", "cover_art", "issue_number"]
        assert verdict.mismatch_reasons == []
        assert verdict.error is None

    @pytest.mark.asyncio
    async def test_different_issue_verdict_parsed(self, tmp_path):
        front = _image(tmp_path / "front.jpg")
        reference = _image(tmp_path / "reference.jpg")
        provider = _RecordingProvider(
            _verdict_result(
                verdict="different_issue",
                confidence=0.85,
                matched_elements=[],
                mismatch_reasons=["cover art does not match", "issue number differs"],
            )
        )

        verdict = await validate_identity_against_reference(front, reference, provider=provider)

        assert verdict.verdict == "different_issue"
        assert verdict.mismatch_reasons == ["cover art does not match", "issue number differs"]

    @pytest.mark.asyncio
    async def test_uncertain_verdict_parsed(self, tmp_path):
        front = _image(tmp_path / "front.jpg")
        reference = _image(tmp_path / "reference.jpg")
        provider = _RecordingProvider(
            _verdict_result(verdict="uncertain", confidence=0.4, mismatch_reasons=["glare on cover"])
        )

        verdict = await validate_identity_against_reference(front, reference, provider=provider)

        assert verdict.verdict == "uncertain"

    @pytest.mark.asyncio
    async def test_unrecognized_verdict_string_normalizes_to_uncertain(self, tmp_path):
        front = _image(tmp_path / "front.jpg")
        reference = _image(tmp_path / "reference.jpg")
        provider = _RecordingProvider(_verdict_result(verdict="maybe_kinda", confidence=0.5))

        verdict = await validate_identity_against_reference(front, reference, provider=provider)

        assert verdict.verdict == "uncertain"

    @pytest.mark.asyncio
    async def test_matched_elements_filtered_to_known_set(self, tmp_path):
        front = _image(tmp_path / "front.jpg")
        reference = _image(tmp_path / "reference.jpg")
        provider = _RecordingProvider(
            _verdict_result(
                verdict="same_issue",
                confidence=0.9,
                matched_elements=["cover_art", "made_up_element", "price_box"],
            )
        )

        verdict = await validate_identity_against_reference(front, reference, provider=provider)

        assert verdict.matched_elements == ["cover_art", "price_box"]
        for element in verdict.matched_elements:
            assert element in IDENTITY_MATCH_ELEMENTS

    @pytest.mark.asyncio
    async def test_missing_payload_defaults_to_uncertain_local_stub(self, tmp_path):
        front = _image(tmp_path / "front.jpg")
        reference = _image(tmp_path / "reference.jpg")

        verdict = await validate_identity_against_reference(
            front, reference, provider=LocalStubSlabOCRProvider()
        )

        assert verdict.verdict == "uncertain"
        assert verdict.confidence == 0.0


# ---------------------------------------------------------------------------
# Error handling — never raises, never blocks the caller
# ---------------------------------------------------------------------------

class TestErrorHandling:
    @pytest.mark.asyncio
    async def test_provider_exception_returns_uncertain_with_error(self, tmp_path):
        front = _image(tmp_path / "front.jpg")
        reference = _image(tmp_path / "reference.jpg")

        class _RaisingProvider(SlabOCRProvider):
            async def read_label_fields(self, crop_paths):
                raise RuntimeError("boom")

        verdict = await validate_identity_against_reference(
            front, reference, provider=_RaisingProvider()
        )

        assert verdict.verdict == "uncertain"
        assert verdict.error is not None
        assert "RuntimeError" in verdict.error
        assert "boom" not in verdict.error
        assert verdict.response_diagnostics.category == "internal_error"

    @pytest.mark.asyncio
    async def test_provider_transport_error_surfaces_on_verdict_not_raised(self, tmp_path):
        front = _image(tmp_path / "front.jpg")
        reference = _image(tmp_path / "reference.jpg")
        # LMStudioSlabOCRProvider itself never raises — transport failures
        # are caught internally and returned as SlabOCRResult(error=...).
        provider = LMStudioSlabOCRProvider(base_url="http://unreachable.invalid:1", model="x")

        verdict = await validate_identity_against_reference(front, reference, provider=provider)

        assert verdict.error is not None
        assert verdict.verdict == "uncertain"


# ---------------------------------------------------------------------------
# Confidence floor
# ---------------------------------------------------------------------------

class TestConfidenceFloor:
    def test_default_confidence_floor_is_point_seven(self, monkeypatch):
        monkeypatch.delenv("IDENTITY_MATCH_MIN_CONFIDENCE", raising=False)
        assert identity_match_min_confidence() == pytest.approx(0.7)

    def test_confidence_floor_reads_env_override(self, monkeypatch):
        monkeypatch.setenv("IDENTITY_MATCH_MIN_CONFIDENCE", "0.85")
        assert identity_match_min_confidence() == pytest.approx(0.85)

    def test_confidence_floor_falls_back_on_bad_env_value(self, monkeypatch):
        monkeypatch.setenv("IDENTITY_MATCH_MIN_CONFIDENCE", "not-a-number")
        assert identity_match_min_confidence() == pytest.approx(0.7)


# ---------------------------------------------------------------------------
# Provider selection (mirrors cover_identity_ocr's provider-selection tests)
# ---------------------------------------------------------------------------

class TestProviderSelection:
    def test_default_provider_selects_lmstudio_with_identity_prompt(self, monkeypatch):
        monkeypatch.setenv("SLAB_OCR_PROVIDER", "lmstudio")

        provider = get_default_identity_validation_provider()

        assert isinstance(provider, LMStudioSlabOCRProvider)
        assert provider.prompt == IDENTITY_VALIDATION_PROMPT

    def test_default_provider_selects_openrouter_with_identity_prompt(self, monkeypatch):
        monkeypatch.setenv("SLAB_OCR_PROVIDER", "openrouter")
        monkeypatch.setattr(settings, "OPENROUTER_API_KEY", "test-key", raising=False)

        provider = get_default_identity_validation_provider()

        assert isinstance(provider, OpenRouterGemmaSlabOCRProvider)
        assert provider.prompt == IDENTITY_VALIDATION_PROMPT

    def test_default_provider_falls_back_to_stub_without_openrouter_key(self, monkeypatch):
        monkeypatch.setenv("SLAB_OCR_PROVIDER", "openrouter")
        monkeypatch.setattr(settings, "OPENROUTER_API_KEY", None, raising=False)

        provider = get_default_identity_validation_provider()

        assert isinstance(provider, LocalStubSlabOCRProvider)


class TestLiveTransportPromptWiring:
    """Confirms the identity prompt actually reaches the HTTP payload (mocked transport)."""

    def _verdict_response_json(self) -> dict:
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "verdict": "same_issue",
                                "confidence": 0.88,
                                "matched_elements": ["cover_art", "logo_trade_dress"],
                                "mismatch_reasons": [],
                            }
                        )
                    }
                }
            ]
        }

    @pytest.mark.asyncio
    async def test_lmstudio_transport_sends_identity_prompt_and_both_images(self, tmp_path):
        front = _image(tmp_path / "front.jpg")
        reference = _image(tmp_path / "reference.jpg")
        seen: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": "qwen/qwen3-vl-8b"}]})
            payload = json.loads(request.content.decode("utf-8"))
            content = payload["messages"][0]["content"]
            seen["prompt"] = content[0]["text"]
            seen["image_count"] = sum(1 for item in content if item.get("type") == "image_url")
            return httpx.Response(200, json=self._verdict_response_json())

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = LMStudioSlabOCRProvider(
                base_url="http://lmstudio.test/v1",
                client=client,
                prompt=IDENTITY_VALIDATION_PROMPT,
            )
            verdict = await validate_identity_against_reference(front, reference, provider=provider)

        assert seen["prompt"] == IDENTITY_VALIDATION_PROMPT
        assert seen["image_count"] == 2
        assert verdict.verdict == "same_issue"
        assert verdict.confidence == pytest.approx(0.88)
