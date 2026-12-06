"""
Tests for Condition Intelligence Layer (CIL)
"""

import sys
from pathlib import Path

import pytest

# Add parent to path for imports
sys.path.insert(0, str(Path(__file__).parents[1]))

from app.core.condition_evidence import (
    ConditionEvidence,
    EvidenceCollection,
    normalize_severity,
    severity_to_label,
)
from app.core.condition_grading import GradeResult, compute_grade_from_profile
from app.core.condition_profile import ConditionDimension, ConditionProfile
from app.core.defect_mapper import DefectMapper, SAHIDetection, get_defect_mapper


class TestConditionDimension:
    """Tests for ConditionDimension dataclass."""

    def test_default_values(self):
        dim = ConditionDimension()
        assert dim.score == 0.0
        assert dim.evidence_ids == []
        assert dim.severity_breakdown == {}

    def test_add_contribution(self):
        dim = ConditionDimension()
        dim.add_contribution(
            detection_id="det-1",
            defect_type="corner_crease",
            weight=0.8,
            severity_normalized=0.5,
            severity_label="moderate",
        )

        assert dim.score == 0.4  # 0.8 * 0.5
        assert "det-1" in dim.evidence_ids
        assert dim.severity_breakdown["moderate"] == 1

    def test_score_caps_at_1(self):
        dim = ConditionDimension()
        # Add enough contributions to exceed 1.0
        for i in range(5):
            dim.add_contribution(
                detection_id=f"det-{i}",
                defect_type="tear",
                weight=1.0,
                severity_normalized=0.5,
            )

        assert dim.score == 1.0  # Capped

    def test_to_dict(self):
        dim = ConditionDimension(score=0.5, evidence_ids=["a", "b"])
        d = dim.to_dict()
        assert d["score"] == 0.5
        assert d["evidence_ids"] == ["a", "b"]


class TestConditionProfile:
    """Tests for ConditionProfile dataclass."""

    def test_default_profile(self):
        profile = ConditionProfile()
        assert profile.surface_integrity.score == 0.0
        assert profile.item_type == "comic"
        assert profile.derived == {}

    def test_get_dimension_core(self):
        profile = ConditionProfile()
        dim = profile.get_dimension("surface_integrity")
        assert isinstance(dim, ConditionDimension)

    def test_get_dimension_derived(self):
        profile = ConditionProfile()
        dim = profile.get_dimension("derived.spine_integrity")
        assert isinstance(dim, ConditionDimension)
        assert "spine_integrity" in profile.derived

    def test_get_dimension_invalid(self):
        profile = ConditionProfile()
        with pytest.raises(ValueError):
            profile.get_dimension("invalid_dimension")

    def test_overall_score_perfect(self):
        profile = ConditionProfile()
        score = profile.compute_overall_score()
        assert score == 0.0  # Perfect condition

    def test_overall_score_damaged(self):
        profile = ConditionProfile()
        profile.surface_integrity.score = 0.5
        profile.corner_integrity.score = 0.8
        score = profile.compute_overall_score()
        assert score > 0.0

    def test_serialization(self):
        profile = ConditionProfile()
        profile.surface_integrity.score = 0.3
        profile.derived["spine_integrity"] = ConditionDimension(score=0.5)

        d = profile.to_dict()
        restored = ConditionProfile.from_dict(d)

        assert restored.surface_integrity.score == 0.3
        assert restored.derived["spine_integrity"].score == 0.5


class TestConditionEvidence:
    """Tests for evidence linkage."""

    def test_evidence_creation(self):
        evidence = ConditionEvidence(
            dimension="corner_integrity",
            detection_id="det-123",
            defect_type="corner_crease",
            bbox=[10, 20, 50, 60],
            severity_raw=7.0,
            severity_normalized=0.7,
            weight=0.8,
            contribution=0.56,
        )

        assert evidence.dimension == "corner_integrity"
        assert evidence.contribution == 0.56

    def test_evidence_collection(self):
        collection = EvidenceCollection()

        collection.add(
            ConditionEvidence(
                dimension="corner_integrity",
                detection_id="1",
                defect_type="corner_crease",
                bbox=[0, 0, 10, 10],
                contribution=0.4,
            )
        )
        collection.add(
            ConditionEvidence(
                dimension="edge_integrity",
                detection_id="2",
                defect_type="edge_chip",
                bbox=[0, 0, 10, 10],
                contribution=0.6,
            )
        )

        corner_evidence = collection.by_dimension("corner_integrity")
        assert len(corner_evidence) == 1

        top = collection.top_contributors(1)
        assert top[0].contribution == 0.6


class TestSeverityNormalization:
    """Tests for severity helper functions."""

    def test_normalize_severity(self):
        assert normalize_severity(0) == 0.0
        assert normalize_severity(5) == 0.5
        assert normalize_severity(10) == 1.0
        assert normalize_severity(15) == 1.0  # Capped

    def test_severity_to_label(self):
        assert severity_to_label(0.1) == "minor"
        assert severity_to_label(0.3) == "moderate"
        assert severity_to_label(0.6) == "major"
        assert severity_to_label(0.9) == "severe"


class TestDefectMapper:
    """Tests for DefectMapper."""

    @pytest.fixture
    def mapper(self):
        return get_defect_mapper()

    def test_mapper_loads(self, mapper):
        assert mapper is not None
        assert len(mapper._mappings) > 0

    def test_known_defect_mapping(self, mapper):
        mapping = mapper.get_mapping("corner_crease")
        assert mapping is not None
        assert len(mapping.dimensions) > 0

        dim_names = [d.name for d in mapping.dimensions]
        assert "corner_integrity" in dim_names

    def test_unknown_defect_fallback(self, mapper):
        mapping = mapper.get_mapping("totally_made_up_defect")
        assert mapping is not None  # Falls back to default

    def test_map_single_detection(self, mapper):
        profile = ConditionProfile()
        detection = SAHIDetection(
            id="test-1", defect_type="corner_crease", bbox=[0, 0, 50, 50], severity=6.0
        )

        evidence = mapper.map_detection(detection, profile)

        assert len(evidence) > 0
        assert profile.corner_integrity.score > 0

    def test_map_multiple_detections(self, mapper):
        detections = [
            SAHIDetection(
                id="1", defect_type="corner_crease", bbox=[0, 0, 10, 10], severity=5
            ),
            SAHIDetection(
                id="2", defect_type="edge_chip", bbox=[100, 0, 20, 10], severity=7
            ),
            SAHIDetection(
                id="3", defect_type="spine_stress", bbox=[0, 100, 20, 200], severity=4
            ),
        ]

        profile, evidence = mapper.map_detections(detections)

        assert profile.raw_detection_count == 3
        assert profile.corner_integrity.score > 0
        assert profile.edge_integrity.score > 0
        assert "spine_integrity" in profile.derived
        assert len(evidence.evidence) > 0


class TestConditionGrading:
    """Tests for condition-based grading."""

    def test_perfect_condition_grade(self):
        profile = ConditionProfile()
        result = compute_grade_from_profile(profile)

        assert result.current_grade == 10.0
        assert result.total_deduction == 0.0

    def test_minor_damage_grade(self):
        profile = ConditionProfile()
        profile.corner_integrity.score = 0.2
        profile.edge_integrity.score = 0.1

        # v2 (cg_points_v1) score space: corner 0.2 x 15.75 pts = 3.15 pts,
        # edge 0.1 x 15.75 pts = 1.575 pts -> 4.725 pts total deduction ->
        # score 95.275, which falls below the 9.6 band floor (95.8) but stays
        # above the 9.4 floor (93.7) -> grade 9.4.
        result = compute_grade_from_profile(profile)

        # Score-space translation of "minor damage lowers the grade": points
        # must actually be deducted, landing the grade in the near-mint range.
        assert result.total_deduction > 0
        assert result.current_grade < 10.0
        assert result.current_grade >= 9.0

    def test_major_damage_grade(self):
        profile = ConditionProfile()
        profile.structural_integrity.score = 0.8
        profile.surface_integrity.score = 0.5

        result = compute_grade_from_profile(profile)

        assert result.current_grade < 5.0
        assert "structural_damage" in str(result.caps_applied)

    def test_grade_has_explanation(self):
        profile = ConditionProfile()
        profile.corner_integrity.score = 0.5

        # v2 (cg_points_v1) score space: 0.5 x 15.75 pts = 7.875 pts deducted
        # from corner_integrity; the breakdown must attribute those points.
        result = compute_grade_from_profile(profile)

        assert result.deduction_breakdown.get("corner_integrity", 0) > 0

    def test_potential_grade_calculation(self):
        profile = ConditionProfile()
        profile.surface_integrity.score = 0.4  # Pressable

        result = compute_grade_from_profile(profile)

        # Potential should be higher than current (if different enough)
        assert result.potential_grade >= result.current_grade


class TestIntegration:
    """Integration tests for full pipeline."""

    def test_full_pipeline(self):
        """Test complete flow: detections -> profile -> grade."""
        mapper = get_defect_mapper()

        # Simulate SAHI detections
        detections = [
            SAHIDetection(
                id="1", defect_type="corner_crease", bbox=[0, 0, 30, 30], severity=4
            ),
            SAHIDetection(
                id="2", defect_type="edge_crease", bbox=[100, 0, 20, 10], severity=5
            ),
            SAHIDetection(
                id="3", defect_type="stain", bbox=[200, 200, 50, 50], severity=3
            ),
        ]

        # Map to condition profile
        profile, evidence = mapper.map_detections(detections)

        # Compute grade
        result = compute_grade_from_profile(profile)

        # Verify
        assert profile.raw_detection_count == 3
        assert result.current_grade > 0.5
        assert result.current_grade <= 10.0
        assert len(evidence.evidence) >= 3  # At least one per detection

        # Evidence should be traceable
        for ev in evidence.evidence:
            assert ev.detection_id in ["1", "2", "3"]


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
