"""
Vision Ensemble Orchestrator.

Thin orchestrator that coordinates pluggable vision backends (YOLO, Ollama,
Baseline, Stub) through a tiled analysis pipeline:

  1. Full-image analysis
  2. Quadrant slicing (4 overlapping regions)
  3. Bottom-20% strip crop
  4. Parallel region analysis
  5. Spatial deduplication
  5.5. Mask2Former bouncer (Stage 2 refinement)
  6. Targeted defect refinement
  7. CIL grading

Backend implementations live in ``vision_backends.py``.
Merge/dedup logic lives in ``detection_merger.py``.
M2F bouncer logic lives in ``m2f_bouncer.py``.
Defect normalization lives in ``app.core.defect_normalization``.
"""

import asyncio
import json
import logging
import os
import time
import uuid
from pathlib import Path
from typing import List, Optional

from app.config import Settings
from app.core.bbox import VIRTUAL_CANVAS_SIZE, sanitize_virtual_bbox
from app.core.image_preprocess import load_image, slice_quadrants
from app.core.roi import RoiRegion, translate_roi_bbox_to_canvas
from app.core.telemetry import telemetry
from app.models.analysis import AnalysisResult, Defect

# Extracted modules
from app.services.detection_merger import (
    deduplicate_spatial_defects,
    merge_yolo_vlm_results,
    refine_single_defect,
)
from app.services.m2f_bouncer import refine_with_mask2former
from app.services.vision_backends import (
    BaselineBackend,
    OllamaBackend,
    StubBackend,
    VisionBackend,
    YOLOBackend,
)

logger = logging.getLogger(__name__)


class VisionEnsemble:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.backends: List[VisionBackend] = []

        # 1. YOLO Detector (highest priority - fastest and trained on our data)
        try:
            yolo = YOLOBackend(tier=settings.yolo_model_tier, use_sahi=settings.use_sahi)
            if yolo.model is not None:
                self.add_backend(yolo)
                logger.info("[Ensemble] YOLO backend enabled")
        except Exception as e:
            logger.error(f"Failed to initialize YOLOBackend: {e}")

        # 2. Vision Language Model — fallback for when YOLO has low confidence
        #    Supports three transports: "openrouter", "anthropic", or "ollama".
        if settings.vision_model_enabled:
            provider = settings.vlm_provider.lower()
            try:
                if provider == "openrouter":
                    # OpenRouter API (Qwen2.5-VL etc.) — no local health check
                    if not settings.openrouter_api_key:
                        raise ValueError("VLM_PROVIDER=openrouter but OPENROUTER_API_KEY not set")
                    self.add_backend(OllamaBackend(settings))
                    logger.info("[Ensemble] VLM backend enabled (OpenRouter %s)", settings.openrouter_vlm_model)
                elif provider == "anthropic":
                    # Anthropic API — no local health check needed
                    if not settings.anthropic_api_key:
                        raise ValueError("VLM_PROVIDER=anthropic but ANTHROPIC_API_KEY not set")
                    self.add_backend(OllamaBackend(settings))
                    logger.info("[Ensemble] VLM backend enabled (Anthropic %s)", settings.anthropic_vision_model)
                else:
                    # Ollama — quick health check before enabling
                    import httpx as _httpx
                    _hc = _httpx.get(f"{settings.ollama_base_url}/api/tags", timeout=3.0)
                    _hc.raise_for_status()
                    self.add_backend(OllamaBackend(settings))
                    logger.info("[Ensemble] VLM backend enabled (Ollama)")
            except Exception as e:
                logger.warning("[Ensemble] VLM backend not available (%s): %s", provider, e)

        # 3. Baseline Classifier
        try:
            from app.models.grading_model import get_baseline_classifier_runner

            bl = BaselineBackend()
            if get_baseline_classifier_runner():
                self.add_backend(bl)
        except Exception as e:
            logger.error(f"Failed to initialize BaselineBackend: {e}")

        # 4. Fallback to Stub
        if not self.backends:
            logger.warning(
                "No backends initialized successfully. Falling back to Stub."
            )
            self.add_backend(StubBackend())

    def add_backend(self, backend: VisionBackend):
        self.backends.append(backend)

    # ------------------------------------------------------------------
    # Single-image analysis (YOLO-first, VLM-fallback)
    # ------------------------------------------------------------------

    async def _analyze_single_image(
        self, image_path: str, role: str, region_context: Optional[str] = None
    ) -> AnalysisResult:
        """
        YOLO-First Pipeline with VLM Fallback.

        Strategy:
        1. Run YOLO first (fast, ~50ms)
        2. If high-confidence detections (avg >= 0.5): return YOLO results
        3. If low-confidence or no detections: trigger VLM for second opinion
        4. Merge results with YOLO priority for known classes
        """
        if not self.backends:
            return await StubBackend().analyze(image_path, role, region_context)

        # Configuration
        CONFIDENCE_THRESHOLD = 0.5  # Trigger VLM if avg confidence below this
        MIN_DETECTIONS = 1  # Trigger VLM if fewer detections

        # Set region context for debug output
        region_tag = region_context if region_context else "full"
        for backend in self.backends:
            if hasattr(backend, "client"):
                backend.client._current_region_context = region_tag

        # Find YOLO and VLM backends
        yolo_backend = None
        vlm_backend = None
        for backend in self.backends:
            if isinstance(backend, YOLOBackend):
                yolo_backend = backend
            elif isinstance(backend, OllamaBackend):
                vlm_backend = backend

        # Fallback: If no specialized backends, use first available (e.g. Stub)
        if yolo_backend is None and vlm_backend is None:
            for backend in self.backends:
                try:
                    result = await backend.analyze(image_path, role, region_context)
                    if result:
                        # Apply threshold filtering
                        from app.core.grading_conf import get_threshold as _get_thresh
                        result = AnalysisResult(
                            current_grade=result.current_grade,
                            potential_grade=result.potential_grade,
                            defects=[d for d in result.defects if d.confidence >= _get_thresh(d.type, default=0.4)],
                            page_quality=result.page_quality,
                            mode=result.mode,
                            model_version=result.model_version,
                        )
                        return result
                except Exception as e:
                    logger.error(f"Fallback backend {backend.name()} failed: {e}")

        # Step 1: Run YOLO first (fast path)
        yolo_result = None
        if yolo_backend:
            try:
                yolo_result = await yolo_backend.analyze(
                    image_path, role, region_context
                )
                if yolo_result:
                    logger.info(f"[YOLO] Detected {len(yolo_result.defects)} defects")
            except Exception as e:
                logger.error(f"[YOLO] Analysis failed: {e}")

        # Step 2: Evaluate YOLO confidence
        # Skip VLM for quadrant/crop analysis — only use VLM on full image pass
        # (VLM is slow and quadrant crops don't need OCR/identity extraction)
        is_crop = region_context is not None
        need_vlm_fallback = False
        if is_crop:
            need_vlm_fallback = False
            logger.info(f"[Pipeline] Skipping VLM for crop region: {region_context}")
        elif yolo_result is None or len(yolo_result.defects) < MIN_DETECTIONS:
            # No detections on full image - need VLM
            need_vlm_fallback = True
            logger.info("[Pipeline] No YOLO detections, triggering VLM fallback")
        elif yolo_result and yolo_result.defects:
            # Check average confidence
            avg_confidence = sum(d.confidence for d in yolo_result.defects) / len(
                yolo_result.defects
            )
            if avg_confidence < CONFIDENCE_THRESHOLD:
                need_vlm_fallback = True
                logger.info(
                    f"[Pipeline] Low YOLO confidence ({avg_confidence:.2f}), triggering VLM fallback"
                )
            else:
                logger.info(
                    f"[Pipeline] High YOLO confidence ({avg_confidence:.2f}), skipping VLM"
                )

        # Step 3: Run VLM if needed
        vlm_result = None
        if need_vlm_fallback and vlm_backend:
            try:
                vlm_result = await vlm_backend.analyze(image_path, role, region_context)
                if vlm_result:
                    logger.info(f"[VLM] Detected {len(vlm_result.defects)} defects")
            except Exception as e:
                logger.error(f"[VLM] Analysis failed: {e}")

        # Step 4: Merge results with YOLO priority
        final_result = merge_yolo_vlm_results(yolo_result, vlm_result)

        # Apply threshold filtering
        from app.core.grading_conf import get_threshold

        filtered_defects = []
        for d in final_result.defects:
            threshold = get_threshold(d.type, default=0.4)
            if d.confidence >= threshold:
                filtered_defects.append(d)

        return AnalysisResult(
            current_grade=final_result.current_grade,
            potential_grade=final_result.potential_grade,
            defects=filtered_defects,
            page_quality=final_result.page_quality,
            comic_name=final_result.comic_name,
            issue_number=final_result.issue_number,
            publication_year=final_result.publication_year,
            publisher=final_result.publisher,
            variant_type=final_result.variant_type,
            roi=final_result.roi,
            mode=final_result.mode,
            model_version=final_result.model_version,
        )

    # ------------------------------------------------------------------
    # Main 7-step tiling pipeline
    # ------------------------------------------------------------------

    async def run(
        self, image_path: str, role: str, comic_id: str = "unknown"
    ) -> AnalysisResult:
        """
        Orchestrate Tiling Strategy:
        1. Analyze Full Image
        2. Analyze 4 Quadrants
        3. Merge Results
        """
        start_time = time.time()

        # 1. Full Image Pass
        full_res_task = self._analyze_single_image(
            image_path, role, region_context=None
        )

        # 2. Generate Crops
        output_dir = Path(image_path).parent / ".crops" / str(uuid.uuid4())
        try:
            crops_map = slice_quadrants(Path(image_path), output_dir)
        except Exception as e:
            logger.error(
                f"Failed to slice quadrants: {e}. Falling back to full image only."
            )
            return await full_res_task

        # --- Bottom 20% strip crop (full width) ---
        try:
            img = load_image(Path(image_path))
            w, h = img.size
            y1 = int(h * 0.80)  # bottom 20%
            bottom_crop = img.crop((0, y1, w, h))
            bottom_path = (
                output_dir
                / f"{Path(image_path).stem}_bottom20{Path(image_path).suffix}"
            )
            bottom_crop.save(bottom_path, quality=95)
            crops_map["bottom20"] = bottom_path
        except Exception as e:
            logger.warning(f"Failed to create bottom20 crop: {e}")

        # 3. Run Quadrant Analysis in Parallel
        tasks = [full_res_task]
        regions_order = []

        for region_name, crop_path in crops_map.items():
            regions_order.append(region_name)
            tasks.append(
                self._analyze_single_image(
                    str(crop_path), role, region_context=region_name
                )
            )

        results = await asyncio.gather(*tasks, return_exceptions=True)

        # Cleanup crops
        try:
            import shutil
            shutil.rmtree(output_dir)
        except Exception as e:
            logger.warning(f"Failed to cleanup temp crops: {e}")

        # 4. Aggregate
        full_result = results[0]
        if isinstance(full_result, Exception):
            logger.error(f"Full image analysis failed: {full_result}")
            full_result = await StubBackend().analyze(image_path, role)

        all_defects = list(full_result.defects)

        # Process Quadrants — translate region-local bboxes to global canvas
        quadrant_results = results[1:]
        for idx, res in enumerate(quadrant_results):
            if isinstance(res, Exception):
                logger.error(f"Quadrant analysis failed: {res}")
                continue

            region_key = regions_order[idx]
            is_quadrant = region_key in {"tl", "tr", "bl", "br"}
            is_bottom20 = region_key == "bottom20"

            if not (is_quadrant or is_bottom20):
                continue

            for d in res.defects:
                norm_bbox = [x / VIRTUAL_CANVAS_SIZE for x in d.bbox]

                if is_quadrant:
                    region_enum = RoiRegion(region_key)
                    global_norm_bbox = translate_roi_bbox_to_canvas(
                        roi_bbox=norm_bbox,
                        region=region_enum,
                        overlap=0.05,
                    )
                else:
                    # bottom20 custom ROI slice
                    rx1, ry1, rx2, ry2 = (0.0, 0.80, 1.0, 1.0)
                    roi_w = rx2 - rx1
                    roi_h = ry2 - ry1
                    global_norm_bbox = (
                        rx1 + (norm_bbox[0] * roi_w),
                        ry1 + (norm_bbox[1] * roi_h),
                        rx1 + (norm_bbox[2] * roi_w),
                        ry1 + (norm_bbox[3] * roi_h),
                    )

                global_bbox = [
                    global_norm_bbox[0] * VIRTUAL_CANVAS_SIZE,
                    global_norm_bbox[1] * VIRTUAL_CANVAS_SIZE,
                    global_norm_bbox[2] * VIRTUAL_CANVAS_SIZE,
                    global_norm_bbox[3] * VIRTUAL_CANVAS_SIZE,
                ]

                d.bbox = list(
                    sanitize_virtual_bbox(global_bbox, size=VIRTUAL_CANVAS_SIZE)
                )
                d.roi_region = region_key
                all_defects.append(d)

        # Spatial distribution logging
        spatial_distribution = {
            "full": len([d for d in all_defects if d.roi_region is None]),
            "tl": len([d for d in all_defects if d.roi_region == "tl"]),
            "tr": len([d for d in all_defects if d.roi_region == "tr"]),
            "bl": len([d for d in all_defects if d.roi_region == "bl"]),
            "br": len([d for d in all_defects if d.roi_region == "br"]),
            "bottom20": len([d for d in all_defects if d.roi_region == "bottom20"]),
        }
        logger.info(f"Spatial distribution before merge: {spatial_distribution}")

        # 5. Deduplicate
        final_defects, merge_stats = deduplicate_spatial_defects(all_defects)
        logger.info(f"Merge stats: {merge_stats}")

        # 5.5 Mask2Former Bouncer (Stage 2 refinement)
        m2f_was_used = False
        pre_m2f_count = len(final_defects)
        m2f_stats = {}
        try:
            final_defects, m2f_was_used, m2f_stats = await refine_with_mask2former(
                image_path, final_defects
            )
            if m2f_was_used:
                logger.info(
                    f"[M2F] Bouncer: {pre_m2f_count} → {len(final_defects)} defects"
                )
                # Feed dashboard metrics accumulator
                try:
                    telemetry.log_bouncer_stats(
                        comic_id=comic_id,
                        m2f_selected=m2f_stats.get("total", 0),
                        m2f_kept=m2f_stats.get("confirmed", 0),
                        m2f_rejected=m2f_stats.get("rejected", 0),
                        m2f_no_detect=m2f_stats.get("m2f_empty", 0),
                        critical_overrides=m2f_stats.get("override", 0),
                        passthrough_count=0,
                    )
                except Exception:
                    pass
        except Exception as e:
            logger.warning(f"[M2F] Bouncer failed, using YOLO-only: {e}")

        # 6. Filter and Refine (The "Quick Scan" Refiner Step)
        refined_defects = []
        refine_tasks = []

        # Use first backend for refinement (typically Ollama)
        refine_backend = self.backends[0] if self.backends else None

        for d in final_defects:
            needs_refinement = False

            # 1. Always refine ambiguous stuff
            if d.confidence < 0.6 or d.type == "unknown":
                needs_refinement = True
            # 2. Refine specific types near edges (prone to false positives)
            # Keep legacy aliases for backward compatibility with older labels.
            elif d.type in ["crease_bend", "surface_wear", "crease", "surface_impression"]:
                is_bottom_context = d.roi_region in ["bottom20", "bl", "br"]
                x1, y1, x2, y2 = d.bbox
                near_edge = (x1 < 100) or (y1 < 100) or (x2 > 900) or (y2 > 900)
                if is_bottom_context or near_edge:
                    needs_refinement = True

            if needs_refinement:
                refine_tasks.append(
                    refine_single_defect(image_path, d, refine_backend)
                )
            else:
                refined_defects.append(d)

        if refine_tasks:
            logger.info(f"Refining {len(refine_tasks)} defects...")
            refined_results = await asyncio.gather(
                *refine_tasks, return_exceptions=True
            )
            for r in refined_results:
                if isinstance(r, Defect):
                    refined_defects.append(r)

        # 7. Calculate Final Grade (CIL pipeline)
        from app.core.combine_grades import defect_to_sahi_detection
        from app.core.condition_grading import compute_grade_from_profile
        from app.core.defect_mapper import get_defect_mapper

        mapper = get_defect_mapper()
        sahi_detections = [defect_to_sahi_detection(d) for d in refined_defects]
        profile, _evidence = mapper.map_detections(sahi_detections)
        grade_result = compute_grade_from_profile(profile)

        c_grade = grade_result.current_grade_str
        p_grade = grade_result.potential_grade_str
        meta = grade_result.to_dict()

        # ---- Debug output ----
        trace_path = os.path.join(os.getcwd(), "last_grading_trace.json")
        with open(trace_path, "w") as f:
            json.dump(
                {
                    "context": "Global Merged Result",
                    "defects_evaluated": [d.model_dump() for d in refined_defects],
                    "calculation_meta": meta,
                    "final_current": c_grade,
                    "final_potential": p_grade,
                },
                f,
                indent=2,
            )

        _m2f_tag = "+m2f" if m2f_was_used else ""
        debug_summary = {
            "timestamp": time.time(),
            "comic_id": comic_id,
            "role": role,
            "duration_ms": int((time.time() - start_time) * 1000),
            "model_version": f"tiled-ensemble-v2 (quadrants=4,bottom20=1,refiner=1{_m2f_tag})",
            "spatial_analysis": {
                "regions_analyzed": list(crops_map.keys()) + ["full"],
                "defects_per_region": spatial_distribution,
                "total_defects_raw": len(all_defects),
            },
            "merging": merge_stats,
            "m2f_bouncer": {
                "enabled": m2f_was_used,
                "pre_bouncer_count": pre_m2f_count,
                "post_bouncer_count": len(final_defects) if m2f_was_used else pre_m2f_count,
            },
            "refinement": {
                "defects_refined": len(refine_tasks) if refine_tasks else 0,
                "refinement_ratio_pct": (
                    round(len(refine_tasks) / len(final_defects) * 100, 1)
                    if final_defects and refine_tasks
                    else 0
                ),
            },
            "grading": meta,
            "defect_type_distribution": {
                defect_type: len([d for d in refined_defects if d.type == defect_type])
                for defect_type in set(d.type for d in refined_defects)
            },
            "performance": {
                "total_ms": int((time.time() - start_time) * 1000),
                "per_region_avg_ms": (
                    int((time.time() - start_time) * 1000 / (len(crops_map) + 1))
                    if crops_map
                    else 0
                ),
            },
        }

        summary_path = os.path.join(os.getcwd(), "last_debug_summary.json")
        with open(summary_path, "w", encoding="utf-8") as f:
            json.dump(debug_summary, f, indent=2)

        # Optional: Clean up per-region debug files
        if not os.getenv("DEBUG_KEEP_ALL_OUTPUTS", "false").lower() == "true":
            for region in ["full", "tl", "tr", "bl", "br", "bottom20"]:
                try:
                    os.remove(f"last_vision_raw_{region}.txt")
                except Exception:
                    pass

        # ---- Telemetry ----
        duration = int((time.time() - start_time) * 1000)
        confidences = [
            d.confidence for d in refined_defects if d.confidence is not None
        ]
        avg_confidence = sum(confidences) / len(confidences) if confidences else 0.0
        telemetry.log_inference(
            comic_id=comic_id,
            view=role,
            model_version=f"tiled-ensemble-v2 (quadrants=4,bottom20=1,refiner=1{_m2f_tag})",
            duration_ms=duration,
            defect_count=len(refined_defects),
            avg_confidence=avg_confidence,
        )

        return AnalysisResult(
            current_grade=c_grade,
            potential_grade=p_grade,
            defects=refined_defects,
            grading_meta=meta,
            confidence_score=round(grade_result.confidence_score, 2),
            grade_range=list(grade_result.grade_range),
            confidence_display=meta.get("confidence_display"),
            dimension_scores=grade_result.dimension_scores,
            page_quality=full_result.page_quality,
            comic_name=full_result.comic_name,
            issue_number=full_result.issue_number,
            publication_year=full_result.publication_year,
            publisher=full_result.publisher,
            variant_type=full_result.variant_type,
            roi=full_result.roi,
            mode="tiled_ensemble",
            model_version="tiled-v2-refined+m2f" if m2f_was_used else "tiled-v2-refined",
        )


# ---------------------------------------------------------------------------
# Module-level singleton — avoids re-loading YOLO model on every request
# ---------------------------------------------------------------------------

_ensemble_instance: Optional[VisionEnsemble] = None


def get_ensemble(settings: Optional[Settings] = None) -> VisionEnsemble:
    """Return a lazily-initialised singleton ``VisionEnsemble``."""
    global _ensemble_instance
    if _ensemble_instance is None:
        _ensemble_instance = VisionEnsemble(settings or Settings())
    return _ensemble_instance


# ---------------------------------------------------------------------------
# Backward-compatibility re-exports
# (so `from app.services.vision_ensemble import YOLOBackend` etc. still works)
# ---------------------------------------------------------------------------

from app.core.defect_normalization import (  # noqa: E402, F401
    DEFECT_TYPE_NORMALIZE,
    normalize_defect_type,
)
from app.services.vision_backends import (  # noqa: E402, F401
    BaselineBackend as BaselineBackend,
    OllamaBackend as OllamaBackend,
    StubBackend as StubBackend,
    VisionBackend as VisionBackend,
    YOLOBackend as YOLOBackend,
)
