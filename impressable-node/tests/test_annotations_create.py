"""Tests for annotation creation API and conversion logic."""

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.api.schemas.annotation_requests import AnnotationCreate
from app.core.annotation_mapper import ui_annotation_to_entry, ui_annotations_to_entries
from app.core.annotation_schema import AnnotationEntry

# --- Unit Tests for Conversion Logic ---


def test_ui_annotation_to_entry_valid():
    """Test successful conversion from UI annotation to AnnotationEntry."""
    ui_annotation = AnnotationCreate(
        comic_id="test-comic-001",
        filename="test_scan.jpg",
        view="front_cover",
        defect_type="spine_tick",
        bbox=[100.0, 150.0, 200.0, 250.0],  # [x1, y1, x2, y2] in 0-1000 space
        severity="minor",
        notes="Test annotation",
    )

    entry = ui_annotation_to_entry(ui_annotation)

    assert isinstance(entry, AnnotationEntry)
    assert entry.comic_id == "test-comic-001"
    assert entry.filename == "test_scan.jpg"
    assert entry.view == "front_cover"
    assert entry.defect_types == ["spine_tick"]
    assert entry.severity == "minor"
    assert entry.notes == "Test annotation"
    assert entry.source_image == "ui"

    # Check LocationROI (normalized)
    assert entry.location_roi is not None
    assert entry.location_roi.x == pytest.approx(100.0 / 1000)
    assert entry.location_roi.y == pytest.approx(150.0 / 1000)
    assert entry.location_roi.width == pytest.approx(100.0 / 1000)  # (200-100)/1000
    assert entry.location_roi.height == pytest.approx(100.0 / 1000)  # (250-150)/1000

    # Check BoundingBox (absolute pixels in model space)
    assert entry.bbox is not None
    assert entry.bbox.x_min == 100.0
    assert entry.bbox.y_min == 150.0
    assert entry.bbox.x_max == 200.0
    assert entry.bbox.y_max == 250.0


def test_ui_annotation_to_entry_invalid_bbox_length():
    """Test that invalid bbox length is rejected by Pydantic validation."""
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="too_short"):
        AnnotationCreate(
            comic_id="test",
            filename="test.jpg",
            view="front_cover",
            defect_type="spine_tick",
            bbox=[100.0, 150.0, 200.0],  # Only 3 elements, should be 4
        )


def test_ui_annotation_to_entry_invalid_bbox_ordering():
    """Test that bbox with max <= min raises ValueError."""
    ui_annotation = AnnotationCreate(
        comic_id="test",
        filename="test.jpg",
        view="front_cover",
        defect_type="spine_tick",
        bbox=[200.0, 150.0, 100.0, 250.0],  # x2 < x1, invalid
    )

    with pytest.raises(ValueError, match="max must be > min"):
        ui_annotation_to_entry(ui_annotation)


def test_ui_annotation_to_entry_bbox_out_of_bounds():
    """Test that bbox outside [0, 1000] raises ValueError."""
    ui_annotation = AnnotationCreate(
        comic_id="test",
        filename="test.jpg",
        view="front_cover",
        defect_type="spine_tick",
        bbox=[100.0, 150.0, 1001.0, 250.0],  # x2 > 1000, out of bounds
    )

    with pytest.raises(ValueError, match="must be within"):
        ui_annotation_to_entry(ui_annotation)


def test_ui_annotations_to_entries_batch():
    """Test batch conversion of multiple annotations."""
    annotations = [
        AnnotationCreate(
            comic_id=f"comic-{i}",
            filename=f"scan_{i}.jpg",
            view="front_cover",
            defect_type="spine_tick",
            bbox=[10.0, 20.0, 50.0, 60.0],
        )
        for i in range(3)
    ]

    entries = ui_annotations_to_entries(annotations)

    assert len(entries) == 3
    assert all(isinstance(e, AnnotationEntry) for e in entries)
    assert [e.comic_id for e in entries] == ["comic-0", "comic-1", "comic-2"]


# --- API Endpoint Tests ---


def test_api_create_annotations_success():
    """Test POST /annotations with valid payload returns 201."""
    from app.main import app

    client = TestClient(app)

    payload = {
        "annotations": [
            {
                "comic_id": "api-test-001",
                "filename": "api_test.jpg",
                "view": "front_cover",
                "defect_type": "corner_wear",
                "bbox": [50.0, 60.0, 150.0, 160.0],
                "severity": "moderate",
                "notes": "API integration test",
            }
        ]
    }

    # Mock append_entries to avoid actually writing to CSV
    with patch("app.api.routes_annotations.append_entries") as mock_append:
        mock_append.return_value = MagicMock()

        response = client.post("/annotations/", json=payload)

    assert response.status_code == 201
    data = response.json()
    assert data == {"saved": 1}

    # Verify append_entries was called with correct number of entries
    mock_append.assert_called_once()
    entries = mock_append.call_args[0][0]
    assert len(list(entries)) == 1


def test_api_create_annotations_empty_list():
    """Test POST /annotations with empty list returns 422 (Pydantic min_length=1)."""
    from app.main import app

    client = TestClient(app)

    payload = {"annotations": []}

    response = client.post("/annotations/", json=payload)

    # Pydantic validates min_length=1 on annotations field, returns 422
    assert response.status_code == 422


def test_api_create_annotations_invalid_bbox():
    """Test POST /annotations with invalid bbox returns 400."""
    from app.main import app

    client = TestClient(app)

    payload = {
        "annotations": [
            {
                "comic_id": "test",
                "filename": "test.jpg",
                "view": "front_cover",
                "defect_type": "spine_tick",
                "bbox": [100.0, 150.0, 1001.0, 250.0],  # x2 > 1000, out of bounds
            }
        ]
    }

    response = client.post("/annotations/", json=payload)

    assert response.status_code == 400
    assert "Invalid annotation data" in response.json()["detail"]
    assert "must be within" in response.json()["detail"]


def test_api_create_annotations_batch():
    """Test POST /annotations with multiple annotations."""
    from app.main import app

    client = TestClient(app)

    payload = {
        "annotations": [
            {
                "comic_id": "batch-001",
                "filename": "batch1.jpg",
                "view": "front_cover",
                "defect_type": "spine_tick",
                "bbox": [10.0, 20.0, 50.0, 60.0],
            },
            {
                "comic_id": "batch-002",
                "filename": "batch2.jpg",
                "view": "back_cover",
                "defect_type": "corner_wear",
                "bbox": [100.0, 110.0, 150.0, 160.0],
            },
        ]
    }

    with patch("app.api.routes_annotations.append_entries") as mock_append:
        mock_append.return_value = MagicMock()

        response = client.post("/annotations/", json=payload)

    assert response.status_code == 201
    data = response.json()
    assert data == {"saved": 2}


def test_api_create_annotations_storage_failure():
    """Test that storage failures return 500."""
    from app.main import app

    client = TestClient(app)

    payload = {
        "annotations": [
            {
                "comic_id": "test",
                "filename": "test.jpg",
                "view": "front_cover",
                "defect_type": "spine_tick",
                "bbox": [10.0, 20.0, 50.0, 60.0],
            }
        ]
    }

    # Simulate storage failure
    with patch("app.api.routes_annotations.append_entries") as mock_append:
        mock_append.side_effect = Exception("Disk full")

        response = client.post("/annotations/", json=payload)

    assert response.status_code == 500
    assert "Failed to persist annotations" in response.json()["detail"]
