from __future__ import annotations

from app.services.proposal_sanity_filter import (
    ProposalSanityFilterConfig,
    apply_edge_border_sanity_filter,
    edge_border_sanity_reasons,
)


IMAGE_SIZE = (1000, 1000)


def _proposal(class_name: str, bbox: list[float], confidence: float = 0.90) -> dict:
    return {
        "class_name": class_name,
        "class_id": 0,
        "bbox": bbox,
        "confidence": confidence,
        "source": "rfdetr",
    }


def test_edge_border_sanity_rejects_corner_wear_border_strip():
    detection = _proposal("corner_wear", [0.0, 5.0, 300.0, 30.0], 0.95)

    reasons = edge_border_sanity_reasons(detection, image_size=IMAGE_SIZE)

    assert "geometry_reject" in reasons
    assert "class_border_strip" in reasons


def test_edge_border_sanity_uses_class_specific_border_confidence_for_tear_chip():
    low_conf = _proposal("tear_chip", [0.0, 5.0, 300.0, 30.0], 0.19)
    high_conf = _proposal("tear_chip", [0.0, 5.0, 300.0, 30.0], 0.25)

    assert "low_conf_border_strip" in edge_border_sanity_reasons(
        low_conf,
        image_size=IMAGE_SIZE,
    )
    assert edge_border_sanity_reasons(high_conf, image_size=IMAGE_SIZE) == []


def test_edge_border_sanity_keeps_detached_cover_full_cover_but_rejects_localized_full_cover():
    detached_cover = _proposal("detached_cover", [80.0, 80.0, 850.0, 850.0], 0.92)
    tear_chip = _proposal("tear_chip", [80.0, 80.0, 850.0, 850.0], 0.92)

    assert edge_border_sanity_reasons(detached_cover, image_size=IMAGE_SIZE) == []
    tear_reasons = edge_border_sanity_reasons(tear_chip, image_size=IMAGE_SIZE)
    assert "full_cover_like" in tear_reasons
    assert "unmasked_large_box" in tear_reasons


def test_edge_border_sanity_preserves_spine_issue_alias_as_spine_issue():
    detection = _proposal("spine_split", [20.0, 150.0, 35.0, 300.0], 0.08)

    kept, stats = apply_edge_border_sanity_filter(
        [detection],
        image_size=IMAGE_SIZE,
    )

    assert len(kept) == 1
    assert stats.rejected_detections == 0


def test_edge_border_sanity_class_floor_rejects_low_confidence_staple_issue():
    detection = _proposal("staple_issue", [20.0, 450.0, 60.0, 60.0], 0.09)

    kept, stats = apply_edge_border_sanity_filter(
        [detection],
        image_size=IMAGE_SIZE,
    )

    assert kept == []
    assert stats.rejected_detections == 1
    assert stats.reason_counts["below_adjusted_floor"] == 1


def test_edge_border_sanity_disabled_records_counts_without_rejecting():
    config = ProposalSanityFilterConfig(enabled=False)
    detection = _proposal("corner_wear", [0.0, 5.0, 300.0, 30.0], 0.95)

    kept, stats = apply_edge_border_sanity_filter(
        [detection],
        image_size=IMAGE_SIZE,
        config=config,
    )

    assert len(kept) == 1
    assert stats.enabled is False
    assert stats.raw_detections == 1
    assert stats.kept_detections == 1
    assert stats.rejected_detections == 0
