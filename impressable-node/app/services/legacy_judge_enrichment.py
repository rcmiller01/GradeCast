"""Blind legacy-proposal access to the locked production visual judge.

This module deliberately exposes a narrow input surface: pixels, one native
``xywh`` box, and one claimed family.  Audit state and legacy truth never enter
the production judge packet.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Sequence

from PIL import Image

from app.harness.experience_retriever import RetrievedJudgeExperience
from app.harness.judge_packet_builder import judge_prompt_policy_version
from app.harness.usage_context import OpenRouterJobBudgetExceeded
from app.models.premium import ViewSlot
from app.services.harness_pipeline import HarnessPipelineService


def _native_bbox(values: Sequence[Any], image: Image.Image) -> list[float]:
    if len(values) != 4:
        raise ValueError("Legacy judge enrichment requires one native xywh bbox")
    try:
        x, y, width, height = [float(value) for value in values]
    except (TypeError, ValueError) as exc:
        raise ValueError("Legacy judge enrichment bbox values must be numeric") from exc
    if width <= 0 or height <= 0:
        raise ValueError("Legacy judge enrichment bbox must have positive area")
    x = max(0.0, min(float(image.width), x))
    y = max(0.0, min(float(image.height), y))
    width = max(1.0, min(float(image.width) - x, width))
    height = max(1.0, min(float(image.height) - y, height))
    return [x, y, width, height]


def _blind_detection(
    *,
    family: str,
    bbox_xywh: Sequence[Any],
    image: Image.Image,
) -> dict[str, Any]:
    """Build the complete and intentionally minimal judge-side detection."""
    claimed_family = str(family or "").strip()
    if not claimed_family:
        raise ValueError("Legacy judge enrichment requires a claimed family")
    bbox = _native_bbox(bbox_xywh, image)
    identity = json.dumps(
        {"family": claimed_family, "bbox": bbox, "size": image.size},
        sort_keys=True,
        separators=(",", ":"),
    )
    detection_id = "blind_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
    return {
        "detection_id": detection_id,
        "class_name": claimed_family,
        "class_id": -1,
        "bbox": bbox,
        # Neutral proposal confidence. It is not rendered by the locked compact
        # prompt and must not smuggle legacy truth strength into the judge.
        "confidence": 0.5,
        "source": "legacy_enrichment",
        "image_id": "blind_legacy_image",
        "job_id": "blind_legacy_job",
        "image_width": image.width,
        "image_height": image.height,
    }


def _raw_notes(judge: dict[str, Any]) -> str:
    fields = (
        "visual_evidence",
        "reason",
        "context_crosscheck",
        "zoom_crosscheck",
        "why_not_alternative",
        "box_edit_reason",
    )
    notes = [str(judge.get(field) or "").strip() for field in fields]
    return " | ".join(note for note in notes if note)


async def judge_blind_legacy_proposal(
    service: HarnessPipelineService,
    *,
    image: Image.Image,
    bbox_xywh: Sequence[Any],
    family: str,
) -> dict[str, Any]:
    """Judge one legacy claim through the locked production combined primary.

    The signature is the blindness boundary. Callers cannot pass status,
    severity, first-pass output, audit history, or wave provenance.
    """
    rgb = image.convert("RGB")
    detection = _blind_detection(family=family, bbox_xywh=bbox_xywh, image=rgb)
    service._refresh_detection_crops([detection], rgb, ViewSlot.FRONT_FLAT)
    runtime = service._lane_runtime
    context_crop = runtime._crop_service.get(detection["judge_context_crop_key"])
    zoom_crop = runtime._crop_service.get(detection["judge_zoom_crop_key"])
    if context_crop is None or zoom_crop is None:
        raise RuntimeError("Production reviewer sheets were not constructed")

    empty_memory = RetrievedJudgeExperience()
    prompt = runtime._qwen_codex_compact_combined_primary_prompt(
        detection=detection,
        active_memory=empty_memory,
        exemplar_rows=[],
    )
    judge = await runtime._judge_detection_single(
        detection,
        context_crop,
        None,
        view_slot=ViewSlot.FRONT_FLAT,
        visual_pass="combined_primary",
        run_shadow_memory=False,
        active_memory=empty_memory,
        visual_crops=[context_crop, zoom_crop],
        prompt_override=prompt,
        compact_critic_prompt=True,
    )
    judge = dict(judge or {})
    reason = str(judge.get("reason") or "")
    if judge.get("verdict") == "abstain" and "hard stop reached" in reason:
        raise OpenRouterJobBudgetExceeded(reason)
    if judge.get("verdict") == "abstain" and reason.startswith("api_error:"):
        # The production lane intentionally converts provider transport errors
        # into abstentions so live grading can continue.  Enrichment cannot
        # persist those as independent verdicts: they must remain retryable and
        # consume the same hard attempt budget as any other provider failure.
        raise RuntimeError(reason)
    return {
        "verdict": str(judge.get("verdict") or "abstain"),
        "confidence": judge.get("adjusted_confidence"),
        "review_reasons": list(judge.get("review_reasons") or []),
        "raw_notes": _raw_notes(judge),
        "judge_model": judge.get("judge_model"),
        "judge_provider": judge.get("judge_provider"),
        "prompt_policy_version": judge_prompt_policy_version(),
        "judge_payload": judge,
    }
