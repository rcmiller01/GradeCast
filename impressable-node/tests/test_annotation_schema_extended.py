"""
Tests for annotation schema with atomic defects and condition deltas.
"""

import json
from datetime import datetime

import pytest

from app.core.annotation_schema import (
    AnnotationEntry,
    AtomicDefect,
    BoundingBox,
    ConditionDelta,
    LocationROI,
)


class TestAtomicDefect:
    """Test AtomicDefect model."""

    def test_atomic_defect_creation(self):
        """Test creating an atomic defect with full metadata."""
        defect = AtomicDefect(
            id="defect-123",
            type="corner_crease",
            severity="moderate",
            confidence=0.95,
            bbox=BoundingBox(x_min=10.0, y_min=20.0, x_max=50.0, y_max=60.0),
            location_roi=LocationROI(x=0.1, y=0.2, width=0.05, height=0.05),
            roi_region="top_left",
            pressability="medium",
            color_break=False,
            fix_method_category="pressing",
            safety_level="low",
            expected_grade_delta_min=0.2,
            expected_grade_delta_max=0.5,
            source="yolo",
            model_version="yolo11n",
        )

        assert defect.id == "defect-123"
        assert defect.type == "corner_crease"
        assert defect.confidence == 0.95
        assert defect.pressability == "medium"
        assert defect.source == "yolo"

    def test_atomic_defect_minimal(self):
        """Test creating atomic defect with minimal required fields."""
        defect = AtomicDefect(
            id="defect-456",
            type="spine_tick",
            confidence=0.8,
        )

        assert defect.id == "defect-456"
        assert defect.type == "spine_tick"
        assert defect.pressability == "unknown"  # default
        assert defect.color_break is False  # default


class TestConditionDelta:
    """Test ConditionDelta model."""

    def test_condition_delta_creation(self):
        """Test creating condition delta with ROI assessment."""
        delta = ConditionDelta(
            grade_before="8.5",
            grade_after="9.0",
            pressability_assessment="recommended",
            estimated_cost=50.0,
            estimated_value_gain=150.0,
            roi_recommendation="slab_candidate",
            notes="Good pressing candidate with minimal risk",
        )

        assert delta.grade_before == "8.5"
        assert delta.grade_after == "9.0"
        assert delta.pressability_assessment == "recommended"
        assert delta.estimated_cost == 50.0

    def test_condition_delta_minimal(self):
        """Test condition delta with only grade_before (required)."""
        delta = ConditionDelta(grade_before="7.0")

        assert delta.grade_before == "7.0"
        assert delta.grade_after is None
        assert delta.estimated_cost is None


class TestAnnotationEntryExtended:
    """Test AnnotationEntry with atomic defects and condition delta."""

    def test_annotation_with_atomic_defects(self):
        """Test annotation entry with multiple atomic defects."""
        defects = [
            AtomicDefect(
                id="d1",
                type="corner_crease",
                confidence=0.9,
                bbox=BoundingBox(x_min=10, y_min=10, x_max=20, y_max=20),
                source="manual",
            ),
            AtomicDefect(
                id="d2",
                type="spine_tick",
                confidence=0.85,
                bbox=BoundingBox(x_min=100, y_min=200, x_max=110, y_max=220),
                source="yolo",
            ),
        ]

        entry = AnnotationEntry(
            comic_id="test-comic-123",
            filename="front_cover.jpg",
            view="front",
            atomic_defects=defects,
        )

        assert len(entry.atomic_defects) == 2
        assert entry.atomic_defects[0].id == "d1"
        assert entry.atomic_defects[1].source == "yolo"

    def test_annotation_with_condition_delta(self):
        """Test annotation entry with condition delta."""
        delta = ConditionDelta(
            grade_before="8.0",
            grade_after="8.5",
            pressability_assessment="possible",
            estimated_cost=40.0,
            roi_recommendation="list_raw",
        )

        entry = AnnotationEntry(
            comic_id="test-comic-456",
            filename="back_cover.jpg",
            view="back",
            condition_delta=delta,
        )

        assert entry.condition_delta is not None
        assert entry.condition_delta.grade_before == "8.0"
        assert entry.condition_delta.roi_recommendation == "list_raw"

    def test_backward_compatibility(self):
        """Test that old-style entries (without atomic defects) still work."""
        entry = AnnotationEntry(
            comic_id="legacy-comic",
            filename="front.jpg",
            view="front",
            defect_types=["corner_crease", "spine_tick"],
            severity="moderate",
            bbox=BoundingBox(x_min=10, y_min=20, x_max=30, y_max=40),
        )

        assert len(entry.defect_types) == 2
        assert entry.severity == "moderate"
        assert len(entry.atomic_defects) == 0  # New field defaults to empty
        assert entry.condition_delta is None  # New field defaults to None

    def test_csv_serialization_with_atomic_defects(self):
        """Test CSV serialization includes atomic defects."""
        defect = AtomicDefect(
            id="d1",
            type="tear",
            confidence=0.92,
            bbox=BoundingBox(x_min=5, y_min=5, x_max=15, y_max=15),
            pressability="low",
            color_break=True,
        )

        entry = AnnotationEntry(
            comic_id="csv-test",
            filename="test.jpg",
            view="front",
            atomic_defects=[defect],
        )

        csv_row = entry.to_csv_row()

        assert "atomic_defects" in csv_row
        assert csv_row["atomic_defects"] != ""

        # Verify it's valid JSON
        parsed = json.loads(csv_row["atomic_defects"])
        assert len(parsed) == 1
        assert parsed[0]["type"] == "tear"
        assert parsed[0]["confidence"] == 0.92

    def test_csv_serialization_with_condition_delta(self):
        """Test CSV serialization includes condition delta."""
        delta = ConditionDelta(
            grade_before="7.5",
            estimated_cost=45.0,
            roi_recommendation="bulk_bin",
        )

        entry = AnnotationEntry(
            comic_id="csv-test-2",
            filename="test2.jpg",
            view="back",
            condition_delta=delta,
        )

        csv_row = entry.to_csv_row()

        assert "condition_delta" in csv_row
        assert csv_row["condition_delta"] != ""

        # Verify it's valid JSON
        parsed = json.loads(csv_row["condition_delta"])
        assert parsed["grade_before"] == "7.5"
        assert parsed["estimated_cost"] == 45.0

    def test_csv_deserialization_with_atomic_defects(self):
        """Test CSV deserialization correctly parses atomic defects."""
        defect = AtomicDefect(
            id="d1",
            type="foxing",
            confidence=0.88,
            source="vlm",
        )

        entry = AnnotationEntry(
            comic_id="round-trip",
            filename="test.jpg",
            view="front",
            atomic_defects=[defect],
        )

        # Serialize to CSV row
        csv_row = entry.to_csv_row()

        # Deserialize back
        restored = AnnotationEntry.from_csv_row(csv_row)

        assert len(restored.atomic_defects) == 1
        assert restored.atomic_defects[0].type == "foxing"
        assert restored.atomic_defects[0].source == "vlm"

    def test_csv_deserialization_backward_compatible(self):
        """Test that old CSV rows (without new fields) can still be loaded."""
        old_row = {
            "comic_id": "old-comic",
            "filename": "old.jpg",
            "view": "front",
            "defect_types": "spine_tick|corner_crease",
            "severity": "minor",
            "location_roi": "",
            "bbox": "",
            "mask": "",
            "notes": "Legacy annotation",
            "exif": "{}",
            "created_at": "2024-01-01T00:00:00",
            "source_image": "",
            "dataset_version": "v0.1",
            # atomic_defects and condition_delta not present
        }

        entry = AnnotationEntry.from_csv_row(old_row)

        assert entry.comic_id == "old-comic"
        assert len(entry.defect_types) == 2
        assert len(entry.atomic_defects) == 0  # Empty when missing
        assert entry.condition_delta is None  # None when missing

    def test_empty_atomic_defects_serialization(self):
        """Test that empty atomic_defects serializes correctly."""
        entry = AnnotationEntry(
            comic_id="clean-comic",
            filename="clean.jpg",
            view="front",
            atomic_defects=[],  # Explicitly empty
        )

        csv_row = entry.to_csv_row()
        assert csv_row["atomic_defects"] == ""

    def test_full_round_trip(self):
        """Test complete serialization/deserialization with all new fields."""
        defects = [
            AtomicDefect(
                id="d1",
                type="corner_crease",
                confidence=0.95,
                pressability="high",
                source="yolo",
            ),
            AtomicDefect(
                id="d2",
                type="spine_tick",
                confidence=0.87,
                pressability="none",
                source="manual",
            ),
        ]

        delta = ConditionDelta(
            grade_before="8.0",
            grade_after="8.5",
            pressability_assessment="recommended",
            estimated_cost=50.0,
            estimated_value_gain=200.0,
            roi_recommendation="slab_candidate",
        )

        original = AnnotationEntry(
            comic_id="full-test",
            filename="full.jpg",
            view="front",
            atomic_defects=defects,
            condition_delta=delta,
            notes="Full test annotation",
        )

        # Round trip through CSV
        csv_row = original.to_csv_row()
        restored = AnnotationEntry.from_csv_row(csv_row)

        # Verify all fields
        assert restored.comic_id == original.comic_id
        assert len(restored.atomic_defects) == 2
        assert restored.atomic_defects[0].type == "corner_crease"
        assert restored.atomic_defects[1].type == "spine_tick"
        assert restored.condition_delta is not None
        assert restored.condition_delta.grade_before == "8.0"
        assert restored.condition_delta.grade_after == "8.5"
        assert restored.notes == "Full test annotation"
