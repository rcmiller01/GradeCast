import base64
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core.variant_resolver import ResolutionResult
from app.main import app

client = TestClient(app)


def test_analyze_stub_roundtrip():
    # create a 1x1 white PNG in-memory
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (10, 10), (255, 255, 255)).save(buf, format="PNG")
    img_b64 = base64.b64encode(buf.getvalue()).decode("utf-8")

    # Mock VariantResolver to avoid psycopg2 connection to GCD database
    mock_resolution = ResolutionResult(candidates=[], variant_detected=False)
    with patch(
        "app.core.inference_pipeline.VariantResolver"
    ) as MockResolver:
        MockResolver.return_value.resolve_variants.return_value = mock_resolution

        resp = client.post(
            "/analyze", json={"image": img_b64, "options": {"deep_grade": False}}
        )

    assert resp.status_code == 200
    data = resp.json()

    assert "current_grade" in data
    assert "potential_grade" in data
    assert "defects" in data
    assert isinstance(data["defects"], list)
    assert "defect_count" in data
    assert data["defect_count"] == len(data["defects"])
    assert "roi" in data
    assert "mode" in data
    assert "model_version" in data
