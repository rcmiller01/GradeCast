from __future__ import annotations

from types import SimpleNamespace

from PIL import Image

from app.harness.crop_service import CropService
from app.harness.family_judge_harness import render_judge_prompt, render_memory_context
from app.harness.judge_packet_builder import build_judge_packet
from app.harness.schemas.judge_packet import JudgePacket
from app.models.premium import ViewSlot


def _card() -> dict:
    return {
        "family_id": "stain_discoloration",
        "card_version": "1.0",
        "canonical_classes": ["stain", "water_damage"],
        "vlm_response_constraints": {
            "allowed_subtypes": ["small_spot", "other_uncertain"],
            "allowed_impostor_hypotheses": ["printed_texture", "glare", "none"],
        },
        "deduction_points": {"trace": 0, "minor": -5, "moderate": -15},
    }


def _packet(**overrides) -> JudgePacket:
    crop = CropService().extract(
        Image.new("RGB", (400, 600), (120, 120, 120)),
        [40.0, 60.0, 80.0, 100.0],
        ViewSlot.FRONT_FLAT,
    )
    kwargs = {
        "detection": {
            "detection_id": "det-1",
            "class_name": "stain",
            "bbox": [40.0, 60.0, 80.0, 100.0],
            "confidence": 0.83,
            "source": "yolo_sahi",
            "consensus_sources": ["rfdetr", "yolo_sahi"],
            "crop_key": crop.key,
            "image_id": "img-1",
            "job_id": "job-1",
        },
        "crop": crop,
        "family_id": "stain_discoloration",
        "family_card": _card(),
        "view_slot": ViewSlot.FRONT_FLAT.value,
        "location_text": "upper-left",
        "cover_context": "Cover side: front (spine is on the LEFT edge)\n",
        "knowledge_card_context": "Family knowledge card: stain_discoloration v1.0\n",
        "class_hint": "Cover side: front (spine is on the LEFT edge)\nFamily knowledge card\n",
        "canonical_classes": ["stain", "water_damage", "surface_wear"],
        "describe_result": SimpleNamespace(
            success=True,
            description="Irregular spot on the paper.",
            suggested_class="stain",
            likely_defect=True,
            severity_estimate=3,
            location_in_crop="top-left",
        ),
    }
    kwargs.update(overrides)
    return build_judge_packet(**kwargs)


def test_judge_packet_serializes_and_carries_versions():
    packet = _packet()

    dumped = packet.model_dump(mode="json")
    round_tripped = JudgePacket.model_validate(dumped)

    assert round_tripped.packet_id.startswith("judgepkt_")
    assert round_tripped.packet_schema_version == "judge_packet.v1"
    assert round_tripped.prompt_policy_version == "family_judge_prompt.v5_tonal_existence"
    assert round_tripped.memory_policy_version == "experience_memory.v1"
    assert round_tripped.family_card_version == "1.0"
    assert round_tripped.prompt_example_counts() == {
        "success": 0,
        "caution": 0,
        "correction": 0,
    }


def test_judge_packet_builder_is_deterministic_for_same_inputs():
    first = _packet()
    second = _packet()

    assert first.packet_id == second.packet_id
    assert first.bbox_norm_xyxy == [0.1, 0.1, 0.3, 0.266667]
    assert first.crop_bounds_xyxy
    assert first.crop_size
    assert first.consensus_sources == ["rfdetr", "yolo_sahi"]
    assert first.describe_model_context["suggested_class"] == "stain"


def test_judge_packet_can_carry_shadow_memory_examples():
    packet = _packet(
        memory_mode="shadow",
        success_examples=[
            {
                "record_id": "rec-1",
                "family_id": "stain_discoloration",
                "candidate_class": "stain",
                "final_class": "stain",
                "human_action": "accepted",
                "outcome_kind": "visual_positive",
                "retrieval_tags": ["accepted_positive"],
                "outcome_summary": "Accepted localized paper staining.",
                "relevance": 0.91,
            }
        ],
        caution_examples=[
            {
                "record_id": "rec-2",
                "family_id": "stain_discoloration",
                "candidate_class": "stain",
                "human_action": "deleted",
                "outcome_kind": "visual_false_positive",
                "retrieval_tags": ["visual_false_positive"],
                "outcome_summary": "Deleted printed shadow false positive.",
            }
        ],
    )

    assert packet.memory_mode == "shadow"
    assert packet.prompt_example_counts() == {
        "success": 1,
        "caution": 1,
        "correction": 0,
    }


def test_render_judge_prompt_keeps_memory_disabled_out_of_prompt():
    packet = _packet()

    prompt = render_judge_prompt(
        packet,
        prompt_template=(
            "Inspect {defect_type} at {location}. "
            "conf={confidence:.2f} sev={severity}. "
            "{describe_context}{class_hint}"
            "Allowed: {canonical_classes}."
        ),
        canonical_classes_text="stain, water_damage, surface_wear",
    )

    assert "Inspect stain at upper-left" in prompt
    assert "Describe model suggested class" in prompt
    assert "Prior accepted examples" not in prompt
    assert render_memory_context(packet) == ""


def test_render_judge_prompt_includes_shadow_memory_examples():
    packet = _packet(
        memory_mode="shadow",
        success_examples=[
            {
                "record_id": "rec-1",
                "family_id": "stain_discoloration",
                "candidate_class": "stain",
                "final_class": "stain",
                "human_action": "accepted",
                "outcome_kind": "visual_positive",
                "outcome_summary": "Accepted irregular stain.",
                "evidence_summary": "Irregular brown paper mark.",
            }
        ],
    )

    prompt = render_judge_prompt(
        packet,
        prompt_template="{class_hint}",
        canonical_classes_text="stain",
    )

    assert "Prior accepted examples:" in prompt
    assert "outcome_kind=visual_positive" in prompt
    assert "Accepted irregular stain" in prompt


def test_render_judge_prompt_labels_false_positive_memory():
    packet = _packet(
        memory_mode="shadow",
        caution_examples=[
            {
                "record_id": "rec-1",
                "family_id": "stain_discoloration",
                "candidate_class": "stain",
                "human_action": "deleted",
                "outcome_kind": "visual_false_positive",
                "retrieval_tags": ["visual_false_positive"],
                "outcome_summary": "Deleted printed texture false positive.",
                "evidence_summary": "Model claimed irregular brown paper staining.",
            }
        ],
    )

    prompt = render_judge_prompt(
        packet,
        prompt_template="{class_hint}",
        canonical_classes_text="stain",
    )

    assert "Prior visual false-positive caution examples:" in prompt
    assert "tags=visual_false_positive" in prompt
    assert "human_outcome=Deleted printed texture false positive." in prompt
    assert "rejected_model_claim=Model claimed irregular brown paper staining." in prompt
