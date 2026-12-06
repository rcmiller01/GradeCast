"""
Evidence Packet Builder for the premium pipeline.

Builds structured evidence packets from a detection + its mask:
  1. overlay_image:   Original crop with colored mask contour overlay
  2. masked_crop:     Tight bbox region with non-mask area grayed out
  3. numeric_features: Dict of computed metrics for VLM prompt enrichment

These packets replace the raw ROI crops currently sent to the VLM,
giving it structured evidence instead of raw pixels.
"""

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import numpy as np
from PIL import Image

logger = logging.getLogger(__name__)

# Defect type -> overlay color (R, G, B, A)
DEFECT_COLORS = {
    # Original 8 classes
    "spine_stress":     (255, 80, 80, 128),       # Red
    "corner_wear":      (255, 160, 0, 128),       # Orange
    "crease_bend":      (255, 80, 80, 128),       # Red
    "tear_chip":        (220, 20, 60, 128),       # Crimson
    "stain":            (0, 120, 255, 128),       # Blue
    "foxing":           (0, 120, 255, 128),       # Blue
    "surface_wear":     (128, 128, 255, 128),     # Light blue
    "writing_marking":  (180, 0, 180, 128),       # Purple
    # Expanded 8 classes (16-class taxonomy)
    "tape":             (255, 215, 0, 128),       # Gold
    "spine_issue":      (178, 34, 34, 128),       # Firebrick
    "staple_detached":  (255, 140, 0, 128),       # Dark orange
    "detached_cover":   (139, 0, 0, 128),         # Dark red
    "missing_piece":    (148, 0, 211, 128),       # Dark violet
    "water_damage":     (0, 191, 255, 128),       # Deep sky blue
    "color_fading":     (255, 182, 193, 128),     # Light pink
    "staple_issue":     (210, 105, 30, 128),      # Chocolate
}

GRAY_FILL = (128, 128, 128)  # Gray for non-mask regions in masked_crop


@dataclass
class EvidencePacket:
    """Complete evidence packet for one detection."""
    overlay_image: Image.Image          # Crop with colored mask overlay
    masked_crop: Image.Image            # Tight crop, non-mask grayed out
    numeric_features: Dict[str, Any]    # Structured features for VLM
    defect_type: str
    confidence: float
    mask_quality_score: float


def _decode_rle(mask_rle: str, h: int, w: int) -> Optional[np.ndarray]:
    """Decode COCO RLE to (H, W) uint8 binary mask."""
    try:
        rle = json.loads(mask_rle) if isinstance(mask_rle, str) else mask_rle
        rle_h, rle_w = rle["size"]
        counts = rle["counts"]

        flat = np.zeros(rle_h * rle_w, dtype=np.uint8)
        pos = 0
        val = 0
        for c in counts:
            flat[pos:pos + c] = val
            pos += c
            val = 1 - val

        mask_full = flat.reshape((rle_h, rle_w), order="F")

        # Resize to crop dimensions if needed
        if (rle_h, rle_w) != (h, w):
            mask_img = Image.fromarray(mask_full * 255)
            mask_img = mask_img.resize((w, h), Image.NEAREST)
            return (np.array(mask_img) > 127).astype(np.uint8)

        return mask_full
    except Exception as e:
        logger.debug("RLE decode failed: %s", e)
        return None


def build_overlay_image(
    crop: Image.Image,
    mask: Optional[np.ndarray],
    defect_type: str,
) -> Image.Image:
    """Create crop image with semi-transparent colored mask overlay.

    Args:
        crop: Original ROI crop (RGB)
        mask: (H, W) binary mask, or None (returns crop unchanged)
        defect_type: For color selection

    Returns:
        RGB image with overlay
    """
    if mask is None:
        return crop.copy()

    color = DEFECT_COLORS.get(defect_type, (255, 255, 0, 128))

    # Create RGBA overlay where mask is positive
    mask_rgba = np.zeros((*mask.shape, 4), dtype=np.uint8)
    mask_rgba[mask > 0] = color
    overlay = Image.fromarray(mask_rgba, "RGBA")

    # Composite onto crop
    result = crop.convert("RGBA")
    result = Image.alpha_composite(result, overlay)
    return result.convert("RGB")


def build_masked_crop(
    crop: Image.Image,
    mask: Optional[np.ndarray],
    bbox_in_crop: List[float],
) -> Image.Image:
    """Create tight crop with non-mask area grayed out.

    Extracts the bounding box region of the mask, grays out everything
    outside the mask boundary. Draws attention to the actual defect.

    Args:
        crop: Original ROI crop
        mask: (H, W) binary mask, or None (returns bbox region unchanged)
        bbox_in_crop: [x, y, w, h] of the M2F detection within the crop

    Returns:
        Tight crop image (RGB)
    """
    x, y, w, h = [int(v) for v in bbox_in_crop]
    cw, ch = crop.size

    # Clamp to crop bounds
    x1 = max(0, x)
    y1 = max(0, y)
    x2 = min(cw, x + w)
    y2 = min(ch, y + h)

    if x2 <= x1 or y2 <= y1:
        return crop  # Degenerate bbox, return full crop

    tight = crop.crop((x1, y1, x2, y2))

    if mask is None:
        return tight

    # Extract corresponding mask region
    mask_region = mask[y1:y2, x1:x2]
    if mask_region.shape != (y2 - y1, x2 - x1):
        return tight

    # Gray out non-mask pixels
    arr = np.array(tight)
    arr[mask_region == 0] = GRAY_FILL
    return Image.fromarray(arr)


def build_numeric_features(
    defect_type: str,
    confidence: float,
    mask_quality_score: float,
    area_pct: float,
    fill_ratio: float,
    num_components: int,
    proximity_zones: List[str],
    bbox_in_original: List[float],
    img_w: int,
    img_h: int,
) -> Dict[str, Any]:
    """Build structured numeric features dict for VLM prompt enrichment.

    This replaces the simple text-based location/size descriptions
    currently used in premium_vlm.py assess_defect().
    """
    cx = (bbox_in_original[0] + bbox_in_original[2] / 2) / max(img_w, 1)
    cy = (bbox_in_original[1] + bbox_in_original[3] / 2) / max(img_h, 1)

    return {
        "defect_type": defect_type,
        "yolo_confidence": round(confidence, 3),
        "mask_quality_score": round(mask_quality_score, 3),
        "mask_area_pct": round(area_pct, 3),
        "mask_fill_ratio": round(fill_ratio, 3),
        "mask_contiguity": (
            "single" if num_components <= 1
            else f"{num_components}_fragments"
        ),
        "proximity_zones": proximity_zones,
        "normalized_center": [round(cx, 3), round(cy, 3)],
        "defect_size_pct": round(
            (bbox_in_original[2] * bbox_in_original[3])
            / max(img_w * img_h, 1) * 100,
            3,
        ),
    }


def build_evidence_packet(
    crop: Image.Image,
    mask_rle: Optional[str],
    bbox_in_crop: List[float],
    defect_type: str,
    confidence: float,
    mask_quality_score: float,
    mask_quality_area_pct: float,
    mask_quality_fill_ratio: float,
    mask_quality_num_components: int,
    proximity_zones: List[str],
    bbox_in_original: List[float],
    img_w: int,
    img_h: int,
) -> EvidencePacket:
    """Build a complete evidence packet for one detection.

    This is the main entry point called from premium_pipeline.py.
    """
    crop_w, crop_h = crop.size

    # Decode mask
    mask = None
    if mask_rle is not None:
        mask = _decode_rle(mask_rle, crop_h, crop_w)

    overlay = build_overlay_image(crop, mask, defect_type)
    masked = build_masked_crop(crop, mask, bbox_in_crop)
    features = build_numeric_features(
        defect_type=defect_type,
        confidence=confidence,
        mask_quality_score=mask_quality_score,
        area_pct=mask_quality_area_pct,
        fill_ratio=mask_quality_fill_ratio,
        num_components=mask_quality_num_components,
        proximity_zones=proximity_zones,
        bbox_in_original=bbox_in_original,
        img_w=img_w,
        img_h=img_h,
    )

    return EvidencePacket(
        overlay_image=overlay,
        masked_crop=masked,
        numeric_features=features,
        defect_type=defect_type,
        confidence=confidence,
        mask_quality_score=mask_quality_score,
    )
