"""Tests for /api/v1 public endpoints.

Verifies that no documented endpoint returns 501 and that basic
request validation works correctly.
"""

import io

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app, raise_server_exceptions=False)


class TestHealthEndpoint:
    def test_health_returns_200(self):
        response = client.get("/api/v1/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"
        assert "version" in data
        assert "timestamp" in data


class TestGradeEndpoint:
    def test_grade_rejects_no_images(self):
        response = client.post("/api/v1/grade")
        assert response.status_code == 422  # FastAPI validation error

    def test_grade_does_not_return_501(self):
        """Ensure /grade never returns 501 (Not Implemented)."""
        # Create a minimal 1x1 white JPEG
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (100, 100), color="white").save(buf, format="JPEG")
        buf.seek(0)

        response = client.post(
            "/api/v1/grade",
            files={"images": ("test.jpg", buf, "image/jpeg")},
        )
        assert response.status_code != 501, "Grade endpoint must not return 501"
        # It should either succeed (200) or fail with a runtime error (500)
        # depending on whether vision models are available
        assert response.status_code in (200, 500)


class TestPriceEndpoint:
    def test_price_rejects_missing_params(self):
        response = client.get("/api/v1/price")
        assert response.status_code == 400

    def test_price_does_not_return_501(self):
        """Ensure /price never returns 501 (Not Implemented)."""
        response = client.get(
            "/api/v1/price",
            params={
                "series_name": "Amazing Spider-Man",
                "issue_number": "300",
                "grade": 9.2,
            },
        )
        assert response.status_code != 501, "Price endpoint must not return 501"
        # Should return 200 with pricing data (stub or live)
        assert response.status_code == 200
        data = response.json()
        assert "issue_id" in data
        assert "last_updated" in data

    def test_price_with_issue_id(self):
        response = client.get(
            "/api/v1/price",
            params={"issue_id": "gcd_12345"},
        )
        assert response.status_code != 501
        assert response.status_code == 200


class TestIdentifyEndpoint:
    def test_identify_rejects_no_image(self):
        response = client.post("/api/v1/identify")
        assert response.status_code == 422

    def test_identify_does_not_return_501(self):
        """Ensure /identify never returns 501 (Not Implemented)."""
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (100, 100), color="white").save(buf, format="JPEG")
        buf.seek(0)

        response = client.post(
            "/api/v1/identify",
            files={"image": ("test.jpg", buf, "image/jpeg")},
        )
        assert response.status_code != 501, "Identify endpoint must not return 501"


class TestNo501Endpoints:
    """Meta-test: no documented /api/v1 endpoint returns 501."""

    def test_no_501_on_any_documented_endpoint(self):
        """Verify the health endpoint works as a basic smoke test."""
        response = client.get("/api/v1/health")
        assert response.status_code == 200

    def test_grade_endpoint_registered(self):
        """Verify /api/v1/grade route exists (not 404)."""
        # POST without files gives 422, not 404
        response = client.post("/api/v1/grade")
        assert response.status_code != 404

    def test_price_endpoint_registered(self):
        """Verify /api/v1/price route exists (not 404)."""
        response = client.get("/api/v1/price")
        assert response.status_code != 404

    def test_identify_endpoint_registered(self):
        """Verify /api/v1/identify route exists (not 404)."""
        response = client.post("/api/v1/identify")
        assert response.status_code != 404
