import pytest

from app.services.defect_class_relationships import (
    class_consensus_credit,
    classes_can_fuse_for_proposal,
    fusion_family_for_class,
)


def test_proposal_fusion_allows_adjacent_classes_with_same_fusion_family():
    assert classes_can_fuse_for_proposal("spine_stress", "crease_bend") is True
    assert fusion_family_for_class("spine_stress") == "elongated_structural"
    assert fusion_family_for_class("crease_bend") == "elongated_structural"


def test_proposal_fusion_rejects_adjacent_classes_from_different_fusion_families():
    assert classes_can_fuse_for_proposal("corner_wear", "surface_wear") is False
    assert fusion_family_for_class("corner_wear") == "structural_edge"
    assert fusion_family_for_class("surface_wear") == "diffuse"


def test_class_consensus_credit_separates_adjacent_from_unrelated_disagreement():
    assert class_consensus_credit("crease_bend", "crease_bend") == pytest.approx(1.0)
    assert class_consensus_credit("crease_bend", "spine_stress") == pytest.approx(0.75)
    assert class_consensus_credit("crease_bend", "stain") == pytest.approx(0.0)
