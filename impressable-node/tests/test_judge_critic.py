from __future__ import annotations

import pytest
from PIL import Image

from app.harness.crop_service import CropService
from app.harness.judge_critic import JudgeCritic
from app.harness.judge_packet_builder import build_judge_packet
from app.harness.schemas.judge_packet import JudgePacket
from app.models.premium import ViewSlot


def _card(family_id: str = "stain_discoloration", classes: list[str] | None = None) -> dict:
    return {
        "family_id": family_id,
        "card_version": "1.0",
        "canonical_classes": classes or ["stain", "water_damage"],
        "vlm_response_constraints": {
            "allowed_subtypes": ["small_spot", "tide_line", "other_uncertain"],
            "allowed_impostor_hypotheses": ["printed_texture", "glare", "none"],
        },
        "deduction_points": {"trace": 0, "minor": -5, "moderate": -15},
    }


def _packet(
    *,
    class_name: str = "stain",
    family_id: str = "stain_discoloration",
    family_classes: list[str] | None = None,
    canonical_classes: list[str] | None = None,
    source: str = "yolo_sahi",
    proposal_only: bool = False,
    clean_reference_evidence: dict | None = None,
) -> JudgePacket:
    crop = CropService().extract(
        Image.new("RGB", (400, 600), (120, 120, 120)),
        [40.0, 60.0, 80.0, 100.0],
        ViewSlot.FRONT_FLAT,
    )
    detection = {
        "detection_id": "det-1",
        "class_name": class_name,
        "bbox": [40.0, 60.0, 80.0, 100.0],
        "confidence": 0.83,
        "source": source,
        "proposal_only": proposal_only,
        "consensus_sources": [source],
        "crop_key": crop.key,
    }
    if clean_reference_evidence is not None:
        detection["clean_reference_evidence"] = clean_reference_evidence

    return build_judge_packet(
        detection=detection,
        crop=crop,
        family_id=family_id,
        family_card=_card(family_id, family_classes),
        view_slot=ViewSlot.FRONT_FLAT.value,
        location_text="upper-left",
        cover_context="Cover side: front (spine is on the LEFT edge)\n",
        knowledge_card_context="Family knowledge card\n",
        class_hint="Family knowledge card\n",
        canonical_classes=canonical_classes
        or ["stain", "water_damage", "surface_wear", "color_fading", "corner_wear"],
    )


def _valid_judge(**overrides) -> dict:
    judge = {
        "verdict": "confirm",
        "corrected_class": "same",
        "raw_corrected_class": "same",
        "canonical_class": "stain",
        "subtype": "small_spot",
        "severity_label": "minor",
        "severity_score_1_to_10": 3,
        "deduction_points_suggested": -5,
        "impostor_hypothesis": "none",
        "visual_evidence": "Irregular stain ring visible on the paper.",
        "reason": "Localized paper staining with irregular boundary.",
    }
    judge.update(overrides)
    return judge


def test_judge_critic_accepts_valid_confirmed_output():
    result = JudgeCritic().critique(_packet(), _valid_judge())

    assert result.passed is True
    assert result.severity == "pass"
    assert result.reasons == []


def test_judge_critic_validates_folded_corrected_class_before_raw_legacy_label():
    packet = _packet(
        class_name="spine_stress",
        family_id="spine_defects",
        family_classes=["spine_issue"],
        canonical_classes=["spine_issue", "corner_wear"],
    )
    result = JudgeCritic().critique(
        packet,
        _valid_judge(
            corrected_class="spine_issue",
            raw_corrected_class="spine_stress",
            canonical_class="spine_issue",
            visual_evidence="Short color-breaking spine tick on the paper.",
            reason="Physical stress tick anchored to the spine band.",
        ),
    )

    assert result.passed is True
    assert result.severity == "pass"
    assert "corrected_class_not_canonical" not in result.reasons


@pytest.mark.parametrize(
    ("judge_overrides", "expected_reason"),
    [
        ({"raw_corrected_class": "mystery_smudge", "corrected_class": None}, "corrected_class_not_canonical"),
        ({"raw_corrected_class": "surface_wear", "corrected_class": "surface_wear"}, "corrected_class_outside_active_family"),
        ({"canonical_class": "surface_wear"}, "canonical_class_outside_active_family"),
        ({"subtype": "made_up_subtype"}, "subtype_not_allowed"),
        ({"impostor_hypothesis": "made_up_impostor"}, "impostor_hypothesis_not_allowed"),
        ({"deduction_points_suggested": -99}, "deduction_points_not_allowed"),
        ({"visual_evidence": "", "reason": ""}, "confirmed_without_visual_evidence"),
        (
            {"visual_evidence": "looks unusual", "reason": "unusual"},
            "confirmed_without_physical_cue",
        ),
    ],
)
def test_judge_critic_routes_constraint_violations_to_review(judge_overrides, expected_reason):
    result = JudgeCritic().critique(_packet(), _valid_judge(**judge_overrides))

    assert result.force_review is True
    assert result.severity == "review"
    assert expected_reason in result.reasons


def test_judge_critic_routes_reject_without_reason_to_review():
    result = JudgeCritic().critique(
        _packet(),
        {
            "verdict": "reject",
            "corrected_class": None,
            "impostor_hypothesis": "none",
            "reason": "",
            "visual_evidence": "",
        },
    )

    assert result.force_review is True
    assert "rejected_without_reason" in result.reasons


def test_judge_critic_keeps_reasoned_reject_safe():
    result = JudgeCritic().critique(
        _packet(),
        {
            "verdict": "reject",
            "corrected_class": None,
            "impostor_hypothesis": "printed_texture",
            "reason": "Printed texture, not paper damage.",
            "visual_evidence": "",
        },
    )

    assert result.passed is True


def test_judge_critic_routes_unverified_dino_proposal_to_review():
    result = JudgeCritic().critique(
        _packet(
            class_name="dino_reference_anomaly",
            family_id="generic",
            family_classes=[],
            source="dino_reference_delta",
            proposal_only=True,
        ),
        _valid_judge(
            corrected_class="none",
            raw_corrected_class="none",
            canonical_class=None,
            visual_evidence="Visible paper chip near the edge.",
            reason="Paper chip is visible.",
        ),
        detection={"source": "dino_reference_delta", "proposal_only": True},
    )

    assert result.force_review is True
    assert "proposal_only_dino_without_canonical_class" in result.reasons


def test_judge_critic_requires_clean_reference_for_color_fading():
    result = JudgeCritic().critique(
        _packet(
            class_name="color_fading",
            family_id="color_printing_defects",
            family_classes=["color_fading"],
        ),
        _valid_judge(
            canonical_class="color_fading",
            visual_evidence="Broad fading visible on the paper.",
            reason="Sun fading across cover inks.",
        ),
    )

    assert result.force_review is True
    assert "color_fading_without_clean_reference" in result.reasons


def test_judge_critic_accepts_color_fading_with_clean_reference():
    result = JudgeCritic().critique(
        _packet(
            class_name="color_fading",
            family_id="color_printing_defects",
            family_classes=["color_fading"],
            clean_reference_evidence={"delta": "broad red channel loss"},
        ),
        _valid_judge(
            canonical_class="color_fading",
            visual_evidence="Broad fading visible on the paper.",
            reason="Sun fading across cover inks.",
        ),
    )

    assert "color_fading_without_clean_reference" not in result.reasons


def test_judge_critic_routes_ambiguous_stain_texture_to_review():
    result = JudgeCritic().critique(
        _packet(),
        _valid_judge(
            visual_evidence="Printed halftone texture with glare.",
            reason="Looks like printed color texture.",
        ),
    )

    assert result.force_reject is True
    assert result.force_review is False
    assert result.severity == "reject"
    assert "stain_water_foxing_ambiguous_texture" in result.reasons


def test_judge_critic_routes_surface_wear_lighting_only_to_reject():
    result = JudgeCritic().critique(
        _packet(
            class_name="surface_wear",
            family_id="surface_wear",
            family_classes=["surface_wear"],
        ),
        _valid_judge(
            canonical_class="surface_wear",
            visual_evidence="Lighting glare on glossy cover.",
            reason="Reflection from lighting.",
            deduction_points_suggested=0,
        ),
    )

    assert result.force_reject is True
    assert result.force_review is False
    assert result.severity == "reject"
    assert "surface_wear_lighting_only" in result.reasons
