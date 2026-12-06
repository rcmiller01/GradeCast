import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from app.services import local_ocr
from app.services.local_ocr import BarcodeDecode, RapidOCRProvider
from app.services.ocr_providers import extract_text


class _MockEngine:
    def __init__(self):
        self.sizes = []

    def __call__(self, image):
        self.sizes.append(image.size)
        return SimpleNamespace(
            txts=("BATMAN", "Number Sixteen"),
            boxes=(
                ((10, 12), (210, 12), (210, 72), (10, 72)),
                ((300, 20), (470, 20), (470, 55), (300, 55)),
            ),
            scores=(0.98, 0.91),
        )


def _image(path: Path, *, size=(800, 1200)) -> Path:
    Image.new("RGB", size, color=(235, 235, 235)).save(path, "JPEG")
    return path


def test_mocked_engine_two_pass_round_trip_and_barcode(monkeypatch, tmp_path):
    engine = _MockEngine()
    provider = RapidOCRProvider(
        engine=engine,
        engine_identity="rapidocr/mock+onnxruntime/mock;models_sha256=abc",
        max_side=1280,
    )
    monkeypatch.setattr(
        RapidOCRProvider,
        "_decode_barcode",
        staticmethod(
            lambda image: BarcodeDecode("EAN13", "1234567890123", "bottom_band")
        ),
    )

    run = provider.read_cover(_image(tmp_path / "front.jpg"))

    assert engine.sizes == [(800, 1200), (800, 360)]
    assert len(run.result.regions) == 4
    assert {region.source_pass for region in run.result.regions} == {
        "full_cover",
        "title_band",
    }
    assert run.result.full_text.count("BATMAN") == 2
    first_box = run.result.regions[0].normalized_bounding_box
    assert first_box is not None
    assert first_box.x == pytest.approx(10 / 800)
    assert first_box.y == pytest.approx(12 / 1200)
    assert run.barcode == BarcodeDecode("EAN13", "1234567890123", "bottom_band")
    assert run.engine_identity.startswith("rapidocr/mock")
    assert run.latency_ms >= 0


def test_long_side_resize_bounds_both_passes(tmp_path):
    engine = _MockEngine()
    provider = RapidOCRProvider(engine=engine, engine_identity="mock", max_side=600)

    provider.read_cover(_image(tmp_path / "large.jpg", size=(1000, 2000)))

    assert engine.sizes == [(300, 600), (300, 180)]


@pytest.mark.asyncio
async def test_extract_text_registers_rapidocr_provider(monkeypatch):
    expected = local_ocr.OCRResult(full_text="BATMAN", regions=[], confidence=0.9)

    class _Provider:
        def read_bytes(self, image_bytes):
            assert image_bytes == b"image"
            return expected

    monkeypatch.setattr(local_ocr, "get_local_ocr_provider", lambda: _Provider())

    actual = await extract_text(b"image", provider="rapidocr")

    assert actual is expected


def test_engine_configuration_forces_cpu_only(monkeypatch, tmp_path):
    paths = {}
    for spec in local_ocr.MODEL_SPECS:
        path = tmp_path / spec.filename
        path.touch()
        paths[spec.filename] = path
    seen = {}

    class _Factory:
        def __init__(self, *, params):
            seen.update(params)

    import rapidocr

    monkeypatch.setattr(rapidocr, "RapidOCR", _Factory)
    monkeypatch.setattr(
        local_ocr,
        "ensure_model_bundle",
        lambda cache: (paths, "0" * 64),
    )
    provider = RapidOCRProvider(cache_dir=tmp_path)

    provider._get_engine()

    assert seen["EngineConfig.onnxruntime.use_cuda"] is False
    assert seen["EngineConfig.onnxruntime.use_dml"] is False
    assert seen["EngineConfig.onnxruntime.use_cann"] is False
    assert seen["EngineConfig.onnxruntime.use_coreml"] is False
    assert seen["Det.limit_type"] == "max"
    assert seen["Global.max_side_len"] == 1280


def test_model_bundle_is_hash_verified_and_reused(monkeypatch, tmp_path):
    expected_bytes = b"verified-model"
    expected_sha = hashlib.sha256(expected_bytes).hexdigest()
    spec = local_ocr._ModelSpec(
        "model.onnx", "https://invalid.test/model", expected_sha
    )
    monkeypatch.setattr(local_ocr, "MODEL_SPECS", (spec,))
    downloads = []

    def materialize(_spec, destination):
        downloads.append(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(expected_bytes)

    monkeypatch.setattr(local_ocr, "_download_verified", materialize)
    (tmp_path / spec.filename).write_bytes(b"corrupt")

    first_paths, first_bundle_sha = local_ocr.ensure_model_bundle(tmp_path)
    second_paths, second_bundle_sha = local_ocr.ensure_model_bundle(tmp_path)

    assert downloads == [tmp_path / spec.filename]
    assert first_paths == second_paths
    assert first_bundle_sha == second_bundle_sha
    assert local_ocr._sha256(first_paths[spec.filename]) == expected_sha


def test_barcode_absence_is_normal(monkeypatch):
    monkeypatch.setitem(__import__("sys").modules, "zxingcpp", None)
    image = Image.new("RGB", (100, 200), color="white")

    assert RapidOCRProvider._decode_barcode(image) is None


@pytest.mark.slow
@pytest.mark.skipif(
    os.getenv("RUN_LIVE_RAPIDOCR_SMOKE") != "1",
    reason="set RUN_LIVE_RAPIDOCR_SMOKE=1 to initialize the local model",
)
def test_live_rapidocr_two_pass_smoke():
    image = Path(
        "../data/bulk_import_staging/mycomicshop_raw_pairs_smoke_20260709/"
        "images/Batman_(1940)_608B_FN_VF_7.0_25/front.jpg"
    )
    run = RapidOCRProvider().read_cover(image)
    assert run.result.regions
    assert run.engine_identity.startswith("rapidocr/3.9.2+onnxruntime/1.27.0;")
    assert {region.source_pass for region in run.result.regions} == {
        "full_cover",
        "title_band",
    }
