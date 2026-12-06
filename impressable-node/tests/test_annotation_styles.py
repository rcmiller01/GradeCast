"""Tests for annotation styles loader and API endpoint."""

import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.core.annotation_styles import (
    STYLES_PATH,
    _normalize_key,
    get_color_for_defect,
    load_annotation_styles,
)


def test_normalize_key():
    """Test key normalization to lowercase snake_case."""
    assert _normalize_key("spine_tick") == "spine_tick"
    assert _normalize_key("Spine Tick") == "spine_tick"
    assert _normalize_key("SPINE_TICK") == "spine_tick"
    assert _normalize_key("  spine  tick  ") == "spine_tick"


def test_load_annotation_styles_success():
    """Test that load_annotation_styles returns expected keys from the real file."""
    styles = load_annotation_styles()

    # Should be a non-empty dict
    assert isinstance(styles, dict)
    assert len(styles) > 0

    # All keys and values should be strings
    for key, value in styles.items():
        assert isinstance(key, str)
        assert isinstance(value, str)
        # Keys should be normalized (lowercase, no spaces)
        assert key == key.lower()
        assert " " not in key
        # Values should be hex colors
        assert value.startswith("#")

    # Check for known defect types (normalized)
    expected_keys = {"spine_tick", "corner_crease", "corner_blunting"}
    assert expected_keys.issubset(set(styles.keys()))


def test_load_annotation_styles_caching(monkeypatch):
    """Test that mtime-based caching works correctly."""
    # First load
    styles1 = load_annotation_styles()

    # Second load (should hit cache)
    styles2 = load_annotation_styles()

    # Should be the same object (from cache)
    assert styles1 is styles2

    # Now simulate mtime change by clearing cache and reloading
    import app.core.annotation_styles as styles_module

    styles_module._STYLES_CACHE = None

    styles3 = load_annotation_styles()
    # Should have same content but different object
    assert styles3 == styles1
    assert styles3 is not styles1


def test_load_annotation_styles_missing_file(monkeypatch, tmp_path):
    """Test that FileNotFoundError is raised when file is missing."""
    # Monkeypatch STYLES_PATH to non-existent file
    fake_path = tmp_path / "nonexistent.json"
    monkeypatch.setattr("app.core.annotation_styles.STYLES_PATH", fake_path)

    # Clear cache to force reload
    import app.core.annotation_styles as styles_module

    styles_module._STYLES_CACHE = None

    with pytest.raises(FileNotFoundError) as exc_info:
        load_annotation_styles()

    assert "not found" in str(exc_info.value).lower()


def test_load_annotation_styles_invalid_json(monkeypatch, tmp_path):
    """Test that ValueError is raised for invalid JSON."""
    # Create temp file with invalid JSON
    invalid_json_file = tmp_path / "invalid.json"
    invalid_json_file.write_text("{ invalid json }")

    monkeypatch.setattr("app.core.annotation_styles.STYLES_PATH", invalid_json_file)

    # Clear cache
    import app.core.annotation_styles as styles_module

    styles_module._STYLES_CACHE = None

    with pytest.raises(ValueError) as exc_info:
        load_annotation_styles()

    assert "invalid json" in str(exc_info.value).lower()


def test_load_annotation_styles_not_a_dict(monkeypatch, tmp_path):
    """Test that ValueError is raised when JSON is not an object."""
    # Create temp file with array instead of object
    array_json_file = tmp_path / "array.json"
    array_json_file.write_text('["spine_tick", "corner_wear"]')

    monkeypatch.setattr("app.core.annotation_styles.STYLES_PATH", array_json_file)

    # Clear cache
    import app.core.annotation_styles as styles_module

    styles_module._STYLES_CACHE = None

    with pytest.raises(ValueError) as exc_info:
        load_annotation_styles()

    assert "must be a json object" in str(exc_info.value).lower()


def test_load_annotation_styles_invalid_value_type(monkeypatch, tmp_path):
    """Test that ValueError is raised when values aren't strings."""
    # Create temp file with non-string value
    bad_value_file = tmp_path / "bad_value.json"
    bad_value_file.write_text('{"spine_tick": 123}')

    monkeypatch.setattr("app.core.annotation_styles.STYLES_PATH", bad_value_file)

    # Clear cache
    import app.core.annotation_styles as styles_module

    styles_module._STYLES_CACHE = None

    with pytest.raises(ValueError) as exc_info:
        load_annotation_styles()

    assert "invalid style entry" in str(exc_info.value).lower()


def test_get_color_for_defect():
    """Test the helper function with key normalization."""
    # Test with exact normalized key
    color = get_color_for_defect("spine_tick")
    assert color is not None
    assert color.startswith("#")

    # Test with unnormalized variations
    assert get_color_for_defect("Spine Tick") == color
    assert get_color_for_defect("SPINE_TICK") == color
    assert get_color_for_defect("  spine  tick  ") == color

    # Test with unknown defect
    assert get_color_for_defect("nonexistent_defect") is None


def test_get_color_for_defect_error_handling(monkeypatch, tmp_path):
    """Test that get_color_for_defect returns None on errors."""
    # Monkeypatch to missing file
    fake_path = tmp_path / "missing.json"
    monkeypatch.setattr("app.core.annotation_styles.STYLES_PATH", fake_path)

    # Clear cache
    import app.core.annotation_styles as styles_module

    styles_module._STYLES_CACHE = None

    # Should return None instead of raising
    assert get_color_for_defect("spine_tick") is None


# --- API Route Tests ---


def test_api_get_annotation_styles_success():
    """Test the /annotations/styles API endpoint success case."""
    from app.main import app

    client = TestClient(app)

    response = client.get("/annotations/styles")

    assert response.status_code == 200
    data = response.json()

    # Should return dict with known keys
    assert isinstance(data, dict)
    assert "spine_tick" in data
    assert "corner_crease" in data

    # All values should be hex colors
    for value in data.values():
        assert isinstance(value, str)
        assert value.startswith("#")


def test_api_get_annotation_styles_missing_file(monkeypatch, tmp_path):
    """Test the API endpoint returns 500 when file is missing."""
    # Monkeypatch STYLES_PATH to non-existent file
    fake_path = tmp_path / "missing.json"
    monkeypatch.setattr("app.core.annotation_styles.STYLES_PATH", fake_path)

    # Clear cache
    import app.core.annotation_styles as styles_module

    styles_module._STYLES_CACHE = None

    from app.main import app

    client = TestClient(app)

    response = client.get("/annotations/styles")

    assert response.status_code == 500
    assert "detail" in response.json()
    assert "misconfiguration" in response.json()["detail"].lower()


def test_api_get_annotation_styles_invalid_config(monkeypatch, tmp_path):
    """Test the API endpoint returns 500 for invalid configuration."""
    # Create invalid config file
    invalid_file = tmp_path / "invalid.json"
    invalid_file.write_text('["not", "a", "dict"]')

    monkeypatch.setattr("app.core.annotation_styles.STYLES_PATH", invalid_file)

    # Clear cache
    import app.core.annotation_styles as styles_module

    styles_module._STYLES_CACHE = None

    from app.main import app

    client = TestClient(app)

    response = client.get("/annotations/styles")

    assert response.status_code == 500
    assert "invalid" in response.json()["detail"].lower()
