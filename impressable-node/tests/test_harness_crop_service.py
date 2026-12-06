"""Tests for the current lightweight harness CropService."""

from PIL import Image

from app.harness.crop_service import (
    CropArtifact,
    CropService,
    CropVariant,
    _extract_roi_crop,
)
from app.models.premium import ViewSlot


def _image(width: int = 400, height: int = 600) -> Image.Image:
    return Image.new("RGB", (width, height), color=(200, 180, 160))


def test_extract_registers_crop_artifact_with_source_metadata():
    service = CropService()
    image = _image(300, 450)

    artifact = service.extract(
        image,
        [30.0, 40.0, 60.0, 50.0],
        ViewSlot.FRONT_FLAT,
    )

    assert isinstance(artifact, CropArtifact)
    assert artifact.key
    assert artifact.image_width == 300
    assert artifact.image_height == 450
    assert artifact.view == ViewSlot.FRONT_FLAT
    assert service.get(artifact.key) is artifact


def test_wide_variant_uses_more_context_than_standard_variant():
    service = CropService()
    image = _image(800, 1200)
    bbox = [200.0, 300.0, 100.0, 80.0]

    standard = service.extract(image, bbox, ViewSlot.FRONT_FLAT, CropVariant.STANDARD)
    wide = service.extract(image, bbox, ViewSlot.FRONT_FLAT, CropVariant.WIDE)

    assert wide.context_ratio > standard.context_ratio
    assert wide.image.width >= standard.image.width
    assert wide.image.height >= standard.image.height


def test_extract_roi_crop_clamps_to_image_and_enforces_minimum_size():
    image = _image(100, 100)

    edge_crop = _extract_roi_crop(image, [90.0, 90.0, 20.0, 20.0], context_ratio=0.5)
    tiny_crop = _extract_roi_crop(image, [50.0, 50.0, 2.0, 2.0], context_ratio=0.0)

    assert edge_crop.width <= 100
    assert edge_crop.height <= 100
    assert tiny_crop.width >= 64
    assert tiny_crop.height >= 64


def test_extract_many_and_clear_manage_in_memory_store():
    service = CropService()
    image = _image()

    artifacts = service.extract_many(
        image,
        [[0.0, 0.0, 40.0, 40.0], [80.0, 90.0, 30.0, 50.0]],
        ViewSlot.BACK_FLAT,
    )

    assert len(artifacts) == 2
    assert len(service) == 2
    service.clear()
    assert len(service) == 0


def test_run_tracking_discards_only_crops_created_in_that_context():
    service = CropService()
    image = _image()
    retained = service.extract(image, [0.0, 0.0, 40.0, 40.0], ViewSlot.FRONT_FLAT)

    token = service.begin_run_tracking()
    first = service.extract(image, [50.0, 50.0, 40.0, 40.0], ViewSlot.FRONT_FLAT)
    second = service.extract(image, [100.0, 100.0, 40.0, 40.0], ViewSlot.FRONT_FLAT)
    service.finish_run_tracking(token)

    assert service.get(retained.key) is retained
    assert service.get(first.key) is None
    assert service.get(second.key) is None
    assert len(service) == 1
