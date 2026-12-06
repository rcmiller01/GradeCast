"""Service helpers for grading uploads plus finalize-session persistence."""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, UploadFile

from app.core.annotation_schema import (
    DEFAULT_DATASET_VERSION,
    AnnotationEntry,
    AtomicDefect,
    BoundingBox,
    ConditionDelta,
)
from app.core.annotation_store import append_entries
from app.core.condition_deltas import build_condition_deltas
from app.core.fs_layout import ensure_comic_layout, get_comic_root
from app.core.telemetry import telemetry
from app.models.analysis import AnalysisResult
from app.models.analysis import FinalizeRequest as LegacyFinalizeRequest
from app.models.grading_model import quick_grade_inference
from app.models.grading_session import (
    FinalizeDefect,
    FinalizeRequest,
    FinalizeResponse,
    FinalizeViewPayload,
)


class GradingService:
    async def process_upload(
        self, file: UploadFile, comic_id: str, view: str
    ) -> AnalysisResult:
        """Handle file persistence and trigger grading inference for a single view."""

        layout = ensure_comic_layout(comic_id, views=[view])
        target_path = layout["baseline_views"].get(view)
        if not target_path:
            target_path = get_comic_root(comic_id) / "baseline" / f"{view}.jpg"

        try:
            with target_path.open("wb") as buffer:
                shutil.copyfileobj(file.file, buffer)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=500, detail=f"Failed to save image: {exc}"
            ) from exc

        # Use Vision Ensemble (singleton — avoids reloading YOLO per request)
        from app.services.vision_ensemble import get_ensemble

        ensemble = get_ensemble()
        try:
            result = await ensemble.run(str(target_path), role=view, comic_id=comic_id)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=500, detail=f"Ensemble inference failed: {exc}"
            ) from exc

        # Enrich with FMV data if we have comic identity
        if result.comic_name and result.issue_number:
            try:
                await self._enrich_with_fmv(result)
            except Exception as e:
                # Don't fail request if pricing lookup fails
                print(f"[FMV] Warning: Failed to fetch pricing: {e}")

        # Store prediction for RL comparison on finalize
        try:
            from scripts.rl.prediction_cache import get_prediction_cache

            cache = get_prediction_cache()
            cache.store(
                comic_id=comic_id,
                view=view,
                image_path=str(target_path),
                defects=[d.model_dump() for d in result.defects],
                grade=result.current_grade,
            )
        except Exception as e:
            # Don't fail the request if RL caching fails
            print(f"[RL] Warning: Failed to cache prediction: {e}")

        return result

    async def finalize_grading(self, request: LegacyFinalizeRequest) -> Dict[str, Any]:
        """Persist verified per-view defects provided by legacy finalize endpoint."""

        entries: List[AnnotationEntry] = []
        for defect in request.defects:
            bbox = None
            if defect.bbox and len(defect.bbox) == 4:
                bbox = BoundingBox(
                    x_min=defect.bbox[0],
                    y_min=defect.bbox[1],
                    x_max=defect.bbox[2],
                    y_max=defect.bbox[3],
                )

            entries.append(
                AnnotationEntry(
                    comic_id=request.comic_id,
                    filename=f"{request.view}.jpg",
                    view=request.view,
                    defect_types=[defect.type],
                    severity=defect.severity,
                    bbox=bbox,
                    condition_deltas=build_condition_deltas(
                        defect.type,
                        defect.severity,
                        bbox,
                        request.view,
                        detection_id=defect.id,
                    ),
                    notes=request.notes,
                )
            )

        if not entries:
            entries.append(
                AnnotationEntry(
                    comic_id=request.comic_id,
                    filename=f"{request.view}.jpg",
                    view=request.view,
                    defect_types=[],
                    condition_deltas=[],
                    notes=request.notes,
                )
            )

        append_entries(entries)

        # RL: Compare finalized defects vs original predictions
        try:
            from pathlib import Path

            from scripts.rl.edit_tracker import get_tracker
            from scripts.rl.prediction_cache import get_prediction_cache

            cache = get_prediction_cache()
            cached = cache.get(request.comic_id, request.view)

            if cached:
                from app.core.grading_logic import calculate_iou

                tracker = get_tracker()
                image_path = Path(cached.image_path)
                original_defects = cached.defects
                final_defects = [
                    {"type": d.type, "bbox": d.bbox, "severity": getattr(d, "severity", None)}
                    for d in request.defects
                ]

                # IoU-based instance matching
                IOU_MATCH_THRESHOLD = 0.3
                matched_originals: set[int] = set()
                matched_finals: set[int] = set()

                for i, orig_d in enumerate(original_defects):
                    orig_bbox = orig_d.get("bbox", [0, 0, 0, 0])
                    best_iou = 0.0
                    best_j = -1
                    for j, final_d in enumerate(final_defects):
                        if j in matched_finals:
                            continue
                        iou = calculate_iou(orig_bbox, final_d.get("bbox", [0, 0, 0, 0]))
                        if iou > best_iou:
                            best_iou = iou
                            best_j = j

                    if best_iou >= IOU_MATCH_THRESHOLD and best_j >= 0:
                        matched_originals.add(i)
                        matched_finals.add(best_j)
                        final_match = final_defects[best_j]
                        if orig_d.get("type") != final_match.get("type") or \
                           orig_d.get("severity") != final_match.get("severity"):
                            tracker.record_modification(
                                image_id=request.comic_id,
                                image_path=image_path,
                                original=orig_d,
                                corrected=final_match,
                            )

                for i, orig_d in enumerate(original_defects):
                    if i not in matched_originals:
                        tracker.record_deletion(
                            image_id=request.comic_id,
                            image_path=image_path,
                            annotation=orig_d,
                        )

                for j, final_d in enumerate(final_defects):
                    if j not in matched_finals:
                        tracker.record_addition(
                            image_id=request.comic_id,
                            image_path=image_path,
                            annotation=final_d,
                        )

                cache.remove(request.comic_id, request.view)

                # Check if training should be triggered
                if tracker.should_trigger_training():
                    from scripts.rl.trainer import train_from_corrections

                    corrections = tracker.get_untrained_corrections()
                    train_from_corrections(corrections)
                    tracker.mark_trained()

        except Exception as e:
            # Don't fail the request if RL tracking fails
            print(f"[RL] Warning: Failed to track corrections: {e}")

        telemetry.log_correction(
            comic_id=request.comic_id,
            view=request.view,
            original_defect_count=None,
            final_defect_count=len(request.defects),
            notes_length=len(request.notes) if request.notes else 0,
        )

        return {"status": "success", "count": len(entries)}

    async def _enrich_with_fmv(self, result: AnalysisResult) -> None:
        """Enrich grading result with Fair Market Value data."""
        from datetime import datetime, timezone

        from app.config import Settings
        from app.services.pricing_cache import get_cached_price, normalize_key
        from app.services.pricing_providers import get_composite_price

        settings = Settings()

        # Skip if pricing is disabled
        if not settings.live_pricing_enabled:
            result.fmv_locked = True
            result.fmv_upgrade_message = "Pricing data is currently unavailable"
            return

        # Build issue identifier from comic identity
        issue_str = f"{result.comic_name} #{result.issue_number}"

        # Fetch pricing for current grade
        try:
            n_issue, n_grade = await normalize_key(issue_str, result.current_grade)
            cached = await get_cached_price(n_issue, n_grade)

            # Check cache freshness
            now = datetime.now(timezone.utc)
            if cached:
                last_update = cached.last_updated
                if last_update.tzinfo is None:
                    last_update = last_update.replace(tzinfo=timezone.utc)

                delta_seconds = (now - last_update).total_seconds()
                if delta_seconds < settings.pricing_cache_ttl_seconds:
                    result.fmv_current = cached.current_price
                    result.fmv_source = cached.source
                    result.fmv_last_updated = cached.last_updated.isoformat()
                else:
                    # Fetch live pricing
                    live_price = await get_composite_price(
                        n_issue,
                        n_grade,
                        year=result.publication_year,
                        publisher=result.publisher,
                    )
                    if live_price:
                        result.fmv_current = live_price.current_price
                        result.fmv_source = live_price.source
                        result.fmv_last_updated = live_price.last_updated.isoformat()
            else:
                # No cache, fetch live
                live_price = await get_composite_price(
                    n_issue,
                    n_grade,
                    year=result.publication_year,
                    publisher=result.publisher,
                )
                if live_price:
                    result.fmv_current = live_price.current_price
                    result.fmv_source = live_price.source
                    result.fmv_last_updated = live_price.last_updated.isoformat()

        except Exception as e:
            print(f"[FMV] Failed to fetch current grade pricing: {e}")

        # Fetch pricing for potential grade if different from current
        if result.potential_grade != result.current_grade:
            try:
                n_issue_pot, n_grade_pot = await normalize_key(
                    issue_str, result.potential_grade
                )
                cached_pot = await get_cached_price(n_issue_pot, n_grade_pot)

                if cached_pot:
                    last_update_pot = cached_pot.last_updated
                    if last_update_pot.tzinfo is None:
                        last_update_pot = last_update_pot.replace(tzinfo=timezone.utc)

                    delta_seconds_pot = (now - last_update_pot).total_seconds()
                    if delta_seconds_pot < settings.pricing_cache_ttl_seconds:
                        result.fmv_potential = cached_pot.current_price
                    else:
                        live_price_pot = await get_composite_price(
                            n_issue_pot,
                            n_grade_pot,
                            year=result.publication_year,
                            publisher=result.publisher,
                        )
                        if live_price_pot:
                            result.fmv_potential = live_price_pot.current_price
                else:
                    live_price_pot = await get_composite_price(
                        n_issue_pot,
                        n_grade_pot,
                        year=result.publication_year,
                        publisher=result.publisher,
                    )
                    if live_price_pot:
                        result.fmv_potential = live_price_pot.current_price

            except Exception as e:
                print(f"[FMV] Failed to fetch potential grade pricing: {e}")


grading_service = GradingService()


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _build_bbox(defect: FinalizeDefect) -> BoundingBox | None:
    if not defect.bbox or len(defect.bbox) < 4:
        return None
    x_min, y_min, x_max, y_max = (float(value) for value in defect.bbox[:4])
    return BoundingBox(x_min=x_min, y_min=y_min, x_max=x_max, y_max=y_max)


def _aggregate_notes(*parts: Optional[str]) -> Optional[str]:
    tokens = [part.strip() for part in parts if part and part.strip()]
    return " | ".join(tokens) if tokens else None


def _build_entry(
    request: FinalizeRequest,
    view: FinalizeViewPayload,
    defect: FinalizeDefect | None,
    dataset_version: str,
) -> AnnotationEntry:
    defect_types = [defect.type] if defect else []
    severity = defect.severity if defect else None
    bbox = _build_bbox(defect) if defect else None
    location_roi = defect.location_roi if defect else None
    notes = _aggregate_notes(
        request.notes, view.notes, defect.notes if defect else None
    )

    filename = (view.filename or "").strip()
    if not filename:
        filename = f"{request.comic_id}::{view.view}"

    # Build atomic defect if defect is provided
    atomic_defects = []
    if defect:
        atomic_defect = AtomicDefect(
            id=defect.id,
            type=defect.type,
            severity=defect.severity,
            confidence=1.0,  # User-confirmed defects have 100% confidence
            bbox=bbox,
            location_roi=location_roi,
            roi_region=(
                defect.location_roi.model_dump() if defect.location_roi else None
            ),
            pressability="unknown",  # Will be enriched later from taxonomy
            color_break=False,  # Will be enriched later from taxonomy
            source="manual",  # User finalization
        )
        atomic_defects.append(atomic_defect)

    return AnnotationEntry(
        comic_id=request.comic_id,
        filename=filename,
        view=view.view,
        defect_types=defect_types,
        severity=severity,
        location_roi=location_roi,
        bbox=bbox,
        condition_deltas=build_condition_deltas(
            defect.type if defect else None,
            severity,
            bbox,
            view.view,
            detection_id=defect.id if defect else None,
        ),
        atomic_defects=atomic_defects,
        notes=notes,
        exif=view.exif,
        source_image=view.source_image,
        dataset_version=dataset_version,
    )


def finalize_grading_session(
    request: FinalizeRequest,
    *,
    root_path: Path | None = None,
) -> FinalizeResponse:
    """Persist finalized session defects using the structured multi-view payload."""

    dataset_version = request.dataset_version or DEFAULT_DATASET_VERSION
    entries: List[AnnotationEntry] = []

    for view in request.views:
        if view.defects:
            for defect in view.defects:
                entries.append(_build_entry(request, view, defect, dataset_version))
        else:
            entries.append(_build_entry(request, view, None, dataset_version))

    if not entries:
        placeholder_view = FinalizeViewPayload(
            view="front_cover", filename=f"{request.comic_id}::session"
        )
        entries.append(_build_entry(request, placeholder_view, None, dataset_version))

    target_root = root_path or PROJECT_ROOT
    append_entries(entries, root=target_root)

    # Calculate final grade for logs
    try:
        from app.models.analysis import AnalysisResult, Defect
        from app.models.grading_model import FullGradeRequest, compute_full_grade

        # Convert AnnotationEntries back to temporary AnalysisResults for grading calculation
        # This is a bit circular but ensures we log the "Official Grade" as per the engine
        # Helper to rebuild Defect objects from entries
        def entry_to_defects(entry: AnnotationEntry) -> List[Defect]:
            defects = []
            for dt in entry.defect_types:
                if not dt:
                    continue
                defects.append(
                    Defect(
                        id=str(uuid.uuid4()),
                        type=dt,
                        bbox=entry.bbox.to_list() if entry.bbox else [0, 0, 0, 0],
                        confidence=1.0,
                        # Defaults
                        color_break=True,
                        pressability="none",
                        fix_method_category="none",
                        safety_level="high",
                        expected_grade_delta_min=0.2,
                        expected_grade_delta_max=0.5,
                    )
                )
            return defects

        view_map = {e.view: e for e in entries}

        # Build shallow results
        def make_ar(view_name):
            entry = view_map.get(view_name)
            if not entry:
                return None
            return AnalysisResult(
                current_grade="10.0",
                potential_grade="10.0",
                defects=entry_to_defects(entry),
                mode="finalized",
            )

        grade_req = FullGradeRequest(
            front=make_ar("front_cover"),
            back=make_ar("back_cover"),
            interior=make_ar("interior_page"),
            staples=make_ar("staples_centerfold"),
        )

        session_result = compute_full_grade(grade_req)
        final_grade_log = session_result.final_grade

        # Extract distribution
        defect_distribution = session_result.defect_count_by_type

    except Exception as e:
        # Fallback if calculation fails (shouldn't block persistence)
        # logger.error(f"Failed to calculate final grade for log: {e}")
        final_grade_log = "Error"
        defect_distribution = {}

    telemetry.log_session_summary(
        comic_id=request.comic_id,
        total_defects=len(entries),
        final_grade=final_grade_log,
        duration_total_ms=0.0,
        defect_distribution=defect_distribution,
        correction_stats=request.correction_stats,
    )

    return FinalizeResponse(
        session_id=request.session_id,
        annotations_written=len(entries),
        dataset_version=dataset_version,
    )
