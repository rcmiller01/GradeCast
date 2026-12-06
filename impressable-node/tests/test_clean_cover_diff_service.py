from __future__ import annotations

import base64
import json
import sys
import types
from pathlib import Path

import pytest
from PIL import Image

from app.services.clean_cover_diff_service import CleanCoverDiffService


def test_clean_cover_diff_import_path_points_to_repo_scripts():
    module_dirs = CleanCoverDiffService._clean_cover_diff_module_dirs()

    assert any((path / "clean_cover_diff.py").exists() for path in module_dirs)
    assert Path(__file__).resolve().parents[2] / "scripts" in module_dirs


def test_gocollect_image_proxy_url_sets_requested_width():
    payload = {
        "bucket": "comic-covers",
        "key": "example.jpg",
        "edits": {"resize": {"width": 400}},
    }
    encoded = base64.b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    url = f"https://img.gocollect.com/{encoded}"

    resized = CleanCoverDiffService._gocollect_image_proxy_url_at_width(url, 1600)

    token = resized.rsplit("/", 1)[-1]
    token += "=" * (-len(token) % 4)
    decoded = json.loads(base64.b64decode(token))
    assert decoded["edits"]["resize"]["width"] == 1600


def test_gocollect_clean_reference_is_off_by_default(monkeypatch):
    # GoCollect's Terms of Use (2025-12-12) forbid automated access and any commercial use of
    # site content, so references are never fetched from it unless explicitly enabled.
    monkeypatch.delenv("GOCOLLECT_CLEAN_REFERENCE_ENABLED", raising=False)
    assert CleanCoverDiffService._gocollect_enabled() is False


@pytest.mark.asyncio
async def test_find_clean_cover_skips_gocollect_by_default(monkeypatch, tmp_path):
    monkeypatch.setenv("CLEAN_REFERENCE_REQUIRE_GCD", "false")
    monkeypatch.delenv("GOCOLLECT_CLEAN_REFERENCE_ENABLED", raising=False)
    service = CleanCoverDiffService(cache_dir=tmp_path)
    calls: list[tuple[str, str]] = []

    async def fake_gocollect(title: str, issue: str, local_path):
        calls.append((title, issue))
        return False

    async def no_fallback(*args, **kwargs):  # keep the CoverBrowser fallback off the network
        return False

    monkeypatch.setattr(service, "_download_gocollect_cover", fake_gocollect)
    monkeypatch.setattr(service, "_download_cover", no_fallback)
    await service.find_clean_cover(series_name="Amazing Spider-Man", issue_number="300", side="front")

    assert calls == []


@pytest.mark.asyncio
async def test_find_clean_cover_prefers_gocollect_when_policy_allows(monkeypatch, tmp_path):
    monkeypatch.setenv("CLEAN_REFERENCE_REQUIRE_GCD", "false")
    monkeypatch.setenv("GOCOLLECT_CLEAN_REFERENCE_ENABLED", "true")
    service = CleanCoverDiffService(cache_dir=tmp_path)
    calls: list[tuple[str, str]] = []

    async def fake_gocollect(title: str, issue: str, local_path):
        calls.append((title, issue))
        local_path.write_bytes(b"gocollect-image")
        return True

    monkeypatch.setattr(service, "_download_gocollect_cover", fake_gocollect)

    result = await service.find_clean_cover(
        series_name="Amazing Spider-Man",
        issue_number="300",
        side="front",
    )

    assert calls == [("Amazing Spider-Man", "300")]
    assert result is not None
    assert result.endswith("amazing-spider-man_300_front.jpg")
    assert (tmp_path / "amazing-spider-man_300_front.jpg").read_bytes() == b"gocollect-image"


@pytest.mark.asyncio
async def test_align_cover_exposes_clean_to_scan_homography(monkeypatch, tmp_path):
    import numpy as np

    scan_path = tmp_path / "scan.jpg"
    clean_path = tmp_path / "clean.jpg"
    Image.new("RGB", (120, 180), "black").save(scan_path)
    Image.new("RGB", (100, 150), "black").save(clean_path)

    module = types.ModuleType("clean_cover_diff")

    def fake_align_images(scan, clean):
        return scan, clean, np.eye(3, dtype=np.float64), 12

    module.align_images = fake_align_images
    monkeypatch.setitem(sys.modules, "clean_cover_diff", module)

    result = await CleanCoverDiffService(cache_dir=tmp_path / "cache").align_cover(
        str(scan_path),
        str(clean_path),
    )

    assert result["status"] == "homography"
    assert result["scan_size"] == [120, 180]
    assert result["clean_size"] == [100, 150]
    assert result["match_count"] == 12
    assert result["homography_clean_to_scan"] == [
        [1.0, 0.0, 0.0],
        [0.0, 1.0, 0.0],
        [0.0, 0.0, 1.0],
    ]
