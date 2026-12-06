import json
from pathlib import Path

import httpx
import pytest
from PIL import Image

from app.core.config import settings
from app.services.slab_ocr import (
    LMStudioSlabOCRProvider,
    get_default_slab_ocr_provider,
)


@pytest.fixture(autouse=True)
def _clear_lmstudio_env(monkeypatch):
    monkeypatch.delenv("SLAB_OCR_PROVIDER", raising=False)
    monkeypatch.delenv("SLAB_OCR_LMSTUDIO_MODEL", raising=False)
    monkeypatch.delenv("LMSTUDIO_BASE_URL", raising=False)
    monkeypatch.setattr(settings, "SLAB_OCR_PROVIDER", "openrouter", raising=False)
    monkeypatch.setattr(settings, "SLAB_OCR_LMSTUDIO_MODEL", "", raising=False)
    monkeypatch.setattr(settings, "LMSTUDIO_BASE_URL", "http://localhost:1234/v1", raising=False)


def _test_image(path: Path) -> Path:
    Image.new("RGB", (96, 128), color=(240, 240, 240)).save(path, "JPEG")
    return path


def test_default_provider_selects_lmstudio_from_env(monkeypatch):
    monkeypatch.setenv("SLAB_OCR_PROVIDER", "lmstudio")

    provider = get_default_slab_ocr_provider()

    assert isinstance(provider, LMStudioSlabOCRProvider)


@pytest.mark.asyncio
async def test_lmstudio_discovers_qwen3_vl_and_parses_result(tmp_path):
    image_path = _test_image(tmp_path / "label.jpg")
    seen: dict[str, object] = {}
    qwen_id = "mlx-community/Qwen3-VL-8B-Instruct-4bit"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "some-other-loaded-model"},
                        {"id": qwen_id},
                    ]
                },
            )
        if request.url.path == "/v1/chat/completions":
            payload = json.loads(request.content.decode("utf-8"))
            seen["model"] = payload["model"]
            seen["has_auth"] = "authorization" in request.headers
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "fields": {
                                            "cert_no": {
                                                "text": "1234567890",
                                                "confidence": 0.91,
                                            },
                                            "grade": {"text": "4.0", "confidence": 0.88},
                                            "page_quality": {
                                                "text": "Cream to Off-White Pages",
                                                "confidence": 0.72,
                                            },
                                            "restoration": {
                                                "text": "Universal",
                                                "confidence": 0.65,
                                            },
                                            "variant_notes": {
                                                "text": "Canadian edition",
                                                "confidence": 0.55,
                                            },
                                        },
                                        "raw_lines": [
                                            "CGC Universal Grade",
                                            "Action Comics #168",
                                            "Cert #1234567890",
                                        ],
                                        "confidence": 0.82,
                                    }
                                )
                            }
                        }
                    ]
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = LMStudioSlabOCRProvider(
            base_url="http://lmstudio.test",
            client=client,
        )

        result = await provider.read_label_fields({"label_band": image_path})

    assert result.error is None
    assert result.model == qwen_id
    assert seen["model"] == qwen_id
    assert seen["has_auth"] is False
    assert result.fields["cert_no"].text == "1234567890"
    assert result.fields["grade"].text == "4.0"
    assert result.fields["page_quality"].text == "Cream to Off-White Pages"
    assert result.fields["restoration"].text == "Universal"
    assert result.fields["variant_notes"].text == "Canadian edition"
    assert result.raw_lines == [
        "CGC Universal Grade",
        "Action Comics #168",
        "Cert #1234567890",
    ]
    assert result.confidence == pytest.approx(0.82)


@pytest.mark.asyncio
async def test_lmstudio_falls_back_to_first_loaded_model(tmp_path):
    image_path = _test_image(tmp_path / "label.jpg")
    first_model_id = "local-vision-model"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": first_model_id}]})
        if request.url.path == "/v1/chat/completions":
            payload = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "cert_no": "9876543210",
                                        "grade": "5.5",
                                        "page_quality": "Off-White Pages",
                                        "restoration": "",
                                        "variant_notes": ["Newsstand"],
                                        "raw_lines": ["9876543210", "5.5"],
                                    }
                                )
                            }
                        }
                    ]
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = LMStudioSlabOCRProvider(
            base_url="http://lmstudio.test/v1",
            client=client,
        )

        result = await provider.read_label_fields({"full": image_path})

    assert result.error is None
    assert result.model == first_model_id
    assert result.fields["cert_no"].text == "9876543210"
    assert result.fields["variant_notes"].text == "Newsstand"


@pytest.mark.asyncio
async def test_lmstudio_unreachable_returns_clean_error(tmp_path):
    image_path = _test_image(tmp_path / "label.jpg")

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = LMStudioSlabOCRProvider(
            base_url="http://lmstudio.test/v1",
            client=client,
        )

        result = await provider.read_label_fields({"full": image_path})

    assert result.model == "lmstudio"
    assert result.error is not None
    assert result.error.startswith("lmstudio_unreachable:")


@pytest.mark.asyncio
async def test_lmstudio_no_loaded_models_returns_clean_error(tmp_path):
    image_path = _test_image(tmp_path / "label.jpg")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": []})
        raise AssertionError("chat endpoint should not be called without a model")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = LMStudioSlabOCRProvider(
            base_url="http://lmstudio.test/v1",
            client=client,
        )

        result = await provider.read_label_fields({"full": image_path})

    assert result.model == "lmstudio"
    assert result.error == "lmstudio_no_models_loaded"
