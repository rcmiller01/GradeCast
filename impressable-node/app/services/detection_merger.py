"""
Detection Merging & Deduplication for Quick-Grade Pipeline.

Three functions extracted from VisionEnsemble:
  - merge_yolo_vlm_results  — fuse YOLO + VLM detections with YOLO priority
  - deduplicate_spatial_defects — IoU + center-distance clustering across tiled regions
  - refine_single_defect — per-defect VLM crop-and-check refinement

Note: ``detection_fusion.py`` handles the *premium pipeline's* three-way fusion
(YOLO + VLM + clean-cover-diff).  This module handles the *quick-grade* merge.
"""

import logging
import os
import uuid
from pathlib import Path
from typing import List, Optional

from app.core.bbox import VIRTUAL_CANVAS_SIZE
from app.core.condition_grading import compute_grade_from_profile
from app.core.defect_mapper import SAHIDetection, get_defect_mapper
from app.core.grading_logic import calculate_iou
from app.core.image_preprocess import load_image
from app.models.analysis import AnalysisResult, Defect

logger = logging.getLogger(__name__)

# All 16 YOLO classes (known canonical types)
YOLO_CLASSES = {
    "spine_stress",
    "corner_wear",
    "crease_bend",
    "tear_chip",
    "stain",
    "foxing",
    "surface_wear",
    "writing_marking",
    "tape",
    "spine_split",
    "staple_detached",
    "detached_cover",
    "missing_piece",
    "water_damage",
    "color_fading",
    "staple_issue",
}


# ---------------------------------------------------------------------------
# YOLO / VLM fusion + CIL grade computation
# ---------------------------------------------------------------------------

def merge_yolo_vlm_results(
    yolo_result: Optional[AnalysisResult],
    vlm_result: Optional[AnalysisResult],
) -> AnalysisResult:
    """
    Merge YOLO and VLM results with YOLO priority.

    Strategy:
    - YOLO detections are primary (structured, known classes)
    - VLM detections are secondary (free-form, may find new types)
    - Avoid duplicates by checking IoU overlap
    """
    merged_defects: List[Defect] = []

    # Add all YOLO defects (priority)
    if yolo_result and yolo_result.defects:
        for d in yolo_result.defects:
            d.source = "yolo"
            merged_defects.append(d)

    # Add non-overlapping VLM defects
    if vlm_result and vlm_result.defects:
        for vlm_defect in vlm_result.defects:
            vlm_defect.source = "vlm"

            # Check if this defect overlaps with any YOLO detection
            is_duplicate = False
            for yolo_defect in merged_defects:
                iou = calculate_iou(vlm_defect.bbox, yolo_defect.bbox)
                # If high overlap AND same type, skip (duplicate)
                if iou > 0.3 and vlm_defect.type == yolo_defect.type:
                    is_duplicate = True
                    break
                # If high overlap but different type, add as VLM alternative insight
                elif iou > 0.5:
                    # VLM disagrees on type - keep both but mark VLM as secondary
                    vlm_defect.description = (
                        f"[VLM opinion] {vlm_defect.description}"
                    )

            if not is_duplicate:
                # If VLM found something YOLO doesn't know about, flag it
                if vlm_defect.type not in YOLO_CLASSES:
                    vlm_defect.description = f"[Open-set] {vlm_defect.description}"
                merged_defects.append(vlm_defect)

    # Convert merged defects to SAHIDetection for CIL grading
    mapper = get_defect_mapper()
    sahi_detections = []

    for d in merged_defects:
        sahi_detections.append(
            SAHIDetection(
                id=d.id,
                defect_type=d.type,
                bbox=d.bbox,
                severity=(
                    5.0 if d.severity == "moderate" else 1.0
                ),  # Approximate mapping if numeric missing
                description=d.description,
                confidence=d.confidence,
            )
        )

    # Compute Grade using CIL
    profile, evidence = mapper.map_detections(sahi_detections)
    grade_result = compute_grade_from_profile(profile)

    # Use CIL grade as authoritative
    current_grade = grade_result.current_grade_str
    potential_grade = grade_result.potential_grade_str
    confidence_score = grade_result.confidence_score
    grade_range = list(grade_result.grade_range)

    # Fallback for metadata if needed
    if yolo_result:
        base_result = yolo_result
        mode = "yolo_cil"
    elif vlm_result:
        base_result = vlm_result
        mode = "vlm_cil"
    else:
        base_result = AnalysisResult(
            current_grade="unknown",
            potential_grade="unknown",
            defects=[],
            mode="stub",
            model_version="none",
        )
        mode = "stub"

    return AnalysisResult(
        current_grade=current_grade,
        potential_grade=potential_grade,
        defects=merged_defects,
        confidence_score=confidence_score,
        grade_range=grade_range,
        confidence_display=grade_result.to_dict().get("confidence_display"),
        dimension_scores=grade_result.to_dict().get("dimension_scores"),
        grading_meta=grade_result.to_dict(),  # Preserve full breakdown
        page_quality=(
            base_result.page_quality
            if hasattr(base_result, "page_quality")
            else None
        ),
        comic_name=(
            base_result.comic_name if hasattr(base_result, "comic_name") else None
        ),
        issue_number=(
            base_result.issue_number
            if hasattr(base_result, "issue_number")
            else None
        ),
        publication_year=(
            base_result.publication_year
            if hasattr(base_result, "publication_year")
            else None
        ),
        publisher=(
            base_result.publisher if hasattr(base_result, "publisher") else None
        ),
        variant_type=(
            base_result.variant_type
            if hasattr(base_result, "variant_type")
            else None
        ),
        roi=base_result.roi if hasattr(base_result, "roi") else None,
        mode=f"yolo_first_{mode}",
        model_version=f"yolo+vlm+cil",
    )


# ---------------------------------------------------------------------------
# Spatial deduplication (across tiled regions)
# ---------------------------------------------------------------------------

def deduplicate_spatial_defects(
    all_defects: List[Defect],
) -> tuple[List[Defect], dict]:
    """
    Deduplicate defects found across overlapping tiled regions.

    Uses IoU + center-to-center distance for small defects.
    Returns (deduplicated_defects, merge_stats).
    """
    final_defects: List[Defect] = []

    # Sort by confidence descending
    all_defects_sorted = sorted(all_defects, key=lambda x: x.confidence, reverse=True)

    processed_indices: set[int] = set()
    for i, d1 in enumerate(all_defects_sorted):
        if i in processed_indices:
            continue

        cluster = [d1]
        processed_indices.add(i)

        for j, d2 in enumerate(all_defects_sorted):
            if j in processed_indices:
                continue

            # Only merge same types
            if d1.type != d2.type:
                continue

            # Check Overlap
            iou = calculate_iou(d1.bbox, d2.bbox)

            # Also check center-to-center distance for small defects
            # (corner defects might not overlap much but be at same location)
            cx1 = (d1.bbox[0] + d1.bbox[2]) / 2
            cy1 = (d1.bbox[1] + d1.bbox[3]) / 2
            cx2 = (d2.bbox[0] + d2.bbox[2]) / 2
            cy2 = (d2.bbox[1] + d2.bbox[3]) / 2
            dist = ((cx1 - cx2) ** 2 + (cy1 - cy2) ** 2) ** 0.5

            # Get average box size
            w1 = d1.bbox[2] - d1.bbox[0]
            h1 = d1.bbox[3] - d1.bbox[1]
            w2 = d2.bbox[2] - d2.bbox[0]
            h2 = d2.bbox[3] - d2.bbox[1]
            avg_size = (w1 + h1 + w2 + h2) / 4

            # Merge if:
            # 1. High IoU (>0.2), OR
            # 2. Very close proximity for small defects.  Keep this tighter
            #    than a full box size so adjacent spine ticks do not collapse.
            should_merge = False
            if iou > 0.2:
                should_merge = True
            elif (
                dist < avg_size * 0.5 and avg_size < 150
            ):
                should_merge = True

            if should_merge:
                cluster.append(d2)
                processed_indices.add(j)

        # Select best from cluster (highest confidence)
        final_defects.append(cluster[0])

    merge_stats = {
        "total_before_merge": len(all_defects),
        "total_after_merge": len(final_defects),
        "duplicates_removed": len(all_defects) - len(final_defects),
        "merge_ratio_pct": (
            round((1 - len(final_defects) / len(all_defects)) * 100, 1)
            if all_defects
            else 0
        ),
    }

    return final_defects, merge_stats


# ---------------------------------------------------------------------------
# Single-defect VLM refinement
# ---------------------------------------------------------------------------

async def refine_single_defect(
    image_path: str,
    defect: Defect,
    backend,
) -> Defect:
    """
    Run a cheap refinement pass on a single defect using a small crop.

    *backend* is the VisionBackend instance to use for analysis (typically
    the first available Ollama backend).
    """
    try:
        # 1. Load Image
        img = load_image(Path(image_path))

        # 2. Crop with context
        # Convert VIRTUAL_CANVAS_SIZE bbox to Image pixels
        w, h = img.size
        x1 = int((defect.bbox[0] / VIRTUAL_CANVAS_SIZE) * w)
        y1 = int((defect.bbox[1] / VIRTUAL_CANVAS_SIZE) * h)
        x2 = int((defect.bbox[2] / VIRTUAL_CANVAS_SIZE) * w)
        y2 = int((defect.bbox[3] / VIRTUAL_CANVAS_SIZE) * h)

        # Add padding (e.g. 20%)
        pad_x = int((x2 - x1) * 0.2)
        pad_y = int((y2 - y1) * 0.2)

        cx1 = max(0, x1 - pad_x)
        cy1 = max(0, y1 - pad_y)
        cx2 = min(w, x2 + pad_x)
        cy2 = min(h, y2 + pad_y)

        # Ignore tiny crops
        if (cx2 - cx1) < 10 or (cy2 - cy1) < 10:
            return defect

        crop = img.crop((cx1, cy1, cx2, cy2))

        # Save temp crop
        output_dir = Path(image_path).parent / ".crops_refine"
        output_dir.mkdir(parents=True, exist_ok=True)
        crop_path = output_dir / f"refine_{defect.id}.jpg"
        crop.save(crop_path, quality=90)

        # 3. Analyze
        if backend is None:
            return defect

        res = await backend.analyze(str(crop_path), role="refiner")

        # cleanup
        try:
            os.remove(crop_path)
        except Exception:
            pass

        if res and res.defects:
            # Update defect
            new_d = res.defects[0]
            defect.type = new_d.type
            defect.confidence = new_d.confidence
            defect.description = f"{defect.description} (Refined: {new_d.type})"

    except Exception as e:
        logger.warning(f"Refinement failed for defect {defect.id}: {e}")

    return defect
