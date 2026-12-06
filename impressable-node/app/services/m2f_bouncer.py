"""
Mask2Former Bouncer — Stage 2 defect confirmation/rejection.

For each YOLO proposal, extracts an ROI crop, runs Mask2Former instance
segmentation, and decides keep/reject/boost based on mask quality and
defect criticality.  The M2F model inference itself lives in
``mask2former_refiner.py``; this module contains only the decision logic.
"""

import logging
from typing import List

from app.core.bbox import VIRTUAL_CANVAS_SIZE
from app.models.analysis import Defect

logger = logging.getLogger(__name__)

# Critical classes that get override protection (kept even when M2F rejects)
CRITICAL_CLASSES = {
    "spine_stress", "corner_wear", "tear_chip",
    "spine_issue", "detached_cover", "missing_piece", "tape",
}
CRITICAL_CONF_OVERRIDE = 0.45   # Min YOLO conf to bypass M2F rejection
M2F_CONF_THRESHOLD = 0.15       # Low threshold — let M2F decide
M2F_QUALITY_THRESHOLD = 0.35    # Mask quality bouncer gate
M2F_CONTEXT_RATIO = 0.3         # Padding around bbox for crop


async def refine_with_mask2former(
    image_path: str,
    defects: List[Defect],
) -> tuple[List[Defect], bool, dict]:
    """
    Mask2Former Stage 2 bouncer: confirm/reject YOLO proposals.

    For each YOLO detection, extract an ROI crop and run Mask2Former
    instance segmentation. Detections confirmed by M2F get a confidence
    boost; those rejected (no mask or low-quality mask) are dropped
    unless they're high-confidence critical-class detections.

    Returns:
        (refined_defects, m2f_was_used, bouncer_stats) tuple
    """
    # Lazy-load the M2F refiner singleton
    try:
        from app.services.mask2former_refiner import mask2former_refiner
    except ImportError:
        logger.info("[M2F] mask2former_refiner not importable — passthrough")
        return defects, False, {}

    if not mask2former_refiner.is_available:
        logger.info("[M2F] Model not available — passthrough")
        return defects, False, {}

    if not defects:
        return defects, False, {}

    # Open image for cropping
    try:
        from PIL import Image
        img = Image.open(image_path)
        img_w, img_h = img.size
    except Exception as e:
        logger.warning(f"[M2F] Cannot open image: {e} — passthrough")
        return defects, False, {}

    # Import ROI extractor and mask quality scorer
    from app.services.premium_pipeline import ROIExtractor
    from app.services.mask_quality import compute_mask_quality

    refined: List[Defect] = []
    stats = {
        "total": len(defects), "confirmed": 0, "rejected": 0,
        "override": 0, "m2f_empty": 0, "errors": 0,
    }

    for defect in defects:
        try:
            # Convert bbox from virtual canvas [x1,y1,x2,y2] (0-1000)
            # to pixel [x,y,w,h] (COCO format) for ROI extraction
            vx1, vy1, vx2, vy2 = defect.bbox
            px = (vx1 / VIRTUAL_CANVAS_SIZE) * img_w
            py = (vy1 / VIRTUAL_CANVAS_SIZE) * img_h
            pw = ((vx2 - vx1) / VIRTUAL_CANVAS_SIZE) * img_w
            ph = ((vy2 - vy1) / VIRTUAL_CANVAS_SIZE) * img_h
            pixel_bbox = [px, py, pw, ph]

            # Extract ROI crop with context padding
            crop, _adj_bbox = ROIExtractor.extract_roi_crop(
                img, pixel_bbox, context_ratio=M2F_CONTEXT_RATIO
            )
            crop_w, crop_h = crop.size

            # Run Mask2Former on the crop
            m2f_results = mask2former_refiner.refine_crop(
                crop, defect.type, confidence_threshold=M2F_CONF_THRESHOLD
            )

            is_critical = defect.type in CRITICAL_CLASSES
            yolo_conf = defect.confidence

            if m2f_results:
                # Pick the best result (highest confidence)
                best = max(m2f_results, key=lambda r: r.confidence)

                # Check mask quality
                quality = compute_mask_quality(
                    best.mask_rle, crop_h, crop_w,
                    threshold=M2F_QUALITY_THRESHOLD
                )

                if quality.passes_threshold:
                    # M2F confirms — boost confidence and keep
                    defect.confidence = (yolo_conf + best.confidence) / 2
                    defect.source = "yolo+m2f"
                    refined.append(defect)
                    stats["confirmed"] += 1
                elif is_critical and yolo_conf >= CRITICAL_CONF_OVERRIDE:
                    # Low mask quality but critical high-conf — override keep
                    defect.source = "yolo+m2f_override"
                    refined.append(defect)
                    stats["override"] += 1
                else:
                    # Low mask quality, not critical — reject
                    stats["rejected"] += 1
                    logger.debug(
                        f"[M2F] Rejected {defect.type} (conf={yolo_conf:.2f}, "
                        f"mask_q={quality.composite_score:.2f})"
                    )
            else:
                # M2F found nothing in the crop
                stats["m2f_empty"] += 1
                if is_critical and yolo_conf >= CRITICAL_CONF_OVERRIDE:
                    # Critical override — keep YOLO detection
                    defect.source = "yolo+m2f_override"
                    refined.append(defect)
                    stats["override"] += 1
                elif yolo_conf >= 0.60:
                    # High-confidence YOLO, keep even without M2F confirmation
                    defect.source = "yolo_only"
                    refined.append(defect)
                else:
                    # Low-confidence, M2F didn't see it — drop
                    stats["rejected"] += 1
                    logger.debug(
                        f"[M2F] Dropped {defect.type} (conf={yolo_conf:.2f}, "
                        f"m2f=no_detection)"
                    )

        except Exception as e:
            # On per-defect error, keep the YOLO detection
            logger.warning(f"[M2F] Error refining {defect.id}: {e}")
            defect.source = "yolo_only"
            refined.append(defect)
            stats["errors"] += 1

    logger.info(
        f"[M2F] Bouncer stats: {stats['total']} in → "
        f"{len(refined)} out "
        f"(confirmed={stats['confirmed']}, override={stats['override']}, "
        f"rejected={stats['rejected']}, m2f_empty={stats['m2f_empty']}, "
        f"errors={stats['errors']})"
    )

    return refined, True, stats
