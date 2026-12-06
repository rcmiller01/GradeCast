"""Tests for the DINO clean-reference anomaly proposal scaffold."""

from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from app.services.dino_reference_anomaly import (
    DINO_REFERENCE_CLASS_ID,
    DINO_REFERENCE_CLASS_NAME,
    DINO_REFERENCE_PROPOSAL_SOURCE,
    DINOEmbedding,
    DINOPreparedImage,
    DINOReferenceAnomalyConfig,
    DINOReferenceAnomalyService,
    get_dino_reference_anomaly_service,
    reset_dino_reference_anomaly_service,
)


def _save_image(path, size=(120, 180)):
    Image.new("RGB", size, (128, 128, 128)).save(path, "JPEG")


def _embedding(patches, *, grid_hw=(2, 2)):
    return DINOEmbedding(
        cls=np.zeros(2, dtype=np.float32),
        patches=np.asarray(patches, dtype=np.float32),
        grid_hw=grid_hw,
        input_hw=(32, 32),
    )


def test_disabled_service_returns_empty_without_touching_paths():
    svc = DINOReferenceAnomalyService(
        DINOReferenceAnomalyConfig(enabled=False),
    )

    result = asyncio.run(svc.propose("/missing/scan.jpg", "/missing/ref.jpg"))

    assert result.enabled is False
    assert result.status == "disabled"
    assert result.proposals == []


def test_enabled_service_requires_reference(tmp_path):
    scan = tmp_path / "scan.jpg"
    scan.write_bytes(b"scan")
    svc = DINOReferenceAnomalyService(
        DINOReferenceAnomalyConfig(enabled=True),
    )

    result = asyncio.run(svc.propose(scan))

    assert result.enabled is True
    assert result.status == "missing_reference"
    assert result.proposal_count == 0


def test_enabled_service_runs_model_tile_inference_when_tiles_omitted(tmp_path, monkeypatch):
    scan = tmp_path / "scan.jpg"
    reference = tmp_path / "reference.jpg"
    scan.write_bytes(b"scan")
    reference.write_bytes(b"reference")
    svc = DINOReferenceAnomalyService(
        DINOReferenceAnomalyConfig(enabled=True),
    )

    def fake_infer_tiles(scan_path, reference_path):
        assert scan_path == scan
        assert reference_path == reference
        return [
            {"tile_index": 1, "box": (0.10, 0.10, 0.30, 0.30), "score": 0.91, "percentile": 96},
        ]

    monkeypatch.setattr(svc, "_infer_tiles_sync", fake_infer_tiles)

    result = asyncio.run(svc.propose(scan, reference))

    assert result.status == "ok"
    assert result.proposal_count == 1
    assert result.proposals[0].source == DINO_REFERENCE_PROPOSAL_SOURCE
    assert result.metadata["dino_tile_heat_map"] == [
        {
            "tile_index": 1,
            "box": [0.1, 0.1, 0.3, 0.3],
            "score": 0.91,
            "percentile": 96.0,
        }
    ]


def test_component_proposals_merge_overlapping_tiles_and_cap(tmp_path):
    scan = tmp_path / "scan.jpg"
    reference = tmp_path / "reference.jpg"
    scan.write_bytes(b"scan")
    reference.write_bytes(b"reference")
    svc = DINOReferenceAnomalyService(
        DINOReferenceAnomalyConfig(
            enabled=True,
            min_percentile=75,
            max_proposals_per_view=2,
            component_min_overlap=0.45,
        )
    )

    result = asyncio.run(
        svc.propose(
            scan,
            reference,
            tiles=[
                {"tile_index": 1, "box": (0.10, 0.10, 0.30, 0.30), "score": 0.91, "percentile": 96},
                {"tile_index": 2, "box": (0.15, 0.15, 0.35, 0.35), "score": 0.88, "percentile": 92},
                {"tile_index": 3, "box": (0.70, 0.70, 0.90, 0.90), "score": 0.83, "percentile": 90},
                {"tile_index": 4, "box": (0.01, 0.01, 0.05, 0.05), "score": 0.40, "percentile": 40},
            ],
        )
    )

    assert result.status == "ok"
    assert result.proposal_count == 2
    assert result.proposals[0].proposal_mode == "component"
    assert result.proposals[0].tile_count == 2
    assert result.proposals[0].tile_indices == (1, 2)
    assert result.proposals[0].box == (0.10, 0.10, 0.35, 0.35)
    assert result.proposals[1].tile_indices == (3,)


def test_patch_component_proposals_merge_adjacent_hot_patches(tmp_path):
    scan = tmp_path / "scan.jpg"
    reference = tmp_path / "reference.jpg"
    scan.write_bytes(b"scan")
    reference.write_bytes(b"reference")
    svc = DINOReferenceAnomalyService(
        DINOReferenceAnomalyConfig(
            enabled=True,
            proposal_mode="patch_component",
            min_percentile=90,
            max_proposals_per_view=2,
            component_pad=0.01,
        )
    )

    result = asyncio.run(
        svc.propose(
            scan,
            reference,
            tiles=[
                {"tile_index": 1, "box": (0.10, 0.10, 0.15, 0.15), "score": 0.91, "percentile": 99},
                {"tile_index": 2, "box": (0.15, 0.10, 0.20, 0.15), "score": 0.88, "percentile": 98},
                {"tile_index": 3, "box": (0.70, 0.70, 0.75, 0.75), "score": 0.83, "percentile": 96},
                {"tile_index": 4, "box": (0.01, 0.01, 0.05, 0.05), "score": 0.40, "percentile": 40},
            ],
        )
    )

    assert result.status == "ok"
    assert result.proposal_count == 2
    assert result.proposals[0].proposal_mode == "patch_component"
    assert result.proposals[0].tile_count == 2
    assert result.proposals[0].tile_indices == (1, 2)
    assert result.proposals[0].box == pytest.approx((0.09, 0.09, 0.21, 0.16))
    assert result.proposals[1].tile_indices == (3,)


def test_stitched_patch_heatmap_max_merges_overlapping_tiles(tmp_path):
    scan = tmp_path / "scan.jpg"
    reference = tmp_path / "reference.jpg"
    _save_image(scan, size=(150, 100))
    _save_image(reference, size=(150, 100))
    config = DINOReferenceAnomalyConfig(
        enabled=True,
        proposal_mode="stitched_patch_component",
        min_score=0.02,
        component_max_area=1.0,
        stitched_seed_score=0.08,
        stitched_grow_score=0.02,
        stitched_min_patches=2,
        heatmap_dir=tmp_path / "heatmaps",
        persist_heatmaps=True,
    )
    svc = DINOReferenceAnomalyService(config)
    clean_patch = [1.0, 0.0]
    mild_delta = [0.9, 0.4358899]
    strong_delta = [0.0, 1.0]

    tiles = svc._build_stitched_patch_delta_tiles(
        clean_embeddings=[
            _embedding([clean_patch, clean_patch, clean_patch, clean_patch]),
            _embedding([clean_patch, clean_patch, clean_patch, clean_patch]),
        ],
        scan_embeddings=[
            _embedding([clean_patch, strong_delta, clean_patch, mild_delta]),
            _embedding([mild_delta, clean_patch, strong_delta, clean_patch]),
        ],
        tile_boxes=[(0, 0, 100, 100), (50, 0, 150, 100)],
        image_width=150,
        image_height=100,
        align_meta={"method": "disabled", "used": False},
        scan_path=scan,
        reference_path=reference,
        scan_image=Image.open(scan).convert("RGB"),
    )

    assert len(tiles) == 2
    assert {
        (tile.metadata["dino_stitched_row"], tile.metadata["dino_stitched_col"])
        for tile in tiles
    } == {(0, 1), (1, 1)}
    assert svc._last_inference_metadata["dino_stitched_heatmap"]["hot_cell_count"] == 2
    npy_path = Path(
        svc._last_inference_metadata["dino_stitched_heatmap"]["heatmap_npy_path"]
    )
    png_path = Path(
        svc._last_inference_metadata["dino_stitched_heatmap"]["heatmap_png_path"]
    )
    assert npy_path.exists()
    assert png_path.exists()
    heat = np.load(npy_path)
    assert heat.shape == (2, 3)
    assert int((heat >= config.stitched_grow_score).sum()) == 2

    proposals = DINOReferenceAnomalyService.select_proposals(
        tiles,
        proposal_mode="stitched_patch_component",
        min_percentile=75,
        min_score=config.min_score,
        max_proposals=10,
        component_pad=0.0,
        component_max_area=config.component_max_area,
        stitched_seed_score=config.stitched_seed_score,
        stitched_grow_score=config.stitched_grow_score,
        stitched_min_patches=config.stitched_min_patches,
    )

    assert len(proposals) == 1
    assert proposals[0].proposal_mode == "stitched_patch_component"
    assert proposals[0].tile_count == 2
    assert proposals[0].box == pytest.approx((1 / 3, 0.0, 2 / 3, 1.0))
    assert proposals[0].metadata["dino_parent_tile_indices"] == [0, 1]


def test_stitched_patch_heatmap_pristine_cover_yields_zero_components(tmp_path):
    scan = tmp_path / "scan.jpg"
    reference = tmp_path / "reference.jpg"
    _save_image(scan, size=(150, 100))
    _save_image(reference, size=(150, 100))
    config = DINOReferenceAnomalyConfig(
        enabled=True,
        proposal_mode="stitched_patch_component",
        min_score=0.02,
        component_max_area=1.0,
        stitched_seed_score=0.08,
        stitched_grow_score=0.02,
        stitched_min_patches=2,
    )
    svc = DINOReferenceAnomalyService(config)
    clean_patch = [1.0, 0.0]
    clean_embeddings = [
        _embedding([clean_patch, clean_patch, clean_patch, clean_patch]),
        _embedding([clean_patch, clean_patch, clean_patch, clean_patch]),
    ]

    tiles = svc._build_stitched_patch_delta_tiles(
        clean_embeddings=clean_embeddings,
        scan_embeddings=clean_embeddings,
        tile_boxes=[(0, 0, 100, 100), (50, 0, 150, 100)],
        image_width=150,
        image_height=100,
        align_meta={"method": "disabled", "used": False},
        scan_path=scan,
        reference_path=reference,
        scan_image=Image.open(scan).convert("RGB"),
    )

    assert tiles == []
    heatmap_metadata = svc._last_inference_metadata["dino_stitched_heatmap"]
    assert heatmap_metadata["hot_cell_count"] == 0
    assert heatmap_metadata["max_score"] < config.stitched_grow_score
    assert DINOReferenceAnomalyService.select_proposals(
        tiles,
        proposal_mode="stitched_patch_component",
        min_percentile=75,
        min_score=config.min_score,
        max_proposals=10,
        component_pad=0.0,
        component_max_area=config.component_max_area,
        stitched_seed_score=config.stitched_seed_score,
        stitched_grow_score=config.stitched_grow_score,
        stitched_min_patches=config.stitched_min_patches,
    ) == []


def test_detection_contract_marks_dino_as_proposal_only():
    proposal = DINOReferenceAnomalyService.select_proposals(
        [
            {"tile_index": 7, "box": (0.20, 0.25, 0.40, 0.55), "score": 1.5, "percentile": 95},
        ],
        proposal_mode="component",
        min_percentile=75,
        max_proposals=10,
        component_min_overlap=0.45,
        component_pad=0.0,
        scan_path="/scan.jpg",
        reference_path="/reference.jpg",
    )[0]

    detection = proposal.to_detection(image_width=1000, image_height=1600)

    assert detection["source"] == DINO_REFERENCE_PROPOSAL_SOURCE
    assert detection["proposal_only"] is True
    assert detection["class_id"] == DINO_REFERENCE_CLASS_ID
    assert detection["class_name"] == DINO_REFERENCE_CLASS_NAME
    assert detection["bbox"] == [200.0, 400.0, 200.0, 480.0]
    assert detection["confidence"] == 0.35
    assert detection["dino_anomaly_percentile"] == 95
    assert detection["clean_reference_path"] == "/reference.jpg"


def test_absolute_score_floor_suppresses_pristine_percentile_noise():
    proposals = DINOReferenceAnomalyService.select_proposals(
        [
            {"tile_index": 1, "box": (0.10, 0.10, 0.30, 0.30), "score": 0.0005, "percentile": 100},
        ],
        proposal_mode="component",
        min_percentile=75,
        min_score=0.02,
        max_proposals=10,
        component_min_overlap=0.45,
        component_pad=0.0,
    )

    assert proposals == []


def test_component_max_area_prevents_cover_sized_overlap_chains():
    proposals = DINOReferenceAnomalyService.select_proposals(
        [
            {"tile_index": 1, "box": (0.00, 0.10, 0.20, 0.30), "score": 0.20, "percentile": 99},
            {"tile_index": 2, "box": (0.15, 0.10, 0.35, 0.30), "score": 0.19, "percentile": 98},
            {"tile_index": 3, "box": (0.30, 0.10, 0.50, 0.30), "score": 0.18, "percentile": 97},
        ],
        proposal_mode="component",
        min_percentile=75,
        min_score=0.02,
        max_proposals=10,
        component_min_overlap=0.20,
        component_pad=0.0,
        component_max_area=0.06,
    )

    assert len(proposals) == 3
    assert all((proposal.box[2] - proposal.box[0]) * (proposal.box[3] - proposal.box[1]) <= 0.06 for proposal in proposals)


def test_component_max_area_is_floored_to_single_tile_area():
    proposals = DINOReferenceAnomalyService.select_proposals(
        [
            {"tile_index": 1, "box": (0.00, 0.00, 0.40, 0.40), "score": 0.20, "percentile": 99},
        ],
        proposal_mode="component",
        min_percentile=75,
        min_score=0.02,
        max_proposals=10,
        component_min_overlap=0.20,
        component_pad=0.0,
        component_max_area=0.15,
    )

    assert len(proposals) == 1
    assert proposals[0].box == (0.00, 0.00, 0.40, 0.40)


def test_component_max_area_floor_is_reported_in_result_metadata(tmp_path):
    scan = tmp_path / "scan.jpg"
    reference = tmp_path / "reference.jpg"
    scan.write_bytes(b"scan")
    reference.write_bytes(b"reference")
    svc = DINOReferenceAnomalyService(
        DINOReferenceAnomalyConfig(
            enabled=True,
            component_max_area=0.15,
            min_percentile=75,
            min_score=0.02,
        )
    )

    result = asyncio.run(
        svc.propose(
            scan,
            reference,
            tiles=[
                {"tile_index": 1, "box": (0.00, 0.00, 0.40, 0.40), "score": 0.20, "percentile": 99},
            ],
        )
    )

    assert result.status == "ok"
    assert result.proposal_count == 1
    assert result.metadata["component_max_area_floor_applied"] is True
    assert result.metadata["reason"] == "single_tile_area_exceeded_component_max_area"


def test_reference_embedding_cache_is_keyed_by_model_and_file_hash(tmp_path):
    reference = tmp_path / "reference.jpg"
    reference.write_bytes(b"reference")
    svc = DINOReferenceAnomalyService(
        DINOReferenceAnomalyConfig(enabled=True, model_id="facebook/dinov3-test"),
    )

    cache_key = svc.cache_reference_embedding(reference, {"embedding": [1, 2, 3]})

    assert cache_key.startswith("facebook/dinov3-test:")
    assert svc.get_cached_reference_embedding(reference) == {"embedding": [1, 2, 3]}


def test_alignment_failure_skips_model_loading_and_reports_status(tmp_path, monkeypatch):
    scan = tmp_path / "scan.jpg"
    reference = tmp_path / "reference.jpg"
    _save_image(scan)
    _save_image(reference)
    svc = DINOReferenceAnomalyService(
        DINOReferenceAnomalyConfig(enabled=True, align=True, require_alignment=True),
    )

    def fake_align(scan_path, reference_path):
        return Image.open(scan_path).convert("RGB"), {
            "method": "orb_homography",
            "matches": 4,
            "inliers": 0,
            "used": False,
        }

    def fail_load_model():
        raise AssertionError("model should not load after alignment failure")

    monkeypatch.setattr(svc, "_align_scan_to_reference", fake_align)
    monkeypatch.setattr(svc, "_load_model", fail_load_model)

    result = asyncio.run(svc.propose(scan, reference))

    assert result.status == "alignment_failed"
    assert result.proposals == []
    assert result.metadata["inliers"] == 0


def test_low_quality_alignment_skips_even_with_homography_status(tmp_path, monkeypatch):
    scan = tmp_path / "scan.jpg"
    reference = tmp_path / "reference.jpg"
    _save_image(scan)
    _save_image(reference)
    svc = DINOReferenceAnomalyService(
        DINOReferenceAnomalyConfig(enabled=True, align=True, require_alignment=True),
    )

    def fake_align(scan_path, reference_path):
        return Image.open(scan_path).convert("RGB"), {
            "method": "orb_homography",
            "matches": 100,
            "inliers": 12,
            "inlier_ratio": 0.12,
            "reprojection_error_median": 1.5,
            "reprojection_error_rms": 2.0,
            "match_coverage": 0.75,
            "used": False,
            "status": "alignment_low_quality",
            "reason": "inlier_ratio_below_min",
        }

    def fail_load_model():
        raise AssertionError("model should not load after low-quality alignment")

    monkeypatch.setattr(svc, "_align_scan_to_reference", fake_align)
    monkeypatch.setattr(svc, "_load_model", fail_load_model)

    result = asyncio.run(svc.propose(scan, reference))

    assert result.status == "alignment_low_quality"
    assert result.message == "inlier_ratio_below_min"
    assert result.metadata["matches"] == 100


def test_reference_tile_embeddings_persist_to_disk_cache(tmp_path, monkeypatch):
    scan = tmp_path / "scan.jpg"
    reference = tmp_path / "reference.jpg"
    _save_image(scan, size=(96, 144))
    _save_image(reference, size=(96, 144))
    cache_dir = tmp_path / "cache"
    config = DINOReferenceAnomalyConfig(
        enabled=True,
        align=False,
        cache_dir=cache_dir,
        image_size=64,
        tile_size=128,
        tile_overlap=0.5,
        min_score=999.0,
    )
    clean_embed_calls = 0

    def fake_load_model():
        return object(), "cpu", 16, 0

    def fake_prepare_image(image, patch_size, target_hw=None):
        return DINOPreparedImage(
            pixel_values=None,
            grid_hw=(2, 2),
            input_hw=target_hw or (32, 32),
        )

    def fake_embed_image(model, device, register_tokens, prepared):
        nonlocal clean_embed_calls
        patch_count = prepared.grid_hw[0] * prepared.grid_hw[1]
        clean_embed_calls += 1
        return DINOEmbedding(
            cls=np.zeros(2),
            patches=np.ones((patch_count, 2)),
            grid_hw=prepared.grid_hw,
            input_hw=prepared.input_hw,
        )

    first = DINOReferenceAnomalyService(config)
    monkeypatch.setattr(first, "_load_model", fake_load_model)
    monkeypatch.setattr(first, "_prepare_image", fake_prepare_image)
    monkeypatch.setattr(first, "_embed_image", fake_embed_image)
    first._infer_tiles_sync(scan, reference)

    assert clean_embed_calls == 4
    assert list(cache_dir.glob("*.npz"))
    assert not list(cache_dir.glob("*.pkl"))

    second_embed_calls = 0

    def fake_second_embed_image(model, device, register_tokens, prepared):
        nonlocal second_embed_calls
        patch_count = prepared.grid_hw[0] * prepared.grid_hw[1]
        second_embed_calls += 1
        return DINOEmbedding(
            cls=np.zeros(2),
            patches=np.ones((patch_count, 2)),
            grid_hw=prepared.grid_hw,
            input_hw=prepared.input_hw,
        )

    second = DINOReferenceAnomalyService(config)
    monkeypatch.setattr(second, "_load_model", fake_load_model)
    monkeypatch.setattr(second, "_prepare_image", fake_prepare_image)
    monkeypatch.setattr(second, "_embed_image", fake_second_embed_image)
    second._infer_tiles_sync(scan, reference)

    assert second_embed_calls == 2


def test_corrupt_disk_cache_is_ignored(tmp_path):
    svc = DINOReferenceAnomalyService(
        DINOReferenceAnomalyConfig(enabled=True, cache_dir=tmp_path),
    )
    cache_path = svc._cache_file_for_key("bad-cache-key")
    assert cache_path is not None
    cache_path.write_bytes(b"not a valid npz cache")

    assert svc._get_cached_embedding("bad-cache-key") is None


def test_disk_cache_prunes_oldest_entry_when_size_cap_is_exceeded(tmp_path):
    config = DINOReferenceAnomalyConfig(
        enabled=True,
        cache_dir=tmp_path,
        max_disk_cache_mb=0.000001,
    )
    svc = DINOReferenceAnomalyService(config)

    svc._cache_embedding("first", {"value": "first"})
    first_path = svc._cache_file_for_key("first")
    assert first_path is not None
    assert first_path.exists()

    time.sleep(0.01)
    svc._cache_embedding("second", {"value": "second"})
    second_path = svc._cache_file_for_key("second")
    assert second_path is not None

    assert not first_path.exists()
    assert second_path.exists()

    reader = DINOReferenceAnomalyService(config)
    assert reader._get_cached_embedding("first") is None
    assert reader._get_cached_embedding("second") == {"value": "second"}


def test_reference_embedding_memory_cache_is_bounded(tmp_path):
    svc = DINOReferenceAnomalyService(
        DINOReferenceAnomalyConfig(
            enabled=True,
            cache_dir=None,
            max_memory_cache_entries=2,
        ),
    )

    svc._cache_embedding("first", {"value": 1})
    svc._cache_embedding("second", {"value": 2})
    assert svc._get_cached_embedding("first") == {"value": 1}

    svc._cache_embedding("third", {"value": 3})

    assert svc._get_cached_embedding("first") == {"value": 1}
    assert svc._get_cached_embedding("second") is None
    assert svc._get_cached_embedding("third") == {"value": 3}


def test_dino_service_factory_reuses_singleton():
    reset_dino_reference_anomaly_service()
    first = get_dino_reference_anomaly_service()
    second = get_dino_reference_anomaly_service()

    assert first is second

    reset_dino_reference_anomaly_service()
    third = get_dino_reference_anomaly_service()
    assert third is not first
    reset_dino_reference_anomaly_service()


def test_dino_service_factory_constructs_singleton_once_under_threads(monkeypatch):
    reset_dino_reference_anomaly_service()
    calls = 0

    def fake_from_settings():
        nonlocal calls
        calls += 1
        time.sleep(0.02)
        return DINOReferenceAnomalyService(DINOReferenceAnomalyConfig(enabled=False))

    monkeypatch.setattr(
        DINOReferenceAnomalyService,
        "from_settings",
        staticmethod(fake_from_settings),
    )

    with ThreadPoolExecutor(max_workers=8) as executor:
        services = list(executor.map(lambda _: get_dino_reference_anomaly_service(), range(8)))

    assert len({id(service) for service in services}) == 1
    assert calls == 1
    reset_dino_reference_anomaly_service()
