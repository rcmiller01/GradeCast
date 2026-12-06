from __future__ import annotations

from PIL import Image

from app.services.proposal_geometry import (
    ProposalSnapResult,
    apply_structural_proposal_snaps,
)


def _image() -> Image.Image:
    return Image.new("RGB", (1000, 1400), "white")


def _det(
    *,
    class_name: str = "spine_stress",
    source: str = "yolo",
    bbox: list[float] | None = None,
) -> dict:
    return {
        "detection_id": f"{source}-{class_name}",
        "bbox": bbox or [100.0, 100.0, 40.0, 220.0],
        "confidence": 0.78,
        "class_name": class_name,
        "class_id": 0,
        "view": "front_flat",
        "source": source,
        "proposal_sources": [source],
    }


class FakeSnapper:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def snap(self, image, detection):
        self.calls.append((image, dict(detection)))
        return self.result


def test_structural_family_snap_applies_and_records_metadata():
    snapper = FakeSnapper(
        ProposalSnapResult(
            bbox=[102.0, 104.0, 36.0, 210.0],
            source="sam_box_prompt",
            mask_rle="encoded-mask",
            confidence=0.81,
            reason="mask bounds",
        )
    )

    snapped, stats = apply_structural_proposal_snaps(
        [_det()],
        image=_image(),
        snapper=snapper,
    )

    assert len(snapper.calls) == 1
    assert snapped[0]["bbox"] == [102.0, 104.0, 36.0, 210.0]
    assert snapped[0]["geometry_snap_applied"] is True
    assert snapped[0]["geometry_snap_original_bbox"] == [100.0, 100.0, 40.0, 220.0]
    assert snapped[0]["geometry_snap_source"] == "sam_box_prompt"
    assert snapped[0]["mask_rle"] == "encoded-mask"
    assert stats.as_dict()["eligible_structural"] == 1
    assert stats.as_dict()["attempted"] == 1
    assert stats.as_dict()["applied"] == 1
    assert stats.as_dict()["boxes_resized_after_snap"] == 1


def test_diffuse_family_is_not_sent_to_snapper():
    snapper = FakeSnapper(ProposalSnapResult(bbox=[100.0, 100.0, 40.0, 220.0]))

    snapped, stats = apply_structural_proposal_snaps(
        [_det(class_name="water_damage")],
        image=_image(),
        snapper=snapper,
    )

    assert snapper.calls == []
    assert snapped[0]["geometry_snap_skip_reason"] == "family_not_structural"
    assert stats.as_dict()["skipped_family"] == 1
    assert stats.as_dict()["attempted"] == 0


def test_reference_proposal_source_is_not_sent_to_snapper():
    snapper = FakeSnapper(ProposalSnapResult(bbox=[100.0, 100.0, 40.0, 220.0]))

    snapped, stats = apply_structural_proposal_snaps(
        [_det(class_name="spine_stress", source="dino_reference_delta")],
        image=_image(),
        snapper=snapper,
    )

    assert snapper.calls == []
    assert snapped[0]["geometry_snap_skip_reason"] == "source_excluded"
    assert stats.as_dict()["skipped_source"] == 1


def test_elongated_structural_boxes_reject_over_shrunk_snap():
    snapper = FakeSnapper(
        ProposalSnapResult(
            bbox=[105.0, 150.0, 8.0, 70.0],
            source="sam_box_prompt",
            reason="fragment only",
        )
    )

    snapped, stats = apply_structural_proposal_snaps(
        [_det(class_name="crease_bend", bbox=[100.0, 100.0, 24.0, 260.0])],
        image=_image(),
        snapper=snapper,
    )

    assert snapped[0]["bbox"] == [100.0, 100.0, 24.0, 260.0]
    assert snapped[0]["geometry_snap_applied"] is False
    assert snapped[0]["geometry_snap_reject_reason"] == "elongated_structural_over_shrink"
    assert stats.as_dict()["rejected"] == 1
    assert stats.as_dict()["boxes_resized_after_snap"] == 0
