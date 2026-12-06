"""Build deterministic JudgePacket objects for family VLM calls."""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Mapping, Sequence

from app.harness.crop_service import CropArtifact
from app.harness.schemas._version import JUDGE_PACKET_SCHEMA_VERSION
from app.harness.schemas.judge_packet import JudgePacket, JudgePacketExample

DEFAULT_PROMPT_POLICY_VERSION = "family_judge_prompt.v5_tonal_existence"
DEFAULT_MEMORY_POLICY_VERSION = "experience_memory.v1"


def _policy_version(env_name: str, default: str) -> str:
    value = os.getenv(env_name)
    return value.strip() if value and value.strip() else default


def judge_prompt_policy_version() -> str:
    return _policy_version("PREMIUM_JUDGE_PROMPT_POLICY_VERSION", DEFAULT_PROMPT_POLICY_VERSION)


def judge_memory_policy_version() -> str:
    return _policy_version("PREMIUM_MEMORY_POLICY_VERSION", DEFAULT_MEMORY_POLICY_VERSION)


def judge_packet_schema_version() -> str:
    return _policy_version("PREMIUM_JUDGE_PACKET_SCHEMA_VERSION", JUDGE_PACKET_SCHEMA_VERSION)


def _float_list(values: Sequence[Any], size: int) -> list[float]:
    out = [float(v) for v in values[:size]]
    if len(out) != size:
        raise ValueError(f"Expected {size} bbox values, got {len(out)}")
    return out


def _bbox_norm_xyxy(bbox_xywh: Sequence[float], image_width: int, image_height: int) -> list[float]:
    x, y, w, h = [float(v) for v in bbox_xywh]
    width = max(float(image_width), 1.0)
    height = max(float(image_height), 1.0)
    return [
        round(max(0.0, min(1.0, x / width)), 6),
        round(max(0.0, min(1.0, y / height)), 6),
        round(max(0.0, min(1.0, (x + w) / width)), 6),
        round(max(0.0, min(1.0, (y + h) / height)), 6),
    ]


def _confidence(value: Any) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


def _stable_packet_id(parts: Mapping[str, Any]) -> str:
    material = json.dumps(parts, sort_keys=True, separators=(",", ":"), default=str)
    return "judgepkt_" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:24]


def _source(detection: Mapping[str, Any]) -> str:
    return str(detection.get("source") or detection.get("detector_source") or "detector")


def _consensus_sources(detection: Mapping[str, Any]) -> list[str]:
    sources = detection.get("consensus_sources") or []
    if not isinstance(sources, list):
        sources = [sources]
    clean = sorted({str(source) for source in sources if str(source or "").strip()})
    return clean or [_source(detection)]


def _clean_reference_evidence(detection: Mapping[str, Any]) -> dict[str, Any] | None:
    for key in ("clean_reference_evidence", "clean_diff_evidence", "reference_evidence"):
        value = detection.get(key)
        if isinstance(value, dict) and value:
            return dict(value)
    return None


def _dino_reference_evidence(detection: Mapping[str, Any]) -> dict[str, Any] | None:
    for key in ("dino_reference_evidence", "dino_evidence", "dino"):
        value = detection.get(key)
        if isinstance(value, dict) and value:
            return dict(value)
    return None


def _describe_context(describe_result: Any) -> dict[str, Any] | None:
    if not describe_result or not getattr(describe_result, "success", False):
        return None
    return {
        "description": str(getattr(describe_result, "description", "") or ""),
        "suggested_class": str(getattr(describe_result, "suggested_class", "") or "none"),
        "likely_defect": bool(getattr(describe_result, "likely_defect", False)),
        "severity_estimate": getattr(describe_result, "severity_estimate", None),
        "location_in_crop": getattr(describe_result, "location_in_crop", None),
        "features": list(getattr(describe_result, "features", None) or []),
    }


def _allowed_response_schema(
    family_card: Mapping[str, Any] | None,
    canonical_classes: Sequence[str],
) -> dict[str, Any]:
    card = dict(family_card or {})
    constraints = card.get("vlm_response_constraints") or {}
    return {
        "verdict": ["confirm", "reject"],
        "corrected_class": ["same", "none", *canonical_classes],
        "canonical_classes": list(canonical_classes),
        "family_canonical_classes": list(card.get("canonical_classes") or []),
        "allowed_subtypes": list(constraints.get("allowed_subtypes") or []),
        "allowed_impostor_hypotheses": list(
            constraints.get("allowed_impostor_hypotheses") or []
        ),
        "severity_labels": ["trace", "minor", "moderate", "major", "severe"],
        "deduction_points": card.get("deduction_points") or {},
        "box_fit": [
            "tight",
            "too_large",
            "too_small",
            "shifted",
            "wrong_target",
            "needs_split",
            "uncertain",
        ],
        "box_edit_hint": [
            "none",
            "expand",
            "shrink",
            "shift",
            "rebox",
            "split",
            "delete",
            "uncertain",
        ],
        "corrected_bbox_xywh": "null or [x, y, w, h] full-image pixels",
    }


def _examples(raw_examples: Sequence[Mapping[str, Any]] | None) -> list[JudgePacketExample]:
    return [JudgePacketExample.model_validate(example) for example in (raw_examples or [])]


def build_judge_packet(
    *,
    detection: Mapping[str, Any],
    crop: CropArtifact,
    family_id: str,
    family_card: Mapping[str, Any] | None,
    view_slot: str,
    location_text: str,
    cover_context: str,
    knowledge_card_context: str,
    class_hint: str,
    canonical_classes: Sequence[str],
    describe_result: Any = None,
    image_id: str | None = None,
    job_id: str | None = None,
    success_examples: Sequence[Mapping[str, Any]] | None = None,
    caution_examples: Sequence[Mapping[str, Any]] | None = None,
    correction_examples: Sequence[Mapping[str, Any]] | None = None,
    memory_mode: str = "disabled",
) -> JudgePacket:
    bbox_xywh = _float_list(detection.get("bbox") or [], 4)
    candidate_id = str(detection.get("detection_id") or detection.get("candidate_id") or "")
    if not candidate_id:
        candidate_id = _stable_packet_id({"bbox": bbox_xywh, "class": detection.get("class_name")})
    candidate_class = str(detection.get("class_name") or "unknown")
    resolved_image_id = str(
        image_id
        or detection.get("image_id")
        or detection.get("source_image_id")
        or detection.get("audit_session_id")
        or "unknown_image"
    )
    resolved_job_id = str(job_id or detection.get("job_id") or resolved_image_id)
    prompt_policy = judge_prompt_policy_version()
    memory_policy = judge_memory_policy_version()
    packet_schema = judge_packet_schema_version()

    stable_id_parts = {
        "schema": packet_schema,
        "prompt_policy": prompt_policy,
        "memory_policy": memory_policy,
        "job_id": resolved_job_id,
        "image_id": resolved_image_id,
        "view": view_slot,
        "candidate_id": candidate_id,
        "candidate_class": candidate_class,
        "family_id": family_id,
        "bbox_xywh": bbox_xywh,
        "detector_source": _source(detection),
        "crop_bounds_xyxy": [float(value) for value in getattr(crop, "crop_xyxy", [])],
        "crop_size": [int(crop.image.width), int(crop.image.height)],
        "memory_mode": memory_mode,
    }

    card = dict(family_card or {})
    return JudgePacket(
        packet_id=_stable_packet_id(stable_id_parts),
        packet_schema_version=packet_schema,
        job_id=resolved_job_id,
        image_id=resolved_image_id,
        view=view_slot,
        candidate_id=candidate_id,
        candidate_class=candidate_class,
        candidate_family_id=family_id,
        bbox_xywh=bbox_xywh,
        bbox_norm_xyxy=_bbox_norm_xyxy(bbox_xywh, crop.image_width, crop.image_height),
        crop_bounds_xyxy=[float(value) for value in getattr(crop, "crop_xyxy", [])],
        crop_size=[int(crop.image.width), int(crop.image.height)],
        detector_confidence=_confidence(detection.get("confidence", 0.0)),
        detector_source=_source(detection),
        consensus_sources=_consensus_sources(detection),
        crop_artifact_id=str(detection.get("crop_key") or crop.key),
        context_crop_artifact_id=crop.key,
        clean_reference_evidence=_clean_reference_evidence(detection),
        dino_reference_evidence=_dino_reference_evidence(detection),
        geometry_features=dict(detection.get("geometry_features") or {})
        if isinstance(detection.get("geometry_features"), dict)
        else None,
        heuristic_features=dict(detection.get("heuristic_features") or {})
        if isinstance(detection.get("heuristic_features"), dict)
        else None,
        describe_model_context=_describe_context(describe_result),
        family_card_version=str(card.get("card_version") or "unknown"),
        family_card=card,
        retrieved_success_examples=_examples(success_examples),
        retrieved_caution_examples=_examples(caution_examples),
        retrieved_correction_examples=_examples(correction_examples),
        allowed_response_schema=_allowed_response_schema(card, canonical_classes),
        prompt_context={
            "location": location_text,
            "cover_context": cover_context,
            "knowledge_card_context": knowledge_card_context,
            "class_hint": class_hint,
        },
        prompt_policy_version=prompt_policy,
        memory_policy_version=memory_policy,
        memory_mode=memory_mode if memory_mode in {"disabled", "shadow", "active"} else "disabled",
    )
