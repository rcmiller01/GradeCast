"""Prompt rendering helpers for the family VLM judge harness."""

from __future__ import annotations

from typing import Any

from app.harness.schemas.judge_packet import JudgePacket, JudgePacketExample


def render_describe_context(packet: JudgePacket) -> str:
    ctx = packet.describe_model_context or {}
    if not ctx:
        return ""
    features = ctx.get("features") or []
    if features:
        lines = []
        for index, feature in enumerate(features, start=1):
            damage = feature.get("physical_damage")
            label = feature.get("family") if damage != "no" else (
                f"not damage ({feature.get('not_damage_kind')})"
            )
            lines.append(
                f"- feature {index}: physical_damage={damage}; {label}; "
                f"severity={feature.get('severity')}; at {feature.get('location_in_crop')}: "
                f"{feature.get('what_is_visible')}"
            )
        return (
            "Describe model findings (check each against the pixels; the describer can be "
            "wrong in either direction):\n" + "\n".join(lines) + "\n"
        )
    likely = "likely defect" if ctx.get("likely_defect") else "likely false positive"
    suggested_class = str(ctx.get("suggested_class") or "none")
    return (
        f'Describe model description: "{ctx.get("description", "")}"\n'
        f'Describe model suggested class: "{suggested_class}"\n'
        "Describe model assessment: "
        f"{likely}, severity={ctx.get('severity_estimate')}/10\n"
    )


def _example_line(example: JudgePacketExample) -> str:
    outcome_kind = str(example.outcome_kind or "").strip().lower()
    is_caution = outcome_kind == "visual_false_positive"
    parts = [
        f"action={example.human_action or 'unknown'}",
        f"class={example.candidate_class or 'unknown'}",
    ]
    if example.outcome_kind:
        parts.append(f"outcome_kind={example.outcome_kind}")
    if example.retrieval_tags:
        parts.append(f"tags={','.join(example.retrieval_tags[:4])}")
    if example.final_class and example.final_class != example.candidate_class:
        parts.append(f"final={example.final_class}")
    if is_caution:
        parts.append(f"human_outcome={example.outcome_summary}")
        if example.evidence_summary:
            parts.append(f"rejected_model_claim={example.evidence_summary}")
    else:
        if example.evidence_summary:
            parts.append(f"visual_evidence={example.evidence_summary}")
        parts.append(f"human_outcome={example.outcome_summary}")
    if example.correction_summary:
        parts.append(f"correction={example.correction_summary}")
    return "; ".join(parts)


def render_memory_context(packet: JudgePacket) -> str:
    if packet.memory_mode == "disabled":
        return ""
    groups: list[tuple[str, list[JudgePacketExample]]] = [
        ("Prior accepted examples", packet.retrieved_success_examples),
        ("Prior visual false-positive caution examples", packet.retrieved_caution_examples),
        ("Prior correction examples", packet.retrieved_correction_examples),
    ]
    lines: list[str] = []
    for title, examples in groups:
        if not examples:
            continue
        lines.append(f"{title}:")
        for example in examples:
            lines.append(f"- {_example_line(example)}")
    if not lines:
        return ""
    return "\n".join(lines) + "\n"


def render_judge_prompt(
    packet: JudgePacket,
    *,
    prompt_template: str,
    canonical_classes_text: str,
    severity: int = 2,
) -> str:
    """Render the current judge prompt from a packet without changing semantics."""

    class_hint = str(packet.prompt_context.get("class_hint") or "")
    memory_context = render_memory_context(packet)
    if memory_context:
        class_hint = f"{class_hint}{memory_context}"

    return prompt_template.format(
        defect_type=packet.candidate_class,
        confidence=packet.detector_confidence,
        location=str(packet.prompt_context.get("location") or ""),
        severity=severity,
        bbox_xywh=packet.bbox_xywh,
        bbox_norm_xyxy=packet.bbox_norm_xyxy,
        crop_bounds_xyxy=packet.crop_bounds_xyxy,
        crop_size=packet.crop_size,
        canonical_classes=canonical_classes_text,
        describe_context=render_describe_context(packet),
        class_hint=class_hint,
    )


def packet_telemetry(packet: JudgePacket) -> dict[str, Any]:
    return {
        "judge_packet_id": packet.packet_id,
        "judge_packet_schema_version": packet.packet_schema_version,
        "judge_prompt_policy_version": packet.prompt_policy_version,
        "judge_memory_policy_version": packet.memory_policy_version,
        "judge_family_card_version": packet.family_card_version,
        "judge_memory_mode": packet.memory_mode,
        "judge_memory_example_counts": packet.prompt_example_counts(),
    }
