"""Public capture edge contract for Android replacement-photo checks."""
import io
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from PIL import Image

from app.api import routes_capture
from app.models.upload_quality import UploadQualityGateEvidence


@pytest.fixture
def preview(monkeypatch):
    app = FastAPI()
    app.include_router(routes_capture.router)
    app.dependency_overrides[routes_capture.get_current_user] = lambda: {"user_id": "owner"}
    monkeypatch.setattr(routes_capture.limiter, "enabled", False)
    calls = []
    def evaluate(path, *, view):
        calls.append((Path(path), Path(path).read_bytes(), view))
        return UploadQualityGateEvidence(
            overall_score=50, passed=False, verdict="warn", allowed=False,
            requires_acknowledgment=True, checked_at="2026-09-08T00:00:00Z",
            policy_version="test-policy", issues=[],
        )
    monkeypatch.setattr(routes_capture, "get_upload_quality_gate", lambda: SimpleNamespace(evaluate_path=evaluate))
    return app, calls


def jpeg():
    output = io.BytesIO()
    Image.new("RGB", (900, 1200), "red").save(output, format="JPEG")
    return output.getvalue()


@pytest.mark.asyncio
async def test_capture_quality_preserves_bytes_slot_warning_and_cleans_temp(preview):
    app, calls = preview
    content = jpeg()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r = await client.post("/capture-submissions/quality-check", data={"view": "back_angled"}, files={"file": ("capture.jpg", content, "image/jpeg")})
    assert r.status_code == 200
    assert r.json()["verdict"] == "warn"
    assert r.json()["requires_acknowledgment"] is True
    assert r.json()["allowed"] is False
    assert "no-store" in r.headers["cache-control"]
    assert len(calls) == 1 and calls[0][1:] == (content, "back_angled")
    assert not calls[0][0].exists()


@pytest.mark.asyncio
async def test_capture_quality_requires_auth(preview):
    app, calls = preview
    def denied():
        raise HTTPException(status_code=401, detail="authentication required")
    app.dependency_overrides[routes_capture.get_current_user] = denied
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r = await client.post("/capture-submissions/quality-check", data={"view": "back_angled"}, files={"file": ("capture.jpg", jpeg(), "image/jpeg")})
    assert r.status_code == 401 and calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,status", [("slot", 422), ("invalid", 422), ("oversize", 413), ("pixels", 422)])
async def test_capture_quality_rejects_invalid_inputs(preview, monkeypatch, kind, status):
    app, calls = preview
    content = b"not jpeg" if kind == "invalid" else jpeg()
    if kind == "oversize":
        monkeypatch.setenv("CAPTURE_MAX_JPEG_BYTES", "100")
    if kind == "pixels":
        monkeypatch.setenv("CAPTURE_MAX_IMAGE_PIXELS", "100")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r = await client.post("/capture-submissions/quality-check", data={"view": "unknown" if kind == "slot" else "back_angled"}, files={"file": ("capture.jpg", content, "image/jpeg")})
    assert r.status_code == status and calls == []
