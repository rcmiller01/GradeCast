"""External clean-reference downloads are off unless CLEAN_REFERENCE_FETCH_ENABLED is set.

Robert, 2026-10-02: no clean-reference images from outside sources for now (GoCollect's terms
forbid scraping and commercial use; GCD covers sit behind a bot challenge and are not licensed;
Metron and Ximilar provide no images). Every external cover download goes through one of three
functions; each must refuse without opening an HTTP client while the switch is off.
"""
import httpx
import pytest

from app.services import clean_cover_diff_service as ccds
from app.services import reference_catalog as rc


@pytest.fixture
def no_network(monkeypatch):
    """Record every HTTP client the code tries to open (the download functions swallow errors,
    so raising here would not fail a test)."""
    attempts = []

    class _Recorder:
        def __init__(self, *args, **kwargs):
            attempts.append(kwargs)
            raise RuntimeError("network disabled in test")

    monkeypatch.delenv("CLEAN_REFERENCE_FETCH_ENABLED", raising=False)
    monkeypatch.setattr(httpx, "AsyncClient", _Recorder)
    return attempts


@pytest.mark.asyncio
async def test_coverbrowser_download_refused_by_default(no_network, tmp_path):
    service = ccds.CleanCoverDiffService(cache_dir=tmp_path)
    ok = await service._download_cover("https://www.coverbrowser.com/image/x/1-1.jpg", tmp_path / "a.jpg")
    assert ok is False
    assert no_network == []


@pytest.mark.asyncio
async def test_gocollect_download_refused_by_default_even_if_gocollect_enabled(no_network, monkeypatch, tmp_path):
    monkeypatch.setenv("GOCOLLECT_CLEAN_REFERENCE_ENABLED", "true")
    service = ccds.CleanCoverDiffService(cache_dir=tmp_path)
    ok = await service._download_gocollect_cover("Amazing Spider-Man", "300", tmp_path / "g.jpg")
    assert ok is False
    assert no_network == []


@pytest.mark.asyncio
async def test_catalog_reference_download_refused_by_default(no_network, monkeypatch, tmp_path):
    monkeypatch.setattr(rc, "REFERENCE_CACHE_DIR", tmp_path)
    identity = rc.GCDIdentityMatch(submitted_title="Amazing Spider-Man", submitted_issue="300", gcd_issue_id=44451)
    candidate = rc.ReferenceCandidate(side="front", provider="coverbrowser",
                                      source_url="https://www.coverbrowser.com/image/x/300-1.jpg", variant="1",
                                      metadata_status="ok", metadata_score=1.0, identity=identity)
    assert await rc.ReferenceCatalogService()._download_reference_candidate(candidate) is None
    assert no_network == []
