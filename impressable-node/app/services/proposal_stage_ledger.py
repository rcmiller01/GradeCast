"""Opt-in, image-safe proposal-to-audit diagnostic ledger.

The production harness emits no diagnostic artifact unless an operator supplies
an output path.  Rows intentionally contain hashes and geometric metadata, but
never image bytes, filesystem locations, prompts, model responses, or secrets.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import time
from contextvars import ContextVar, Token
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from PIL import Image


SCHEMA_VERSION = "proposal_stage_ledger.v2"
PROPOSAL_STAGE_LEDGER_ENV = "PREMIUM_PROPOSAL_STAGE_LEDGER_JSONL"
CANDIDATE_PROGRESS_ENV = "PREMIUM_CANDIDATE_PROGRESS_JSONL"

logger = logging.getLogger(__name__)


class StageLedgerWriteError(RuntimeError):
    """Raised when an explicitly requested diagnostic receipt cannot be written.

    The legacy environment-selected ledger remains observational: a failure to
    append it must not alter a grade result.  An explicitly supplied sink is
    used by bounded evaluation runs, where silently losing a receipt would
    make the comparison unsound instead.
    """


@dataclass(frozen=True)
class ExplicitStageLedgerBinding:
    """Task-local strict sink for a bounded paired evaluation arm."""

    run_id: str
    arm_id: str
    path: Path


_EXPLICIT_STAGE_LEDGER_CONTEXT: ContextVar[ExplicitStageLedgerBinding | None] = ContextVar(
    "explicit_stage_ledger_binding",
    default=None,
)


def bind_explicit_stage_ledger(
    *, run_id: str, arm_id: str, path: Path
) -> Token[ExplicitStageLedgerBinding | None]:
    """Bind an arm receipt for nested harness/lane append calls."""

    return _EXPLICIT_STAGE_LEDGER_CONTEXT.set(
        ExplicitStageLedgerBinding(run_id=run_id, arm_id=arm_id, path=path)
    )


def reset_explicit_stage_ledger(
    token: Token[ExplicitStageLedgerBinding | None],
) -> None:
    _EXPLICIT_STAGE_LEDGER_CONTEXT.reset(token)

_LOSS_STAGE_ORDER = (
    ("threshold", "proposal_threshold"),
    ("sanity", "footprint_sanity"),
    ("cover_footprint", "cover_footprint"),
    ("detector_cap", "detector_cap"),
    ("candidate_selection", "candidate_selection"),
    ("judge", "vlm_judge"),
    ("grade_materialization", "grade_materialization"),
    ("audit_import", "audit_import"),
)


def diagnostics_enabled(path: Path | None = None) -> bool:
    """Return whether an explicit diagnostic output destination was requested."""

    return (
        path is not None
        or _EXPLICIT_STAGE_LEDGER_CONTEXT.get() is not None
        or configured_ledger_path() is not None
    )


def configured_ledger_path() -> Path | None:
    explicit = os.getenv(PROPOSAL_STAGE_LEDGER_ENV, "").strip()
    if explicit:
        return Path(explicit).expanduser()
    progress = os.getenv(CANDIDATE_PROGRESS_ENV, "").strip()
    if progress:
        return Path(progress).expanduser().parent / "proposal_stages.jsonl"
    return None


def image_pixel_sha256(image: Image.Image) -> str:
    digest = hashlib.sha256()
    digest.update(str(image.mode).encode("ascii"))
    digest.update(b"\0")
    digest.update(f"{image.width}x{image.height}".encode("ascii"))
    digest.update(b"\0")
    digest.update(image.tobytes())
    return digest.hexdigest()


def diagnostic_image_key(*, image_sha256: str, view: str) -> str:
    """Create a stable opaque image/view key without exporting a path or title."""

    payload = f"{image_sha256}:{view}".encode("utf-8")
    return f"img_{hashlib.sha256(payload).hexdigest()[:20]}"


def stable_candidate_id(
    detection: Mapping[str, Any],
    *,
    image_key: str,
) -> str:
    """Return a replay-stable candidate key independent of detector UUIDs."""

    explicit = str(detection.get("diagnostic_candidate_id") or "").strip()
    if explicit:
        return explicit
    payload = {
        "image_key": image_key,
        "source": str(detection.get("source") or ""),
        "model_id": str(detection.get("model_id") or ""),
        "class_name": str(detection.get("class_name") or ""),
        "bbox": _safe_bbox(detection.get("bbox")),
        "bbox_format": str(detection.get("bbox_format") or "xywh"),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"cand_{hashlib.sha256(encoded).hexdigest()[:20]}"


def stable_provenance_id(
    detection: Mapping[str, Any],
    *,
    image_key: str,
) -> str:
    """Return a stable source-proposal key for comparing identical-image runs."""

    payload = {
        "candidate_id": stable_candidate_id(detection, image_key=image_key),
        "proposal_sources": sorted(
            str(value) for value in (detection.get("proposal_sources") or [])
        ),
        # Raw detector IDs are UUIDs, so they cannot participate in a
        # same-image replay key. Source/class lineage is stable enough to
        # describe a fused provenance without exporting those transient IDs.
        "fused_member_sources": sorted(
            str(value) for value in (detection.get("fused_member_sources") or [])
        ),
        "fused_member_classes": sorted(
            str(value) for value in (detection.get("fused_member_classes") or [])
        ),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"prov_{hashlib.sha256(encoded).hexdigest()[:20]}"


def annotate_diagnostic_candidates(
    detections: Iterable[dict[str, Any]],
    *,
    image: Image.Image,
    view: str,
) -> tuple[str, str]:
    """Attach opaque replay identifiers only while a ledger output is enabled."""

    image_sha = image_pixel_sha256(image)
    image_key = diagnostic_image_key(image_sha256=image_sha, view=view)
    for detection in detections:
        detection["diagnostic_image_key"] = image_key
        detection["diagnostic_candidate_id"] = stable_candidate_id(
            detection,
            image_key=image_key,
        )
        detection["diagnostic_provenance_id"] = stable_provenance_id(
            detection,
            image_key=image_key,
        )
    return image_sha, image_key


def _safe_bbox(value: Any) -> list[float]:
    try:
        return [round(float(item), 3) for item in list(value or [])[:4]]
    except (TypeError, ValueError):
        return []


def _ids(rows: Iterable[Mapping[str, Any]]) -> set[str]:
    return {
        str(row.get("detection_id") or "")
        for row in rows
        if str(row.get("detection_id") or "")
    }


def _fusion_map(rows: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for row in rows:
        candidate_id = str(row.get("detection_id") or "")
        members = row.get("fused_member_detection_ids") or [candidate_id]
        for member_id in members:
            member_key = str(member_id or "")
            if member_key:
                mapping[member_key] = candidate_id
    return mapping


def _proposal_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        # Detector IDs are usually per-inference UUIDs. Keep the opaque
        # diagnostic IDs for joins across same-image replays instead.
        "detection_id": str(row.get("detection_id") or ""),
        "candidate_id": str(row.get("diagnostic_candidate_id") or ""),
        "provenance_id": str(row.get("diagnostic_provenance_id") or ""),
        "class_name": str(row.get("class_name") or ""),
        "bbox": _safe_bbox(row.get("bbox")),
        "confidence": _safe_float(row.get("confidence")),
        "source": str(row.get("source") or ""),
        "model_id": str(row.get("model_id") or ""),
        "proposal_confidence_threshold": row.get("proposal_confidence_threshold"),
        "proposal_sources": [str(value) for value in (row.get("proposal_sources") or [])],
        "proposal_source_count": int(row.get("proposal_source_count") or 0),
        "fused_group_size": int(row.get("fused_group_size") or 1),
        "fused_member_detection_ids": [
            str(value) for value in (row.get("fused_member_detection_ids") or [])
        ],
        "consensus_group_id": str(row.get("consensus_group_id") or ""),
    }


def _safe_float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _normalized_bbox(value: Any, *, width: int, height: int) -> list[float]:
    bbox = _safe_bbox(value)
    if len(bbox) != 4 or width <= 0 or height <= 0:
        return []
    return [
        round(bbox[0] / width, 8),
        round(bbox[1] / height, 8),
        round(bbox[2] / width, 8),
        round(bbox[3] / height, 8),
    ]


def build_detector_input_rows(
    *,
    view: str,
    image: Image.Image,
    detector_source_sha256: str,
    resolution: Mapping[str, Any],
    arm: str = "production",
    run_id: str = "",
) -> list[dict[str, Any]]:
    """Record the exact detector derivative and adaptive-scale decision.

    The source digest identifies the retained native input without exposing a
    path.  The detector pixel digest intentionally differs across resolution
    arms; a paired validator joins on source digest plus view and rejects any
    arm whose target, pixel cap, or realized scale violates its contract.
    """

    normalized_source_sha256 = str(detector_source_sha256 or "").lower()
    if len(normalized_source_sha256) != 64 or any(
        char not in "0123456789abcdef" for char in normalized_source_sha256
    ):
        raise ValueError("detector input receipt requires a source SHA-256")
    source_width = int(resolution.get("detector_source_width") or 0)
    source_height = int(resolution.get("detector_source_height") or 0)
    detector_width = int(resolution.get("detector_width") or image.width)
    detector_height = int(resolution.get("detector_height") or image.height)
    target_long_side = int(resolution.get("detector_target_long_side") or 0)
    max_pixels = int(resolution.get("detector_max_pixels") or 0)
    detector_scale = _safe_float(resolution.get("detector_scale"))
    if min(
        source_width,
        source_height,
        detector_width,
        detector_height,
        target_long_side,
        max_pixels,
    ) <= 0 or not math.isfinite(detector_scale) or detector_scale <= 0.0:
        raise ValueError("detector input receipt requires complete positive resolution metadata")
    if (detector_width, detector_height) != image.size:
        raise ValueError("detector input receipt dimensions do not match decoded detector pixels")
    detector_pixel_sha = image_pixel_sha256(image)
    return [
        {
            "schema_version": SCHEMA_VERSION,
            "event": "detector_input_resolution",
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "image_pixel_sha256": detector_pixel_sha,
            "image_key": diagnostic_image_key(
                image_sha256=detector_pixel_sha,
                view=view,
            ),
            "detector_source_sha256": normalized_source_sha256,
            "arm": str(arm or "production"),
            **_paired_run_fields(run_id),
            "view": view,
            "detector_source_width": source_width,
            "detector_source_height": source_height,
            "detector_width": detector_width,
            "detector_height": detector_height,
            "detector_scale": detector_scale,
            "detector_resolution_mode": str(resolution.get("resolution_mode") or ""),
            "detector_target_long_side": target_long_side,
            "detector_max_pixels": max_pixels,
            "estimated_sahi_slices": int(resolution.get("estimated_sahi_slices") or 0),
        }
    ]


def build_rfdetr_raw_predict_rows(
    *,
    view: str,
    image: Image.Image,
    predictions: Sequence[Mapping[str, Any]],
    model_id: str,
    class_name: str,
    predict_threshold: float,
    production_confidence_floor: float,
    arm: str = "production",
    run_id: str = "",
) -> list[dict[str, Any]]:
    """Serialize RF-DETR ``predict`` output before the production floor.

    Rows are emitted before Harness thresholding or fusion.  Bounding boxes are
    retained both in detector pixels and normalized detector coordinates so a
    resolution replay can spatially match the same model/family without
    confusing a confidence-floor transition with a detector miss.
    """

    predict_threshold = float(predict_threshold)
    production_confidence_floor = float(production_confidence_floor)
    if (
        not math.isfinite(predict_threshold)
        or not math.isfinite(production_confidence_floor)
        or predict_threshold < 0.0
        or production_confidence_floor < 0.0
    ):
        raise ValueError("RF-DETR raw predict thresholds must be finite and non-negative")
    image_sha = image_pixel_sha256(image)
    image_key = diagnostic_image_key(image_sha256=image_sha, view=view)
    rows: list[dict[str, Any]] = []
    kept_count = 0
    confidences: list[float] = []
    for index, prediction in enumerate(predictions):
        payload = _proposal_payload(prediction)
        confidence = _safe_float(prediction.get("confidence"))
        confidences.append(confidence)
        if confidence >= production_confidence_floor:
            kept_count += 1
            floor_disposition = "kept"
        else:
            floor_disposition = "rejected"
        payload["candidate_id"] = stable_candidate_id(
            prediction,
            image_key=image_key,
        )
        payload["provenance_id"] = stable_provenance_id(
            prediction,
            image_key=image_key,
        )
        rows.append(
            {
                "schema_version": SCHEMA_VERSION,
                "event": "rfdetr_raw_predict_output",
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "image_pixel_sha256": image_sha,
                "image_key": image_key,
                "arm": str(arm or "production"),
                **_paired_run_fields(run_id),
                "view": view,
                "raw_predict_index": index,
                **payload,
                "model_id": str(model_id),
                "class_name": str(class_name),
                "bbox_normalized": _normalized_bbox(
                    prediction.get("bbox"),
                    width=image.width,
                    height=image.height,
                ),
                "predict_threshold": predict_threshold,
                "production_confidence_floor": production_confidence_floor,
                "production_floor_disposition": floor_disposition,
            }
        )
    rows.append(
        {
            "schema_version": SCHEMA_VERSION,
            "event": "rfdetr_raw_predict_summary",
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "image_pixel_sha256": image_sha,
            "image_key": image_key,
            "arm": str(arm or "production"),
            **_paired_run_fields(run_id),
            "view": view,
            "model_id": str(model_id),
            "class_name": str(class_name),
            "predict_threshold": predict_threshold,
            "production_confidence_floor": production_confidence_floor,
            "counts": {
                "raw_predict": len(predictions),
                "at_or_above_production_floor": kept_count,
                "below_production_floor": len(predictions) - kept_count,
            },
            "confidence": {
                "minimum": min(confidences) if confidences else None,
                "maximum": max(confidences) if confidences else None,
                "mean": (
                    sum(confidences) / len(confidences)
                    if confidences
                    else None
                ),
            },
        }
    )
    return rows


def _paired_run_fields(run_id: str) -> dict[str, str]:
    """Add an evaluation correlation key only for explicitly scoped runs."""

    return {"paired_run_id": run_id} if run_id else {}


def build_stage_ledger_rows(
    *,
    view: str,
    image: Image.Image,
    image_id: str = "",
    image_path: str = "",
    arm: str = "production",
    run_id: str = "",
    raw: Sequence[Mapping[str, Any]],
    thresholded: Sequence[Mapping[str, Any]],
    sanity_kept: Sequence[Mapping[str, Any]],
    fused_once: Sequence[Mapping[str, Any]],
    geometry_snapped: Sequence[Mapping[str, Any]],
    fused_final: Sequence[Mapping[str, Any]],
    cover_footprint_kept: Sequence[Mapping[str, Any]] | None = None,
    detector_cap_kept: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    threshold_ids = _ids(thresholded)
    sanity_ids = _ids(sanity_kept)
    first_fusion = _fusion_map(fused_once)
    final_fusion_by_intermediate = _fusion_map(fused_final)
    fused_once_by_id = {str(row.get("detection_id") or ""): row for row in fused_once}
    geometry_by_id = {str(row.get("detection_id") or ""): row for row in geometry_snapped}
    final_by_id = {str(row.get("detection_id") or ""): row for row in fused_final}
    image_sha = image_pixel_sha256(image)
    image_key = diagnostic_image_key(image_sha256=image_sha, view=view)
    footprint_rows = fused_final if cover_footprint_kept is None else cover_footprint_kept
    detector_cap_rows = footprint_rows if detector_cap_kept is None else detector_cap_kept
    footprint_ids = _ids(footprint_rows)
    detector_cap_ids = _ids(detector_cap_rows)
    rows: list[dict[str, Any]] = []
    for raw_row in raw:
        detection_id = str(raw_row.get("detection_id") or "")
        first_candidate_id = first_fusion.get(detection_id, "")
        final_candidate_id = final_fusion_by_intermediate.get(first_candidate_id, "")
        if not final_candidate_id and first_candidate_id in final_by_id:
            # A no-op second fusion retains the intermediate candidate ID, while
            # its lineage may still name the original raw members.
            final_candidate_id = first_candidate_id
        geometry_row = geometry_by_id.get(first_candidate_id)
        final_row = final_by_id.get(final_candidate_id)
        raw_payload = _proposal_payload(raw_row)
        if not raw_payload["candidate_id"]:
            raw_payload["candidate_id"] = stable_candidate_id(
                raw_row,
                image_key=image_key,
            )
        if not raw_payload["provenance_id"]:
            raw_payload["provenance_id"] = stable_provenance_id(
                raw_row,
                image_key=image_key,
            )
        final_payload = _proposal_payload(final_row) if final_row else None
        if final_row and final_payload is not None:
            final_payload["candidate_id"] = stable_candidate_id(
                final_row,
                image_key=image_key,
            )
            final_payload["provenance_id"] = stable_provenance_id(
                final_row,
                image_key=image_key,
            )
        rows.append(
            {
                "schema_version": SCHEMA_VERSION,
                "event": "raw_proposal_lineage",
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "image_pixel_sha256": image_sha,
                "image_key": image_key,
                # Retain the legacy argument for callers but deliberately do
                # not serialize it: it can be a title, path, or user ID.
                "arm": str(arm or "production"),
                **_paired_run_fields(run_id),
                "view": view,
                **raw_payload,
                "stage_dispositions": {
                    "raw": "proposed",
                    "threshold": "kept" if detection_id in threshold_ids else "rejected",
                    "sanity": (
                        "kept"
                        if detection_id in sanity_ids
                        else ("rejected" if detection_id in threshold_ids else "not_reached")
                    ),
                    "fusion": (
                        "kept_or_fused" if first_candidate_id else "not_reached"
                    ),
                    "geometry": (
                        "snapped"
                        if geometry_row and geometry_row.get("geometry_snap_applied")
                        else ("kept" if geometry_row else "not_reached")
                    ),
                    "final_fusion": "kept_or_fused" if final_candidate_id else "not_reached",
                    "cover_footprint": (
                        "kept"
                        if final_candidate_id in footprint_ids
                        else (
                            "rejected"
                            if final_candidate_id
                            else "not_reached"
                        )
                    ),
                    "detector_cap": (
                        "kept"
                        if final_candidate_id in detector_cap_ids
                        else (
                            "excluded"
                            if final_candidate_id in footprint_ids
                            else "not_reached"
                        )
                    ),
                    "family_cluster": "pending",
                    "heuristic": "pending",
                    "learned_rule": "pending",
                    "judge": "pending",
                    "final_report": "pending",
                },
                "first_fusion_candidate_id": first_candidate_id,
                "final_fusion_candidate_id": final_candidate_id,
                "first_fusion_candidate_key": (
                    stable_candidate_id(
                        fused_once_by_id[first_candidate_id],
                        image_key=image_key,
                    )
                    if first_candidate_id in fused_once_by_id
                    else ""
                ),
                "final_fusion_candidate_key": (
                    stable_candidate_id(final_row, image_key=image_key)
                    if final_row
                    else ""
                ),
                "final_candidate": final_payload,
            }
        )
    rows.append(
        {
            "schema_version": SCHEMA_VERSION,
            "event": "proposal_stage_summary",
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "image_pixel_sha256": image_sha,
            "image_key": image_key,
            "arm": str(arm or "production"),
            **_paired_run_fields(run_id),
            "view": view,
            "counts": {
                "raw": len(raw),
                "thresholded": len(thresholded),
                "sanity_kept": len(sanity_kept),
                "fused_once": len(fused_once),
                "geometry_snapped": len(geometry_snapped),
                "fused_final": len(fused_final),
                "cover_footprint_kept": len(footprint_rows),
                "detector_cap_kept": len(detector_cap_rows),
            },
        }
    )
    return rows


def append_stage_ledger(
    rows: Sequence[Mapping[str, Any]],
    *,
    path: Path | None = None,
    require_success: bool = False,
) -> Path | None:
    """Append redacted rows to an optional sink.

    ``require_success`` is reserved for an evaluation coordinator that has
    already allocated an exclusive receipt path.  It is intentionally opt-in
    so the pre-existing environment-variable diagnostic path keeps its
    non-interfering production behavior.
    """

    binding = _EXPLICIT_STAGE_LEDGER_CONTEXT.get()
    path = path or (binding.path if binding is not None else None) or configured_ledger_path()
    require_success = require_success or binding is not None
    if path is None or not rows:
        return path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            for row in rows:
                serialized = dict(row)
                if binding is not None:
                    serialized["paired_run_id"] = binding.run_id
                    serialized["arm"] = binding.arm_id
                handle.write(json.dumps(serialized, sort_keys=True, separators=(",", ":")))
                handle.write("\n")
    except OSError as exc:
        if require_success:
            raise StageLedgerWriteError(
                f"Unable to append required diagnostic proposal ledger: {path}"
            ) from exc
        # An optional diagnostic sink must never alter a grade result.
        logger.warning("Unable to append diagnostic proposal ledger", exc_info=True)
        return None
    return path


def _image_key_for_candidate(row: Mapping[str, Any], *, image_id: str, view: str) -> str:
    explicit = str(row.get("diagnostic_image_key") or "").strip()
    if explicit:
        return explicit
    # This fallback supports direct FamilyLaneRuntime callers. It remains
    # opaque and does not serialize the supplied image identifier.
    digest = hashlib.sha256(f"{image_id}:{view}".encode("utf-8")).hexdigest()
    return f"img_{digest[:20]}"


def build_candidate_disposition_rows(
    *,
    image_id: str,
    view: str,
    detections: Sequence[Mapping[str, Any]],
    accepted: Sequence[Mapping[str, Any]],
    review: Sequence[Mapping[str, Any]],
    arm: str = "",
    run_id: str = "",
) -> list[dict[str, Any]]:
    """Create joinable post-lane events without mutating raw proposal rows."""

    terminal_by_id: dict[str, Mapping[str, Any]] = {}
    for row in [*review, *accepted]:
        detection_id = str(row.get("detection_id") or "")
        if detection_id:
            terminal_by_id[detection_id] = row
    accepted_ids = _ids(accepted)
    review_ids = _ids(review)
    run_arm = (
        str(arm or "").strip()
        or os.getenv("PREMIUM_RUN_ARM", "").strip()
        or os.getenv("PREMIUM_EXPERIMENT_ARM", "").strip()
        or "production"
    )
    rows: list[dict[str, Any]] = []
    for detection in detections:
        detection_id = str(detection.get("detection_id") or "")
        terminal = terminal_by_id.get(detection_id, detection)
        image_key = _image_key_for_candidate(terminal, image_id=image_id, view=view)
        verdict = str(
            terminal.get("vlm_verdict")
            or terminal.get("vlm_judge_verdict")
            or ""
        ).strip()
        if terminal.get("family_packet_final_report_merged"):
            final_disposition = "consolidated_member"
        elif detection_id in accepted_ids:
            final_disposition = "grade_eligible"
        elif detection_id in review_ids:
            final_disposition = "review"
        else:
            final_disposition = "not_reported"
        if terminal.get("vlm_judge_skipped_by_call_cap"):
            judge_disposition = "skipped_emergency_guard"
        elif terminal.get("vlm_prejudge_filtered") and not verdict:
            judge_disposition = "prejudge_filtered"
        elif verdict:
            judge_disposition = verdict
        elif terminal.get("vlm_required_missing"):
            judge_disposition = "required_missing"
        else:
            judge_disposition = "not_attempted"
        learned_action = str(
            terminal.get("learned_pruning_applied_action")
            or terminal.get("learned_pruning_observed_action")
            or ""
        )
        rows.append(
            {
                "schema_version": SCHEMA_VERSION,
                "event": "candidate_disposition",
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "image_key": image_key,
                "view": str(view or ""),
                "arm": run_arm,
                **_paired_run_fields(run_id),
                "detection_id": detection_id,
                "candidate_id": stable_candidate_id(terminal, image_key=image_key),
                "provenance_id": stable_provenance_id(terminal, image_key=image_key),
                "class_name": str(terminal.get("class_name") or ""),
                "source": str(terminal.get("source") or ""),
                "confidence": _safe_float(terminal.get("confidence")),
                "bbox": _safe_bbox(terminal.get("bbox")),
                "stage_dispositions": {
                    "family_cluster": (
                        "excluded"
                        if terminal.get("family_packet_excluded")
                        else (
                            "packet_member"
                            if terminal.get("family_packet_id")
                            else "singleton"
                        )
                    ),
                    "heuristic": (
                        str(terminal.get("pre_vlm_heuristic_active_rule") or "")
                        or (
                            "observed:"
                            + ",".join(
                                str(value)
                                for value in (
                                    terminal.get("pre_vlm_heuristic_rule_ids") or []
                                )
                            )
                            if terminal.get("pre_vlm_heuristic_rule_ids")
                            else "passed"
                        )
                    ),
                    "learned_rule": learned_action or "passed",
                    "judge": judge_disposition,
                    "final_report": final_disposition,
                },
                "same_family_cluster_id": str(
                    terminal.get("same_family_cluster_id") or ""
                ),
                "cross_family_region_id": str(
                    terminal.get("cross_family_region_id") or ""
                ),
                "family_packet_id": str(terminal.get("family_packet_id") or ""),
                "family_packet_relationship": str(
                    terminal.get("family_packet_relationship") or ""
                ),
                "family_packet_canonical_candidate_id": str(
                    terminal.get("family_packet_canonical_candidate_id") or ""
                ),
                "family_packet_continuous_group_id": str(
                    terminal.get("family_packet_continuous_group_id") or ""
                ),
                "family_packet_consolidation_eligible": bool(
                    terminal.get("family_packet_consolidation_eligible")
                ),
                "family_packet_grouping_rule": str(
                    terminal.get("family_packet_grouping_rule") or ""
                ),
                "family_packet_routing_only": bool(
                    terminal.get("family_packet_routing_only")
                ),
                "pre_vlm_heuristic_rule_ids": [
                    str(value)
                    for value in (terminal.get("pre_vlm_heuristic_rule_ids") or [])
                ],
                "pre_vlm_heuristic_active_rule": str(
                    terminal.get("pre_vlm_heuristic_active_rule") or ""
                ),
                "final_continuous_defect_id": str(
                    terminal.get("final_continuous_defect_id") or detection_id
                ),
                "gt_match": "pending_offline_join",
                "cross_family_overlap": "pending_offline_join",
                "isolated_false_positive": "pending_offline_join",
                "consolidation_rule": str(
                    terminal.get("duplicate_route_reason")
                    or terminal.get("learned_pruning_rule")
                    or ""
                ),
            }
        )
    return rows


def build_candidate_selection_rows(
    *,
    image_id: str,
    view: str,
    review_pool: Sequence[Mapping[str, Any]],
    selected: Sequence[Mapping[str, Any]],
    arm: str = "",
    run_id: str = "",
) -> list[dict[str, Any]]:
    """Record review threshold/cap routing after the VLM lane.

    The function is observational: selection itself remains in
    ``HarnessPipelineService._select_review_candidates``.
    """

    selected_ids = _ids(selected)
    run_arm = str(arm or "").strip() or os.getenv("PREMIUM_RUN_ARM", "").strip() or "production"
    rows: list[dict[str, Any]] = []
    for candidate in review_pool:
        detection_id = str(candidate.get("detection_id") or "")
        image_key = _image_key_for_candidate(candidate, image_id=image_id, view=view)
        if detection_id in selected_ids:
            disposition = "selected"
            reason = "selected_for_materialization"
        elif candidate.get("review_confidence_threshold") is None and not candidate.get(
            "review_confidence_threshold_bypassed"
        ):
            disposition = "excluded"
            reason = "review_confidence_threshold"
        else:
            disposition = "excluded"
            reason = "review_candidate_cap"
        rows.append(
            {
                "schema_version": SCHEMA_VERSION,
                "event": "candidate_selection",
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "image_key": image_key,
                "view": view,
                "arm": run_arm,
                **_paired_run_fields(run_id),
                "candidate_id": stable_candidate_id(candidate, image_key=image_key),
                "provenance_id": stable_provenance_id(candidate, image_key=image_key),
                "class_name": str(candidate.get("class_name") or ""),
                "stage_dispositions": {
                    "candidate_selection": disposition,
                    "candidate_selection_reason": reason,
                },
                "review_confidence_threshold": candidate.get("review_confidence_threshold"),
            }
        )
    return rows


def build_grade_materialization_rows(
    *,
    defects: Sequence[Any],
    candidate_records: Sequence[Mapping[str, Any]],
    grade_input_defect_ids: Iterable[str],
    arm: str = "",
    run_id: str = "",
) -> list[dict[str, Any]]:
    """Join VLM candidates to deduped defects and the exact grade input set."""

    candidate_by_detection_id = {
        str(row.get("detection_id") or ""): row
        for row in candidate_records
        if str(row.get("detection_id") or "")
    }
    grade_ids = {str(value) for value in grade_input_defect_ids}
    run_arm = str(arm or "").strip() or os.getenv("PREMIUM_RUN_ARM", "").strip() or "production"
    rows: list[dict[str, Any]] = []
    for defect in defects:
        defect_id = str(getattr(defect, "id", "") or "")
        origin_detection_id = str(getattr(defect, "origin_detection_id", "") or "")
        candidate = candidate_by_detection_id.get(origin_detection_id, {})
        view_value = str(getattr(getattr(defect, "view", ""), "value", getattr(defect, "view", "")))
        image_key = _image_key_for_candidate(candidate, image_id=defect_id, view=view_value)
        is_duplicate = bool(getattr(defect, "is_duplicate", False))
        in_grade = defect_id in grade_ids
        if is_duplicate:
            final_disposition = "duplicate_after_book_dedup"
        elif in_grade:
            final_disposition = "grade_materialized"
        elif bool(getattr(defect, "needs_human_review", False)):
            final_disposition = "human_review"
        else:
            final_disposition = "not_grade_eligible"
        rows.append(
            {
                "schema_version": SCHEMA_VERSION,
                "event": "grade_materialization",
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "image_key": image_key,
                "view": view_value,
                "arm": run_arm,
                **_paired_run_fields(run_id),
                "candidate_id": stable_candidate_id(candidate, image_key=image_key),
                "provenance_id": stable_provenance_id(candidate, image_key=image_key),
                "defect_id": defect_id,
                "class_name": str(getattr(defect, "defect_type", "") or ""),
                "stage_dispositions": {
                    "cross_view_dedup": "duplicate" if is_duplicate else "kept",
                    "grade_materialization": "included" if in_grade else "excluded",
                    "final_disposition": final_disposition,
                },
                "vlm_verdict": str(getattr(defect, "vlm_verdict", "") or ""),
                "grade_eligible": bool(getattr(defect, "grade_eligible", False)),
                "needs_human_review": bool(getattr(defect, "needs_human_review", False)),
            }
        )
    return rows


def build_view_terminal_summary_rows(
    *,
    view_inputs: Mapping[str, Mapping[str, Any]],
    deduped_defects: Sequence[Any],
    grade_input_defect_ids: Iterable[str],
    arm: str = "",
    run_id: str = "",
) -> list[dict[str, Any]]:
    """Emit one redacted terminal receipt for each processed view.

    The caller supplies only already-computed counters and selected input
    digests.  Final materialization is deliberately derived after cross-view
    deduplication and actual grade-input selection, never from pre-dedup view
    candidates.  No candidate descriptions, paths, crops, prompts, or images
    are serialized here.
    """

    grade_ids = {str(value) for value in grade_input_defect_ids}
    run_arm = str(arm or "").strip() or os.getenv("PREMIUM_RUN_ARM", "").strip() or "production"
    rows: list[dict[str, Any]] = []
    for view, input_row in sorted(view_inputs.items()):
        pixel_sha = str(input_row.get("selected_pixel_sha256") or "")
        source_sha = str(input_row.get("selected_source_sha256") or "")
        if not view or not pixel_sha or not source_sha:
            raise ValueError("terminal summary requires selected source and pixel hashes")
        defects = [
            defect for defect in deduped_defects
            if str(getattr(getattr(defect, "view", ""), "value", getattr(defect, "view", ""))) == view
        ]
        grade_count = sum(
            1 for defect in defects if str(getattr(defect, "id", "") or "") in grade_ids
        )
        source_health = input_row.get("proposal_source_health")
        compact_health: dict[str, dict[str, Any]] = {}
        if isinstance(source_health, Mapping):
            for source, health in sorted(source_health.items()):
                if not isinstance(health, Mapping):
                    continue
                compact_health[str(source)] = {
                    key: health.get(key) if type(health.get(key)) is bool else None
                    for key in ("attempted", "succeeded", "empty", "failed")
                }
                count = health.get("proposal_count")
                compact_health[str(source)]["proposal_count"] = (
                    count if type(count) is int and count >= 0 else None
                )
        source_state = "not_observed"
        if compact_health:
            if any(entry["failed"] for entry in compact_health.values()):
                source_state = "failed"
            elif all(
                all(type(entry[key]) is bool for key in ("attempted", "succeeded", "empty", "failed"))
                and entry["attempted"] and (entry["succeeded"] or entry["empty"])
                and entry["proposal_count"] is not None
                for entry in compact_health.values()
            ):
                # Every configured source needs observed health/counts. One
                # healthy source cannot hide another source's missing evidence.
                source_state = "observed"
        rows.append(
            {
                "schema_version": SCHEMA_VERSION,
                "event": "view_terminal_summary",
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "image_pixel_sha256": pixel_sha,
                "selected_source_sha256": source_sha,
                "image_key": diagnostic_image_key(image_sha256=pixel_sha, view=view),
                "view": view,
                "arm": run_arm,
                **_paired_run_fields(run_id),
                "proposal_source_health": {
                    "status": source_state,
                    "sources": compact_health,
                },
                "candidate_selection": dict(input_row.get("candidate_selection") or {}),
                "vlm": dict(input_row.get("vlm") or {}),
                "pruning_protection": dict(input_row.get("pruning_protection") or {}),
                "grade_materialization": {
                    "post_cross_view_dedup_count": len(defects),
                    "grade_input_count": grade_count,
                },
            }
        )
    return rows


def build_audit_import_rows(
    *,
    grade_result: Mapping[str, Any],
    audit_sessions: Sequence[Any],
    persisted: bool,
    run_id: str = "",
) -> list[dict[str, Any]]:
    """Record an audit projection/persist result without serializing image URIs."""

    defects = {
        str(row.get("id") or ""): row
        for row in (grade_result.get("defects") or [])
        if isinstance(row, Mapping)
    }
    rows: list[dict[str, Any]] = []
    for session in audit_sessions:
        view = str(getattr(getattr(session, "view", ""), "value", getattr(session, "view", "")))
        for proposal in getattr(session, "proposals", []) or []:
            defect_id = str(getattr(proposal, "proposal_id", "") or "")
            defect = defects.get(defect_id, {})
            image_key = _image_key_for_candidate(defect, image_id=defect_id, view=view)
            rows.append(
                {
                    "schema_version": SCHEMA_VERSION,
                    "event": "audit_import",
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "image_key": image_key,
                    "view": view,
                    **_paired_run_fields(run_id),
                    "candidate_id": stable_candidate_id(defect, image_key=image_key),
                    "provenance_id": stable_provenance_id(defect, image_key=image_key),
                    "defect_id": defect_id,
                    "audit_proposal_id": defect_id,
                    "stage_dispositions": {
                        "audit_import": "persisted" if persisted else "projected_not_persisted",
                        "final_disposition": "available_in_audit" if persisted else "not_persisted",
                    },
                }
            )
    return rows


def first_loss_stage(rows: Iterable[Mapping[str, Any]]) -> str | None:
    """Return the first observable loss stage for one candidate's ledger rows."""

    for stage_key, label in _LOSS_STAGE_ORDER:
        for row in rows:
            dispositions = row.get("stage_dispositions")
            if not isinstance(dispositions, Mapping):
                continue
            value = str(dispositions.get(stage_key) or "").lower()
            if value in {
                "reject",
                "rejected",
                "excluded",
                "not_reported",
                "not_grade_eligible",
            }:
                return label
    return None
