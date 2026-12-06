"""Shared helpers that enforce read-model-only premium API responses."""

from __future__ import annotations

import json
from collections import defaultdict
from typing import Any, Dict, Iterable

from app.core.provenance import build_provenance
from app.core.workspace_read_model import WorkspaceReadModel
from app.models.premium import (
    DefectEvidence,
    PremiumGradeResult,
    PressingAnalysis,
    SeverityLevel,
    ViewEvidence,
    ViewSlot,
)

_WORKSPACE_KEYS = {
    "metadata",
    "accepted_defects",
    "notes",
    "review_required",
    "grade_report",
}

_CLASS_IDS = {
    "spine_stress": 0,
    "corner_wear": 1,
    "crease_bend": 2,
    "tear_chip": 3,
    "stain": 4,
    "foxing": 5,
    "surface_wear": 6,
    "writing_marking": 7,
    "tape": 8,
    "spine_split": 9,
    "spine_issue": 9,
    "staple_detached": 10,
    "detached_cover": 11,
    "missing_piece": 12,
    "water_damage": 13,
    "color_fading": 14,
    "staple_issue": 15,
}

_SLOT_MAP = {
    "front_cover": ViewSlot.FRONT_FLAT,
    "back_cover": ViewSlot.BACK_FLAT,
    "angled_front": ViewSlot.FRONT_ANGLED,
    "centerfold": ViewSlot.CENTERFOLD,
    "front_flat": ViewSlot.FRONT_FLAT,
    "back_flat": ViewSlot.BACK_FLAT,
    "front_angled": ViewSlot.FRONT_ANGLED,
    "back_angled": ViewSlot.BACK_ANGLED,
}


def project_premium_payload(payload: PremiumGradeResult | Dict[str, Any]) -> Dict[str, Any]:
    """Return the canonical WorkspaceReadModel dict for any premium payload."""
    if isinstance(payload, dict) and _WORKSPACE_KEYS.issubset(payload.keys()):
        return payload

    raw_payload = payload.model_dump() if isinstance(payload, PremiumGradeResult) else payload
    result = payload if isinstance(payload, PremiumGradeResult) else _coerce_result(payload)
    provenance = _build_payload_provenance(raw_payload)
    return WorkspaceReadModel.from_result(result, provenance=provenance).to_dict()


def _coerce_result(payload: Dict[str, Any]) -> PremiumGradeResult:
    """Convert persisted/stub payloads into PremiumGradeResult."""
    if "comic_id" in payload and "views" in payload:
        return PremiumGradeResult(**payload)

    comic_id = str(payload.get("job_id") or payload.get("comic_id") or "unknown-comic")
    defects = _coerce_defects(payload.get("defects", []))
    views = _build_views(defects)
    pressing = _coerce_pressing(payload.get("pressing") or payload.get("pressing_analysis") or {})

    page_quality = None
    vlm_assessment = payload.get("vlm_assessment") or {}
    if isinstance(vlm_assessment, dict):
        page_quality = vlm_assessment.get("page_quality")

    model_versions = payload.get("model_versions")
    if model_versions is None and payload.get("pipeline_version"):
        model_versions = {"pipeline": str(payload["pipeline_version"])}

    telemetry_snapshot = payload.get("telemetry_snapshot")
    if telemetry_snapshot is None and payload.get("bouncer_health"):
        telemetry_snapshot = {"bouncer_health": payload.get("bouncer_health")}

    return PremiumGradeResult(
        comic_id=comic_id,
        current_grade=str(payload.get("current_grade", "?")),
        potential_grade=str(payload.get("potential_grade", "?")),
        grade_confidence=float(payload.get("grade_confidence", 0.0) or 0.0),
        grade_confidence_status=payload.get("grade_confidence_status"),
        grade_range=payload.get("grade_range"),
        identity=payload.get("identity"),
        slab_metadata=payload.get("slab_metadata"),
        metadata_edits=payload.get("metadata_edits") or [],
        cover_identity_evidence=payload.get("cover_identity_evidence"),
        identity_match_verdict=payload.get("identity_match_verdict"),
        page_quality=page_quality,
        dimension_scores={
            k: float(v) for k, v in (payload.get("dimension_scores") or {}).items()
        },
        views=views,
        defects=defects,
        defect_count=len(defects),
        pressing=pressing,
        warnings=list(payload.get("warnings") or []),
        job_mode=payload.get("job_mode"),
        pipeline_action=payload.get("pipeline_action"),
        grade_scope=payload.get("grade_scope"),
        grading_status=payload.get("grading_status"),
        audit_lock=payload.get("audit_lock"),
        model_version=str(payload.get("model_version") or payload.get("pipeline_version") or "premium-v1"),
        pipeline_ms=float(payload.get("pipeline_ms", 0.0) or 0.0),
        views_processed=len(views),
        model_versions=model_versions,
        policy_version=payload.get("policy_version"),
        telemetry_snapshot=telemetry_snapshot,
        auto_accept_summary=payload.get("auto_accept_summary"),
    )


def _coerce_defects(entries: Iterable[Dict[str, Any]]) -> list[DefectEvidence]:
    def string_list(value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            value = [value]
        try:
            return [str(item) for item in value if str(item or "").strip()]
        except TypeError:
            text = str(value).strip()
            return [text] if text else []

    defects: list[DefectEvidence] = []
    for idx, raw in enumerate(entries):
        defect_type = str(raw.get("defect_type") or "surface_wear")
        defects.append(
            DefectEvidence(
                id=str(raw.get("id") or f"def-{idx+1}"),
                defect_type=defect_type,
                class_id=int(raw.get("class_id", _CLASS_IDS.get(defect_type, -1))),
                view=_SLOT_MAP.get(str(raw.get("view")), ViewSlot.FRONT_FLAT),
                bbox=[float(v) for v in raw.get("bbox", [0.0, 0.0, 0.0, 0.0])],
                confidence=float(raw.get("confidence", 0.0) or 0.0),
                severity=SeverityLevel(str(raw.get("severity", "minor"))),
                consensus_sources=list(raw.get("consensus_sources") or ["vlm"]),
                consensus_count=int(raw.get("consensus_count", 2)),
                consensus_group_id=raw.get("consensus_group_id"),
                proposal_sources=list(raw.get("proposal_sources") or []),
                proposal_source_count=int(raw.get("proposal_source_count") or 0),
                fused_group_size=int(raw.get("fused_group_size") or 1),
                geometry_snap_attempted=bool(raw.get("geometry_snap_attempted")),
                geometry_snap_applied=bool(raw.get("geometry_snap_applied")),
                geometry_snap_source=raw.get("geometry_snap_source"),
                geometry_snap_original_bbox=raw.get("geometry_snap_original_bbox"),
                geometry_snap_reason=raw.get("geometry_snap_reason"),
                geometry_snap_reject_reason=raw.get("geometry_snap_reject_reason"),
                geometry_snap_iou=raw.get("geometry_snap_iou"),
                geometry_snap_area_ratio=raw.get("geometry_snap_area_ratio"),
                audit_auto_accept=bool(raw.get("audit_auto_accept")),
                auto_accept_policy_version=raw.get("auto_accept_policy_version"),
                auto_accept_reason=raw.get("auto_accept_reason"),
                auto_accept_accept_rate=raw.get("auto_accept_accept_rate"),
                auto_accept_labeled_samples=raw.get("auto_accept_labeled_samples"),
                auto_accept_min_confidence=raw.get("auto_accept_min_confidence"),
                auto_accept_training_export_eligible=bool(
                    raw.get("auto_accept_training_export_eligible")
                ),
                auto_accept_training_min_confidence=raw.get(
                    "auto_accept_training_min_confidence"
                ),
                auto_accept_severity_gate_passed=raw.get(
                    "auto_accept_severity_gate_passed"
                ),
                detection_source=str(raw.get("detection_source") or raw.get("source") or "fused"),
                vlm_description=raw.get("vlm_description"),
                vlm_judge_attempted=bool(raw.get("vlm_judge_attempted")),
                vlm_verdict=raw.get("vlm_verdict"),
                vlm_visual_evidence=raw.get("vlm_visual_evidence"),
                vlm_review_reasons=string_list(raw.get("vlm_review_reasons")),
            )
        )
    return defects


def _build_views(defects: list[DefectEvidence]) -> list[ViewEvidence]:
    grouped: dict[ViewSlot, list[DefectEvidence]] = defaultdict(list)
    for defect in defects:
        grouped[defect.view].append(defect)
    return [
        ViewEvidence(
            view=view,
            image_width=1000,
            image_height=1400,
            defects=items,
        )
        for view, items in grouped.items()
    ]


def _coerce_pressing(payload: Dict[str, Any]) -> PressingAnalysis:
    if not payload:
        return PressingAnalysis()
    return PressingAnalysis(
        recommendation=str(payload.get("recommendation", "uncertain")),
        estimated_grade_improvement=payload.get("estimated_grade_improvement")
        or payload.get("grade_lift_estimate"),
    )


def _build_payload_provenance(payload: Dict[str, Any]):
    model_refs = {
        str(key): _model_ref_to_string(value)
        for key, value in (payload.get("model_versions") or {}).items()
    }
    pipeline_version = payload.get("pipeline_version") or payload.get("model_version")
    if pipeline_version and "pipeline" not in model_refs:
        model_refs["pipeline"] = str(pipeline_version)
    run_id = payload.get("job_id") or payload.get("comic_id")
    return build_provenance(model_refs=model_refs, run_id=str(run_id) if run_id else None)


def _model_ref_to_string(value: Any) -> str:
    """Normalize structured model metadata for the provenance string schema."""
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"))
    except TypeError:
        return str(value)
