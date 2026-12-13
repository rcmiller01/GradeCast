"""Projection from grading-pipeline results into cover audit sessions."""

import hashlib
import os
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.core.bbox import VIRTUAL_CANVAS_SIZE, sanitize_virtual_bbox
from app.core.audit_family_policy import severity_required_for_audit_family
from app.models.audit import (
    AuditImportRequest,
    AuditProposalUpsert,
    AuditSessionMetadata,
    AuditSessionUpsert,
    AuditSourceModels,
    AuditStatus,
    AuditView,
    PageColor,
)
from app.models.premium import (
    ComicIssueIdentity,
    DefectEvidence,
    PremiumGradeResult,
    SlabMetadata,
    ViewSlot,
)
from app.services.premium_live_preaccept import (
    LivePreacceptEvaluation,
    evaluate_live_preaccept,
    load_live_preaccept_calibration,
)

AUDIT_VIEWS = {
    ViewSlot.FRONT_FLAT,
    ViewSlot.BACK_FLAT,
    ViewSlot.FRONT_ANGLED,
    ViewSlot.BACK_ANGLED,
    ViewSlot.CENTERFOLD,
}
SEVERITY_BANDS = {
    "trace": 1,
    "negligible": 1,
    "minor": 2,
    "moderate": 3,
    "major": 4,
    "severe": 5,
}


RULER_VIEWS = {"front_flat", "back_flat"}


def cover_outlines_from_grading_result(grade_result: Dict[str, Any], import_id: str) -> Dict[str, List[List[float]]]:
    """Each audited view's cover outline, in audit canvas units, keyed by the audit case id.

    The audit ruler takes its scale from it (a cover is about 10 1/4 in tall). Only the flat front and back with a
    resolved four-corner outline get one: an angled photo is squeezed by perspective (Robert's books read 6.4 to
    6.7 in wide there, against about 7 on the flat views), so a ruler on it would mislead. Coordinates map exactly
    as the finding boxes do.
    """
    result = PremiumGradeResult(**grade_result)
    outlines: Dict[str, List[List[float]]] = {}
    for view in result.views:
        footprint = view.cover_footprint
        if view.view.value not in RULER_VIEWS or footprint is None or footprint.state != "resolved":
            continue
        width = footprint.image_width or view.image_width
        height = footprint.image_height or view.image_height
        if len(footprint.polygon_xy) != 4 or width <= 0 or height <= 0:
            continue
        outlines[f"{import_id}:{view.view.value}"] = [
            [round(x / width * VIRTUAL_CANVAS_SIZE, 2), round(y / height * VIRTUAL_CANVAS_SIZE, 2)]
            for x, y in footprint.polygon_xy
        ]
    return outlines


def build_audit_sessions_from_grading_result(
    request: AuditImportRequest,
) -> List[AuditSessionUpsert]:
    """Project a grading result into all captured premium audit sessions."""
    result = PremiumGradeResult(**request.grade_result)
    import_run_id = request.import_id or _import_run_id_from_result(result)
    source_models = request.source_models or _source_models_from_result(result)
    source_models = source_models.model_copy(
        update={
            "audit_import_run_id": import_run_id,
            "detector_resolution_mode": (
                source_models.detector_resolution_mode
                or _detector_resolution_mode_from_result(result)
            ),
        }
    )
    defects_by_view = _cover_defects_by_view(result)
    dimensions_by_view = _view_dimensions(result)
    view_metadata = _view_metadata(result)
    views = _cover_views(result, request, defects_by_view)
    created_at = datetime.now(timezone.utc)
    base_id = request.import_id or result.comic_id
    identity = result.identity
    audit_metadata = _audit_metadata_from_result(result, identity)
    audit_metadata_edits = list(result.metadata_edits or [])

    sessions: List[AuditSessionUpsert] = []
    rl_group_size = request.rl_group_size
    rl_group_base = request.rl_group_id or f"rl-{base_id}"
    for view_index, view in enumerate(views):
        absolute_rl_index = request.rl_group_offset + view_index
        rl_group_index = (absolute_rl_index // rl_group_size) + 1
        rl_group_id = f"{rl_group_base}-{rl_group_index:05d}"
        proposals = [
            _proposal_from_defect(
                defect,
                index,
                source_models,
                dimensions_by_view.get(view),
                view_metadata.get(view, {}),
                import_run_id,
            )
            for index, defect in enumerate(defects_by_view.get(view, []))
        ]
        image_uri = request.submitted_cover_image_uris.get(_audit_view(view))
        clean_uri = request.clean_reference_image_uris.get(_audit_view(view))
        metadata = view_metadata.get(view, {})
        sessions.append(
            AuditSessionUpsert(
                id=f"{base_id}:{view.value}",
                submission_id=request.submission_id,
                title=(
                    request.title
                    or (identity.series_name if identity else None)
                    or result.comic_id
                ),
                issue=request.issue or (identity.issue_number if identity else None),
                view=_audit_view(view),
                imageUrl=image_uri,
                referenceLabel=(
                    "Clean reference available" if clean_uri else "Clean reference pending"
                ),
                pipelineVersion=result.model_version,
                sourceModels=source_models,
                nativeImageWidth=metadata.get("native_image_width"),
                nativeImageHeight=metadata.get("native_image_height"),
                workingImageWidth=metadata.get("working_image_width"),
                workingImageHeight=metadata.get("working_image_height"),
                usedNativeImage=bool(metadata.get("used_native_image", False)),
                resolutionMode=metadata.get("resolution_mode"),
                pageColor=_page_color(
                    (result.slab_metadata.label_page_quality if result.slab_metadata else None)
                    or result.page_quality
                ),
                createdAt=created_at,
                updatedAt=created_at,
                collectionItemId=request.collection_item_id,
                gcdIssueId=(
                    request.gcd_issue_id
                    if request.gcd_issue_id is not None
                    else (identity.gcd_issue_id if identity else None)
                ),
                rlGroupId=rl_group_id,
                rlGroupIndex=rl_group_index,
                rlGroupSize=rl_group_size,
                submittedCoverImageUri=image_uri,
                cleanReferenceImageUri=clean_uri,
                reviewerId=request.reviewer_id,
                proposals=proposals,
                metadata=audit_metadata,
                metadataEdits=audit_metadata_edits,
            )
        )

    return sessions


def _audit_metadata_from_result(
    result: PremiumGradeResult,
    identity: Optional[ComicIssueIdentity],
) -> Optional[AuditSessionMetadata]:
    """Project result.identity + result.slab_metadata into the audit metadata block.

    Parity with the harness read-model projection (WO-2026-07-17-A): the
    manual JSON import path (POST /audit/import/grading-result) populates the
    same comic-metadata fields a bulk-import job status response surfaces, so
    audit sessions created either way carry identical identity/slab metadata.
    """
    slab: Optional[SlabMetadata] = result.slab_metadata
    verdict = result.identity_match_verdict
    if identity is None and slab is None:
        return None

    return AuditSessionMetadata(
        seriesTitle=identity.series_name if identity else None,
        issueNumber=identity.issue_number if identity else None,
        publisher=identity.publisher if identity else None,
        year=identity.year if identity else None,
        labelGrade=slab.label_grade if slab else None,
        certNo=slab.cert_no if slab else None,
        pageQuality=(slab.label_page_quality if slab else None) or result.page_quality,
        identitySource=identity.source.value if identity else None,
        identityMatchVerdict=verdict.verdict if verdict else None,
    )


def _cover_views(
    result: PremiumGradeResult,
    request: AuditImportRequest,
    defects_by_view: Dict[ViewSlot, List[DefectEvidence]],
) -> List[ViewSlot]:
    views = [
        view.view
        for view in result.views
        if view.view in AUDIT_VIEWS
    ]
    for audit_view in request.submitted_cover_image_uris:
        slot = _view_slot(audit_view)
        if slot not in views:
            views.append(slot)
    for slot in defects_by_view:
        if slot not in views:
            views.append(slot)
    return views or [ViewSlot.FRONT_FLAT, ViewSlot.BACK_FLAT]


def _env_flag(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _hidden_from_audit(defect: DefectEvidence, *, hide_duplicates: bool) -> bool:
    """Boxes the audit page does not draw. Anything grade-eligible or flagged for a human
    is always shown; the rest is hidden when the judge rejected it, or sent it back for a
    rebox or reclass without giving a corrected box or class (owner rule 2026-10-11)."""
    if hide_duplicates and defect.is_duplicate:
        return True
    if defect.grade_eligible or defect.needs_human_review:
        return False
    verdict = str(defect.vlm_verdict or "").strip().lower()
    if _env_flag("PREMIUM_AUDIT_HIDE_JUDGE_REJECTED", True) and (
        verdict == "reject" or defect.vlm_rejected
    ):
        return True
    if (
        _env_flag("PREMIUM_AUDIT_HIDE_UNCORRECTED_REBOX", True)
        and verdict == "review_rebox_reclass"
        and not defect.vlm_corrected_class
        and not (defect.vlm_corrected_bbox_xywh or defect.vlm_corrected_bbox)
    ):
        return True
    return False


def _cover_defects_by_view(result: PremiumGradeResult) -> Dict[ViewSlot, List[DefectEvidence]]:
    by_view: Dict[ViewSlot, List[DefectEvidence]] = {}
    # Locked-merge runs mark same-spot findings as duplicates of one primary; hiding
    # them keeps one proposal per physical spot in the audit (default off).
    hide_duplicates = _env_flag("PREMIUM_AUDIT_HIDE_DUPLICATES", False)
    for view in result.views:
        if view.view in AUDIT_VIEWS and view.defects:
            by_view.setdefault(view.view, []).extend(
                d for d in view.defects if not _hidden_from_audit(d, hide_duplicates=hide_duplicates)
            )

    if by_view:
        return {view: _dedupe_defects(defects) for view, defects in by_view.items()}

    for defect in result.defects:
        if _hidden_from_audit(defect, hide_duplicates=hide_duplicates):
            continue
        view = defect.view if isinstance(defect.view, ViewSlot) else ViewSlot(str(defect.view))
        if view in AUDIT_VIEWS:
            by_view.setdefault(view, []).append(defect)
    return {view: _dedupe_defects(defects) for view, defects in by_view.items()}


def _view_dimensions(result: PremiumGradeResult) -> Dict[ViewSlot, Tuple[int, int]]:
    return {
        view.view: (view.image_width, view.image_height)
        for view in result.views
        if view.image_width > 0 and view.image_height > 0
    }


def _view_metadata(result: PremiumGradeResult) -> Dict[ViewSlot, Dict[str, Any]]:
    return {
        view.view: {
            "native_image_width": view.native_image_width,
            "native_image_height": view.native_image_height,
            "working_image_width": view.working_image_width,
            "working_image_height": view.working_image_height,
            "used_native_image": view.used_native_image,
            "resolution_mode": view.resolution_mode
            or ("native" if view.used_native_image else "working"),
        }
        for view in result.views
    }


def _import_run_id_from_result(result: PremiumGradeResult) -> str:
    telemetry = result.telemetry_snapshot or {}
    versions = result.model_versions or {}
    for value in (
        telemetry.get("premium_job_id"),
        telemetry.get("job_id"),
        versions.get("audit_import_run_id"),
        result.comic_id,
    ):
        if value:
            return str(value)
    return result.comic_id


def _detector_resolution_mode_from_result(result: PremiumGradeResult) -> str:
    versions = result.model_versions or {}
    if versions.get("detector_resolution_mode"):
        return str(versions["detector_resolution_mode"])
    modes = {
        view.resolution_mode or ("native" if view.used_native_image else "working")
        for view in result.views
    }
    if not modes:
        return "unknown"
    return modes.pop() if len(modes) == 1 else "mixed"


def _dedupe_defects(defects: Iterable[DefectEvidence]) -> List[DefectEvidence]:
    seen: set[str] = set()
    deduped: List[DefectEvidence] = []
    for defect in defects:
        if defect.id in seen:
            continue
        seen.add(defect.id)
        deduped.append(defect)
    return deduped


def _proposal_from_defect(
    defect: DefectEvidence,
    index: int,
    source_models: AuditSourceModels,
    image_dimensions: Optional[Tuple[int, int]],
    view_metadata: Dict[str, object],
    import_run_id: str,
) -> AuditProposalUpsert:
    if image_dimensions is None:
        raise ValueError(
            f"Cannot import audit proposal {defect.id}: missing image dimensions "
            f"for {defect.view.value}"
        )
    bbox = _audit_canvas_bbox(defect.bbox, image_dimensions)
    vlm_notes = _vlm_notes(defect)
    severity_band = _severity_band_from_defect(defect)
    demotion_reasons = _auto_accept_demotion_reasons(defect, severity_band)
    review_reasons = list(dict.fromkeys([
        *defect.vlm_review_reasons,
        *demotion_reasons,
    ]))
    live_preaccept = evaluate_live_preaccept(
        load_live_preaccept_calibration().config,
        family=defect.defect_type,
        verdict=defect.vlm_verdict,
        review_reasons=defect.vlm_review_reasons,
    )
    return AuditProposalUpsert(
        id=defect.id,
        family=defect.defect_type,
        originalFamily=defect.defect_type,
        severityBand=severity_band,
        originalSeverityBand=severity_band,
        bbox=bbox,
        originalBbox=bbox,
        status=_audit_status_from_defect(
            defect,
            severity_band=severity_band,
            live_preaccept=live_preaccept,
        ),
        originalStatus=_audit_status_from_defect(
            defect,
            severity_band=severity_band,
            live_preaccept=live_preaccept,
        ),
        source=_source_from_defect(defect),
        consensusGroupId=defect.consensus_group_id,
        proposalSources=defect.proposal_sources or defect.consensus_sources,
        proposalSourceCount=(
            defect.proposal_source_count
            if defect.proposal_source_count
            else len(defect.proposal_sources or [])
        ),
        fusedGroupSize=defect.fused_group_size,
        pressability=_pressability(defect),
        # The record's own default is False, which is not a reading: only an explicit one is carried.
        colorBreak=True if defect.color_break else defect.severity_assessment.color_break,
        dino=_dino_from_defect(defect),
        vlm={
            "mode": "combined",
            "model": source_models.vlm,
            "confidence": defect.confidence,
            "parsed": _has_vlm_notes(defect),
            "evidence": _evidence_from_defect(
                defect,
                source_models=source_models,
                view_metadata=view_metadata,
                import_run_id=import_run_id,
                review_reasons=review_reasons,
                live_preaccept=live_preaccept,
            ),
        },
        vlmNotes=vlm_notes,
        originalVlmNotes=vlm_notes,
        vlmReviewReasons=review_reasons,
        originalVlmReviewReasons=review_reasons,
        reviewerNote="",
        updatedAt=datetime.now(timezone.utc),
    )


def _severity_band_from_defect(defect: DefectEvidence) -> Optional[int]:
    level: object | None = None
    if "severity_assessment" in defect.model_fields_set:
        level = defect.severity_assessment.level
    elif "severity" in defect.model_fields_set:
        level = defect.severity
    if level is None:
        return None
    value = getattr(level, "value", level)
    return SEVERITY_BANDS.get(str(value).lower())


def _audit_status_from_defect(
    defect: DefectEvidence,
    *,
    severity_band: Optional[int] = None,
    live_preaccept: Optional[LivePreacceptEvaluation] = None,
) -> AuditStatus:
    if _auto_accept_demotion_reasons(defect, severity_band):
        return AuditStatus.NEEDS_REVIEW
    if defect.needs_human_review:
        return AuditStatus.NEEDS_REVIEW
    if defect.grade_eligible is True and live_preaccept and live_preaccept.pre_accept:
        return AuditStatus.ACCEPTED
    return AuditStatus.PENDING


def _auto_accept_demotion_reasons(
    defect: DefectEvidence,
    severity_band: Optional[int],
) -> List[str]:
    if not defect.audit_auto_accept:
        return []
    reasons: List[str] = []
    if (
        severity_required_for_audit_family(defect.defect_type)
        and severity_band is None
    ):
        reasons.append("auto_accept_missing_severity")
    if defect.auto_accept_severity_gate_passed is False:
        reasons.append("auto_accept_severity_gate_failed")
    return reasons


def _qa_sample_rate() -> float:
    raw = os.getenv("PREMIUM_AUTO_ACCEPT_QA_SAMPLE_RATE", "0.10").strip()
    try:
        return max(0.0, min(1.0, float(raw)))
    except ValueError:
        return 0.10


def _is_deterministic_qa_sample(proposal_id: str, rate: Optional[float] = None) -> bool:
    selected_rate = _qa_sample_rate() if rate is None else max(0.0, min(1.0, rate))
    if selected_rate <= 0.0:
        return False
    if selected_rate >= 1.0:
        return True
    bucket = int.from_bytes(
        hashlib.sha256(str(proposal_id).encode("utf-8")).digest()[:8],
        "big",
    )
    return (bucket / float(1 << 64)) < selected_rate


def _audit_canvas_bbox(
    bbox: List[float],
    image_dimensions: Optional[Tuple[int, int]],
) -> List[float]:
    """Convert grading-result COCO xywh pixels into audit canvas xyxy coords."""
    x, y, w, h = [float(value) for value in bbox]
    if image_dimensions:
        image_width, image_height = image_dimensions
        xyxy = [
            (x / image_width) * VIRTUAL_CANVAS_SIZE,
            (y / image_height) * VIRTUAL_CANVAS_SIZE,
            ((x + w) / image_width) * VIRTUAL_CANVAS_SIZE,
            ((y + h) / image_height) * VIRTUAL_CANVAS_SIZE,
        ]
    else:
        xyxy = [x, y, x + w, y + h]
    return list(sanitize_virtual_bbox(xyxy, size=VIRTUAL_CANVAS_SIZE))


def _source_from_defect(defect: DefectEvidence) -> str:
    if defect.detection_source:
        return defect.detection_source
    for source in [*defect.proposal_sources, *defect.consensus_sources]:
        if source:
            return source
    return "detector"


def _dino_from_defect(defect: DefectEvidence) -> Optional[Dict[str, object]]:
    has_dino_signal = any(
        value is not None
        for value in (
            defect.dino_anomaly_rank,
            defect.dino_anomaly_score,
            defect.dino_anomaly_percentile,
        )
    )
    if not has_dino_signal:
        return None

    payload: Dict[str, object] = {}
    if defect.dino_anomaly_rank is not None:
        payload["rank"] = defect.dino_anomaly_rank
    if defect.dino_anomaly_score is not None:
        payload["score"] = defect.dino_anomaly_score
    if defect.dino_anomaly_percentile is not None:
        payload["percentile"] = defect.dino_anomaly_percentile
    if defect.dino_component_pad is not None:
        payload["componentPad"] = defect.dino_component_pad
    if defect.dino_model_id:
        payload["model"] = defect.dino_model_id
    if defect.dino_proposal_mode:
        payload["proposalMode"] = defect.dino_proposal_mode
    if defect.dino_tile_count is not None:
        payload["tileCount"] = defect.dino_tile_count
    if defect.dino_tile_indices is not None:
        payload["tileIndices"] = defect.dino_tile_indices
    return payload


def _clean_reference_from_defect(defect: DefectEvidence) -> Optional[Dict[str, object]]:
    signal = defect.clean_reference_vlm
    if signal is None:
        return None
    payload = signal.model_dump(mode="json", exclude_none=True)
    return payload or None


def _vlm_evidence_from_defect(defect: DefectEvidence) -> Dict[str, object]:
    payload: Dict[str, object] = {
        "confidence_adjustment": defect.vlm_confidence_adjustment,
        "adjusted_confidence": defect.vlm_adjusted_confidence,
        "corrected_from": defect.vlm_corrected_from,
        "corrected_class": defect.vlm_corrected_class,
        "class_correction_reason": defect.vlm_class_correction_reason,
        "alternative_classification": defect.vlm_alternative_classification,
    }
    payload = {key: value for key, value in payload.items() if value is not None}
    if defect.vlm_judge_attempted:
        payload["judge_attempted"] = True
    if defect.vlm_verdict:
        payload["verdict"] = defect.vlm_verdict
    if defect.vlm_visual_evidence:
        payload["visual_evidence"] = defect.vlm_visual_evidence
    if defect.vlm_review_reasons:
        payload["review_reasons"] = list(defect.vlm_review_reasons)
    for field_name in (
        "vlm_box_fit",
        "vlm_box_edit_hint",
        "vlm_box_edit_recommended",
        "vlm_box_edit_reason",
        "vlm_corrected_bbox_xywh",
        "vlm_original_bbox",
        "vlm_corrected_bbox",
        "vlm_bbox_edit_applied",
        "vlm_bbox_edit_source",
        "vlm_bbox_edit_verified",
        "vlm_bbox_edit_verification_required",
        "vlm_bbox_edit_iou",
        "vlm_bbox_edit_area_ratio",
        "vlm_bbox_edit_center_shift_px",
        "vlm_bbox_edit_ignored_reason",
        "vlm_bbox_edit_verification_reason",
    ):
        value = getattr(defect, field_name)
        if value not in (None, False, [], ""):
            payload[field_name.removeprefix("vlm_")] = value
    return payload


def _evidence_from_defect(
    defect: DefectEvidence,
    *,
    source_models: Optional[AuditSourceModels] = None,
    view_metadata: Optional[Dict[str, object]] = None,
    import_run_id: Optional[str] = None,
    review_reasons: Optional[List[str]] = None,
    live_preaccept: Optional[LivePreacceptEvaluation] = None,
) -> Dict[str, object]:
    """Persist calibration-relevant provenance inside the proposal JSON payload."""
    dino = _dino_from_defect(defect)
    clean_reference = _clean_reference_from_defect(defect)
    vlm = _vlm_evidence_from_defect(defect)
    payload: Dict[str, object] = {
        "source": _source_from_defect(defect),
        "detector_confidence": defect.detector_confidence,
        "pre_fusion_confidence": defect.pre_fusion_confidence,
        "post_fusion_confidence": defect.post_fusion_confidence,
        "final_confidence": defect.confidence,
        "consensus_group_id": defect.consensus_group_id,
        "consensus_sources": list(defect.consensus_sources),
        "consensus_count": defect.consensus_count,
        "proposal_sources": list(defect.proposal_sources),
        "proposal_source_count": (
            defect.proposal_source_count
            if defect.proposal_source_count
            else len(defect.proposal_sources or [])
        ),
        "fused_group_size": defect.fused_group_size,
        "grade_eligible": defect.grade_eligible,
        "needs_human_review": defect.needs_human_review,
        "audit_auto_accept": defect.audit_auto_accept,
        "auto_accept_policy_version": defect.auto_accept_policy_version,
        "auto_accept_reason": defect.auto_accept_reason,
        "auto_accept_min_confidence": defect.auto_accept_min_confidence,
        "auto_accept_accept_rate": defect.auto_accept_accept_rate,
        "auto_accept_labeled_samples": defect.auto_accept_labeled_samples,
        "auto_accept_training_export_eligible": (
            defect.auto_accept_training_export_eligible
        ),
        "auto_accept_training_min_confidence": (
            defect.auto_accept_training_min_confidence
        ),
        "auto_accept_severity_gate_passed": (
            defect.auto_accept_severity_gate_passed
        ),
        "severity_required": severity_required_for_audit_family(defect.defect_type),
        "qa_sample": bool(
            defect.audit_auto_accept
            and _is_deterministic_qa_sample(defect.id)
        ),
    }
    if defect.grade_eligible is True and live_preaccept is not None:
        payload.update({
            "live_preaccept": live_preaccept.pre_accept,
            "pre_accept_policy_version": live_preaccept.policy_version,
            "pre_accept_reason": live_preaccept.reason,
        })
    human_review_reasons = list(dict.fromkeys([
        *defect.human_review_reason_codes,
        *(review_reasons or []),
    ]))
    if human_review_reasons:
        payload["human_review_reason_codes"] = human_review_reasons
    if import_run_id:
        payload["audit_import_run_id"] = import_run_id
    if source_models is not None and source_models.detector_resolution_mode:
        payload["resolution_mode"] = source_models.detector_resolution_mode
    if view_metadata:
        for source_key, target_key in (
            ("resolution_mode", "view_resolution_mode"),
            ("native_image_width", "detector_native_width"),
            ("native_image_height", "detector_native_height"),
            ("working_image_width", "detector_working_width"),
            ("working_image_height", "detector_working_height"),
            ("used_native_image", "detector_used_native_image"),
        ):
            if view_metadata.get(source_key) is not None:
                payload[target_key] = view_metadata[source_key]
    if dino is not None:
        payload["dino"] = dino
    if clean_reference is not None:
        payload["clean_reference"] = clean_reference
    if vlm:
        payload["vlm"] = vlm
    return payload


def _source_models_from_result(result: PremiumGradeResult) -> AuditSourceModels:
    versions = result.model_versions or {}
    return AuditSourceModels(
        detector=versions.get("detector") or versions.get("yolo_sha256") or "detector",
        dino=(
            versions.get("dino_reference_model")
            or versions.get("dino_model")
            or "none"
        ),
        vlm=versions.get("vlm_judge_model") or versions.get("vlm_model") or "unknown_vlm",
        policy_version=result.policy_version or result.model_version,
        pipeline=versions.get("pipeline") or "grading_pipeline",
        pipeline_action=result.pipeline_action or versions.get("pipeline_action"),
        detector_resolution_mode=versions.get("detector_resolution_mode")
        or _detector_resolution_mode_from_result(result),
        audit_import_run_id=versions.get("audit_import_run_id")
        or _import_run_id_from_result(result),
    )


def _has_vlm_notes(defect: DefectEvidence) -> bool:
    clean_reason = defect.clean_reference_vlm.reason if defect.clean_reference_vlm else None
    return any(
        (
            defect.vlm_description,
            defect.gemma_description,
            defect.vlm_visual_evidence,
            defect.vlm_review_reasons,
            defect.vlm_verdict,
            defect.vlm_box_fit,
            defect.vlm_box_edit_reason,
            clean_reason,
        )
    ) or defect.vlm_judge_attempted


def _vlm_notes(defect: DefectEvidence) -> str:
    box_parts = [
        f"fit={defect.vlm_box_fit}" if defect.vlm_box_fit else None,
        defect.vlm_box_edit_reason,
    ]
    box_note = "; ".join(part for part in box_parts if part)
    parts = [
        defect.vlm_description,
        f"VLM verdict: {defect.vlm_verdict}" if defect.vlm_verdict else None,
        f"VLM evidence: {defect.vlm_visual_evidence}"
        if defect.vlm_visual_evidence and defect.vlm_visual_evidence != defect.vlm_description
        else None,
        f"VLM box: {box_note}" if box_note else None,
        defect.gemma_description,
        defect.clean_reference_vlm.reason if defect.clean_reference_vlm else None,
        f"Consensus: {', '.join(defect.consensus_sources)}"
        if defect.consensus_sources
        else None,
    ]
    note = "\n".join(part for part in parts if part)
    if note:
        return note
    if defect.vlm_judge_attempted:
        return "VLM judge attempted; no narrative note returned."
    return "Imported from grading pipeline."


def _pressability(defect: DefectEvidence) -> str:
    if defect.color_break:
        return "none"
    if defect.defect_type in {"crease_bend", "spine_stress", "surface_wear"}:
        return "low"
    return "unknown"


def _page_color(page_quality: Optional[str]) -> PageColor:
    if not page_quality:
        return PageColor.UNKNOWN
    normalized = page_quality.strip().lower()
    normalized = normalized.replace("–", "-").replace("—", "-")
    normalized = normalized.replace("pages", "").replace("page", "")
    normalized = normalized.replace("/", "_to_").replace("-", "_").replace(" ", "_")
    while "__" in normalized:
        normalized = normalized.replace("__", "_")
    normalized = normalized.strip("_")
    aliases = {
        "w": PageColor.WHITE,
        "off_white_to_white": PageColor.OFF_WHITE_TO_WHITE,
        "ow_to_w": PageColor.OFF_WHITE_TO_WHITE,
        "off_white": PageColor.OFF_WHITE,
        "ow": PageColor.OFF_WHITE,
        "cream_to_off_white": PageColor.CREAM_TO_OFF_WHITE,
        "cr_to_ow": PageColor.CREAM_TO_OFF_WHITE,
        "off_white_to_cream": PageColor.CREAM_TO_OFF_WHITE,
        "cream": PageColor.CREAM,
        "white": PageColor.WHITE,
        "light_tan_to_off_white": PageColor.LIGHT_TAN_TO_OFF_WHITE,
        "light_tan": PageColor.LIGHT_TAN,
        "tan": PageColor.TAN,
        "brown": PageColor.BROWN,
        "slightly_brittle": PageColor.SLIGHTLY_BRITTLE,
        "brittle": PageColor.BRITTLE,
    }
    return aliases.get(normalized, PageColor.UNKNOWN)


def _audit_view(slot: ViewSlot) -> AuditView:
    return AuditView(slot.value)


def _view_slot(view: AuditView) -> ViewSlot:
    return ViewSlot(view.value)
