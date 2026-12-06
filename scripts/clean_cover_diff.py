#!/usr/bin/env python3
"""
Clean Cover Diff Pipeline — Proof of Concept.

Compares a user's comic scan against a clean reference cover to detect:
  1. Color-breaking folds/creases (appear as color shift lines)
  2. Soiling/sun fading (gradual color shift from reference)
  3. Stains (localized color deviations)
  4. Stamps/writing not in the original (new marks vs clean)
  5. Missing pieces/chips (transparent or white where art should be)

Approach:
  1. Align the scan to the clean reference using feature matching (ORB/SIFT)
  2. Compute perceptual color difference (CIEDE2000 in CIELAB space)
  3. Also compute structural similarity (SSIM) for texture changes
  4. Threshold and cluster the diff into defect regions
  5. Classify regions by pattern (line=crease, gradient=fading, blob=stain, etc.)
  6. Output bounding boxes compatible with V3 annotation format

Usage:
    python scripts/clean_cover_diff.py \
        --scan data/v3_test_20/8276681.jpg \
        --clean data/clean_covers/action_comics_304_clean.jpg \
        --output comparison_results/diff_action304.json \
        --save-images

    # With existing V3 annotations (merge mode):
    python scripts/clean_cover_diff.py \
        --scan data/v3_test_20/8276681.jpg \
        --clean data/clean_covers/action_comics_304_clean.jpg \
        --v3-annotations comparison_results/vlm_v3_test20.json \
        --output comparison_results/diff_action304_merged.json \
        --save-images
"""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Optional

import cv2
import numpy as np
from PIL import Image


# ── Image Alignment ──────────────────────────────────────────────

def align_images(scan: np.ndarray, clean: np.ndarray,
                 max_features: int = 5000,
                 match_ratio: float = 0.75) -> tuple:
    """Align scan to clean reference using feature matching + homography.

    Returns (aligned_scan, aligned_clean, homography_matrix, match_count).
    Both output images are the same size (clean reference dimensions).
    """
    # Convert to grayscale for feature detection
    scan_gray = cv2.cvtColor(scan, cv2.COLOR_BGR2GRAY)
    clean_gray = cv2.cvtColor(clean, cv2.COLOR_BGR2GRAY)

    # Resize scan to roughly match clean dimensions for better feature matching
    h_clean, w_clean = clean.shape[:2]
    h_scan, w_scan = scan.shape[:2]

    # Use ORB (fast, free) with many features
    orb = cv2.ORB_create(nfeatures=max_features, scaleFactor=1.2, nlevels=12)

    kp1, des1 = orb.detectAndCompute(scan_gray, None)
    kp2, des2 = orb.detectAndCompute(clean_gray, None)

    if des1 is None or des2 is None or len(kp1) < 10 or len(kp2) < 10:
        print("    [align] Not enough features, falling back to simple resize")
        aligned = cv2.resize(scan, (w_clean, h_clean), interpolation=cv2.INTER_LANCZOS4)
        return aligned, clean, None, 0

    # BFMatcher with Hamming distance for ORB
    bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=False)
    matches = bf.knnMatch(des1, des2, k=2)

    # Apply ratio test (Lowe's)
    good_matches = []
    for m_pair in matches:
        if len(m_pair) == 2:
            m, n = m_pair
            if m.distance < match_ratio * n.distance:
                good_matches.append(m)

    print(f"    [align] Features: scan={len(kp1)}, clean={len(kp2)}, "
          f"good matches={len(good_matches)}")

    if len(good_matches) < 10:
        print("    [align] Too few matches, falling back to simple resize")
        aligned = cv2.resize(scan, (w_clean, h_clean), interpolation=cv2.INTER_LANCZOS4)
        return aligned, clean, None, len(good_matches)

    # Extract matched keypoint coordinates
    src_pts = np.float32([kp1[m.queryIdx].pt for m in good_matches]).reshape(-1, 1, 2)
    dst_pts = np.float32([kp2[m.trainIdx].pt for m in good_matches]).reshape(-1, 1, 2)

    # Find homography
    H, mask = cv2.findHomography(src_pts, dst_pts, cv2.RANSAC, 5.0)
    inliers = int(mask.sum()) if mask is not None else 0
    print(f"    [align] Homography inliers: {inliers}/{len(good_matches)}")

    if H is None or inliers < 8:
        print("    [align] Homography failed, falling back to simple resize")
        aligned = cv2.resize(scan, (w_clean, h_clean), interpolation=cv2.INTER_LANCZOS4)
        return aligned, clean, None, inliers

    # Warp scan to match clean reference
    aligned = cv2.warpPerspective(scan, H, (w_clean, h_clean),
                                   flags=cv2.INTER_LANCZOS4,
                                   borderMode=cv2.BORDER_REFLECT_101)

    return aligned, clean, H, inliers


# ── Toning Normalization ──────────────────────────────────────────

def normalize_toning(scan_lab: np.ndarray, clean_lab: np.ndarray,
                     block_size: int = 64) -> np.ndarray:
    """Normalize the scan's color to account for global aging/toning.

    Computes a local color shift map between scan and clean reference,
    smooths it to get the "toning field", then subtracts it from the scan.
    This leaves only LOCALIZED deviations (defects) while removing the
    global yellowing/darkening that affects the entire cover uniformly.

    Args:
        scan_lab: Scan image in CIELAB float32
        clean_lab: Clean reference in CIELAB float32
        block_size: Size of local averaging blocks for toning field

    Returns:
        Toning-normalized scan in CIELAB float32 (shifted to match clean)
    """
    h, w = scan_lab.shape[:2]

    # Compute per-channel shift (scan - clean)
    shift = scan_lab - clean_lab

    # Heavily smooth the shift to get the "toning field"
    # This captures the smooth, gradual aging/fading but NOT sharp localized defects
    kernel_size = block_size * 2 + 1  # must be odd
    toning_field = cv2.GaussianBlur(shift, (kernel_size, kernel_size), block_size / 2)

    # Subtract the toning field from the scan to normalize it
    # After this, the scan should match the clean ref except at defect locations
    normalized = scan_lab - toning_field

    return normalized


# ── Color Difference (CIEDE2000 approximation) ───────────────────

def compute_color_diff(img1: np.ndarray, img2: np.ndarray,
                       normalize_for_toning: bool = True,
                       toning_block_size: int = 64) -> tuple:
    """Compute perceptual color difference between two aligned images.

    Uses CIELAB color space with a simplified Delta E formula.
    If normalize_for_toning is True, first removes the global toning shift
    so only localized defects show up as differences.

    Returns (diff_map, toning_field_magnitude).
    diff_map: single-channel float32 where higher = more difference.
    toning_mag: single-channel float32 showing the magnitude of toning removed.
    """
    # Convert BGR to LAB
    lab1 = cv2.cvtColor(img1, cv2.COLOR_BGR2LAB).astype(np.float32)
    lab2 = cv2.cvtColor(img2, cv2.COLOR_BGR2LAB).astype(np.float32)

    toning_mag = None
    if normalize_for_toning:
        # Normalize scan (img1) to remove toning relative to clean (img2)
        lab1_norm = normalize_toning(lab1, lab2, block_size=toning_block_size)

        # Compute toning field magnitude for reporting
        toning_shift = lab1 - lab1_norm
        toning_mag = np.sqrt(np.sum(toning_shift ** 2, axis=2))

        lab1 = lab1_norm

    # Delta E (CIE76)
    diff = np.sqrt(np.sum((lab1 - lab2) ** 2, axis=2))

    return diff, toning_mag


def compute_ssim_diff(img1: np.ndarray, img2: np.ndarray,
                      win_size: int = 11) -> np.ndarray:
    """Compute local SSIM map between two aligned images.

    Returns a single-channel float32 image where lower values = more structural
    difference (inverted so higher = more different, matching color_diff convention).
    """
    gray1 = cv2.cvtColor(img1, cv2.COLOR_BGR2GRAY).astype(np.float64)
    gray2 = cv2.cvtColor(img2, cv2.COLOR_BGR2GRAY).astype(np.float64)

    C1 = (0.01 * 255) ** 2
    C2 = (0.03 * 255) ** 2

    mu1 = cv2.GaussianBlur(gray1, (win_size, win_size), 1.5)
    mu2 = cv2.GaussianBlur(gray2, (win_size, win_size), 1.5)

    mu1_sq = mu1 ** 2
    mu2_sq = mu2 ** 2
    mu1_mu2 = mu1 * mu2

    sigma1_sq = cv2.GaussianBlur(gray1 ** 2, (win_size, win_size), 1.5) - mu1_sq
    sigma2_sq = cv2.GaussianBlur(gray2 ** 2, (win_size, win_size), 1.5) - mu2_sq
    sigma12 = cv2.GaussianBlur(gray1 * gray2, (win_size, win_size), 1.5) - mu1_mu2

    ssim_map = ((2 * mu1_mu2 + C1) * (2 * sigma12 + C2)) / \
               ((mu1_sq + mu2_sq + C1) * (sigma1_sq + sigma2_sq + C2))

    # Invert: 1 = identical, 0 = totally different -> flip so higher = more diff
    diff_map = (1.0 - ssim_map).astype(np.float32)
    diff_map = np.clip(diff_map, 0, 1)

    return diff_map


# ── Diff Thresholding and Region Extraction ──────────────────────

def extract_diff_regions(color_diff: np.ndarray,
                         ssim_diff: np.ndarray,
                         color_threshold: float = 25.0,
                         ssim_threshold: float = 0.15,
                         min_area: int = 100,
                         merge_distance: int = 15,
                         adaptive_sigma: float = 2.0) -> list:
    """Extract defect regions from the diff maps.

    Uses ADAPTIVE thresholding: a pixel is flagged if its diff exceeds
    the LOCAL mean + adaptive_sigma * LOCAL std_dev. This handles cases
    where the global diff is high (different scans, aging) but localized
    defects stand out relative to their neighborhood.

    Also applies the fixed threshold as a floor — regions must exceed BOTH
    the adaptive threshold AND have absolute Delta E > color_threshold/2.

    Args:
        color_threshold: Absolute Delta E floor (regions below this are always ignored)
        ssim_threshold: SSIM diff threshold
        min_area: Minimum pixel area for a region to be kept
        merge_distance: Dilate to merge nearby regions
        adaptive_sigma: Number of std devs above local mean to flag

    Returns list of region dicts with bbox, area, mean_diff, type hints.
    """
    h, w = color_diff.shape

    # Adaptive threshold on color diff:
    # Flag pixels that are significantly above their local neighborhood
    local_mean = cv2.GaussianBlur(color_diff, (65, 65), 20)
    local_sq_mean = cv2.GaussianBlur(color_diff ** 2, (65, 65), 20)
    local_std = np.sqrt(np.maximum(local_sq_mean - local_mean ** 2, 0) + 1e-6)

    adaptive_thresh = local_mean + adaptive_sigma * local_std
    color_mask_adaptive = (color_diff > adaptive_thresh).astype(np.uint8) * 255

    # Also require absolute minimum (avoid flagging noise in uniformly-matched areas)
    abs_floor = max(color_threshold * 0.5, 10.0)
    color_mask_abs = (color_diff > abs_floor).astype(np.uint8) * 255

    # Intersection: must exceed BOTH adaptive and absolute floor
    color_mask = cv2.bitwise_and(color_mask_adaptive, color_mask_abs)

    # SSIM mask — only use if SSIM is below noise floor
    # At low reference resolution, SSIM is dominated by JPEG artifacts
    ssim_mean = float(ssim_diff.mean())
    if ssim_mean < 0.15:
        # SSIM is clean enough to be useful
        ssim_mask = (ssim_diff > ssim_threshold).astype(np.uint8) * 255
        combined = cv2.bitwise_or(color_mask, ssim_mask)
        ssim_used = True
    else:
        # SSIM too noisy (low-res reference) — rely on color diff only
        combined = color_mask
        ssim_mask = np.zeros_like(color_mask)
        ssim_used = False

    print(f"    [regions] Adaptive: local_mean={float(local_mean.mean()):.1f}, "
          f"local_std={float(local_std.mean()):.1f}, "
          f"color_px={int(color_mask.sum()/255)}, "
          f"ssim_px={int(ssim_mask.sum()/255)} ({'used' if ssim_used else 'SKIPPED (noisy)'}), "
          f"total={int(combined.sum()/255)}")

    # Morphological cleanup: close small gaps, then open to remove noise
    kernel_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    kernel_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    combined = cv2.morphologyEx(combined, cv2.MORPH_CLOSE, kernel_close)
    combined = cv2.morphologyEx(combined, cv2.MORPH_OPEN, kernel_open)

    # Dilate to merge nearby regions
    if merge_distance > 0:
        kernel_merge = cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                                  (merge_distance, merge_distance))
        merged = cv2.dilate(combined, kernel_merge)
    else:
        merged = combined

    # Find connected components
    num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(
        merged, connectivity=8
    )

    regions = []
    for i in range(1, num_labels):  # skip background (label 0)
        x1 = stats[i, cv2.CC_STAT_LEFT]
        y1 = stats[i, cv2.CC_STAT_TOP]
        bw = stats[i, cv2.CC_STAT_WIDTH]
        bh = stats[i, cv2.CC_STAT_HEIGHT]
        area = stats[i, cv2.CC_STAT_AREA]

        if area < min_area:
            continue

        x2 = x1 + bw
        y2 = y1 + bh

        # Compute mean diff values within the original (non-dilated) mask
        region_color = color_diff[y1:y2, x1:x2]
        region_ssim = ssim_diff[y1:y2, x1:x2]
        region_mask = combined[y1:y2, x1:x2]

        mask_pixels = region_mask > 0
        if mask_pixels.sum() == 0:
            continue

        mean_color_diff = float(region_color[mask_pixels].mean())
        mean_ssim_diff = float(region_ssim[mask_pixels].mean())
        max_color_diff = float(region_color[mask_pixels].max())

        # Classify region type by shape
        aspect_ratio = bw / max(bh, 1)
        compactness = area / max(bw * bh, 1)
        region_type = classify_region_type(
            aspect_ratio, compactness, area, bw, bh,
            mean_color_diff, x1, y1, x2, y2, w, h
        )

        regions.append({
            "bbox": [int(x1), int(y1), int(x2), int(y2)],
            "area": int(area),
            "mean_color_diff": round(mean_color_diff, 1),
            "max_color_diff": round(max_color_diff, 1),
            "mean_ssim_diff": round(mean_ssim_diff, 3),
            "aspect_ratio": round(aspect_ratio, 2),
            "compactness": round(compactness, 2),
            "region_type": region_type,
        })

    # Sort by area descending (largest regions first)
    regions.sort(key=lambda r: -r["area"])
    return regions


def classify_region_type(aspect_ratio, compactness, area, bw, bh,
                          mean_diff, x1, y1, x2, y2, img_w, img_h) -> str:
    """Classify a diff region into a likely defect type.

    Returns one of: corner_wear, edge_wear, spine_tick, crease_bend,
                     stain, surface_wear, writing_marking

    Classification priority:
    1. Corner proximity (corners are the most geometrically specific)
    2. Edge/spine proximity (any region touching an edge is structural)
    3. Shape-based: elongated=crease, large+moderate=soiling
    4. Interior regions: default to stain/surface_wear (NOT writing_marking)
    5. writing_marking only for very specific isolated interior blobs
    """
    # Edge and corner proximity checks
    edge_margin = int(img_w * 0.08)  # 8% margin for edges
    corner_margin = int(img_w * 0.12)  # 12% margin for corners

    at_left = x1 < edge_margin
    at_right = x2 > img_w - edge_margin
    at_top = y1 < edge_margin
    at_bottom = y2 > img_h - edge_margin

    # --- 1. CORNER CHECK (highest priority) ---
    # Regions in corner zones are almost always corner_wear on damaged books
    in_corner_tl = x1 < corner_margin and y1 < corner_margin
    in_corner_tr = x2 > img_w - corner_margin and y1 < corner_margin
    in_corner_bl = x1 < corner_margin and y2 > img_h - corner_margin
    in_corner_br = x2 > img_w - corner_margin and y2 > img_h - corner_margin

    if in_corner_tl or in_corner_tr or in_corner_bl or in_corner_br:
        return "corner_wear"

    # --- 2. EDGE/SPINE CHECK ---
    # Any region touching an edge is structural damage, regardless of shape
    if at_left:
        # Left edge = spine area
        if bh > bw * 1.5:
            return "spine_tick"  # vertical along spine
        return "edge_wear"  # general spine edge damage

    if at_right or at_top or at_bottom:
        return "edge_wear"

    # --- 3. SHAPE-BASED CLASSIFICATION (interior regions) ---

    # Very elongated + thin = likely a crease/fold
    if (aspect_ratio > 4.0 or aspect_ratio < 0.25) and compactness < 0.3:
        return "crease_bend"

    # Moderately elongated = crease
    if aspect_ratio > 3.0 or aspect_ratio < 0.33:
        return "crease_bend"

    # --- 4. SIZE + INTENSITY BASED ---

    # Large area with any diff level = soiling/fading/stain
    if area > img_w * img_h * 0.01:
        return "stain"

    # Medium area = surface wear or stain
    if area > img_w * img_h * 0.003:
        if mean_diff > 80:
            return "stain"  # high contrast interior blob = stain/discoloration
        return "surface_wear"

    # --- 5. SMALL INTERIOR BLOBS ---
    # Small, compact, high-contrast blobs in the interior COULD be
    # writing/stamps, but more often they're localized damage on comics.
    # Only classify as writing_marking if very high contrast AND very compact.
    if compactness > 0.7 and mean_diff > 100 and area < img_w * img_h * 0.002:
        return "writing_marking"

    # Default for small interior regions: surface_wear
    # (NOT writing_marking — that's rare and should be explicitly detected)
    return "surface_wear"


# ── Merge blob-based classes ──────────────────────────────────────

# Classes graded per-instance — keep every detection separate
INSTANCE_CLASSES = {"spine_tick", "corner_wear", "crease_bend", "spine_stress"}

# Classes merged into coverage blobs — graded by area, not count
# stain/surface_wear: merge by proximity (nearby regions -> one zone)
# edge_wear: merge per edge zone (top/bottom/right/spine -> one blob each)
# writing_marking: dropped from diff entirely (too many FPs on artwork;
#   real writing is low-contrast pencil that falls below DE 65 threshold
#   and is better detected by the VLM)
BLOB_CLASSES = {"stain", "surface_wear", "edge_wear", "writing_marking"}


def _union_find_merge(regions: list, max_gap: float) -> list:
    """Merge a list of regions using union-find by bbox proximity.

    Returns list of merged region groups (each group is a list of members).
    """
    n = len(regions)
    if n <= 1:
        return [regions] if regions else []

    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[ri] = rj

    def bbox_gap(a, b):
        ax1, ay1, ax2, ay2 = a["bbox"]
        bx1, by1, bx2, by2 = b["bbox"]
        dx = max(0, max(ax1 - bx2, bx1 - ax2))
        dy = max(0, max(ay1 - by2, by1 - ay2))
        return (dx ** 2 + dy ** 2) ** 0.5

    for i in range(n):
        for j in range(i + 1, n):
            if bbox_gap(regions[i], regions[j]) <= max_gap:
                union(i, j)

    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(regions[i])
    return list(groups.values())


def _merge_group(members: list, label: str) -> dict:
    """Merge a group of regions into one blob with union bbox and weighted stats."""
    x1 = min(r["bbox"][0] for r in members)
    y1 = min(r["bbox"][1] for r in members)
    x2 = max(r["bbox"][2] for r in members)
    y2 = max(r["bbox"][3] for r in members)

    total_area = sum(r["area"] for r in members)
    w_mean_color = sum(r["mean_color_diff"] * r["area"] for r in members) / total_area
    w_max_color = max(r["max_color_diff"] for r in members)
    w_mean_ssim = sum(r["mean_ssim_diff"] * r["area"] for r in members) / total_area
    w_severity = max(r["severity"] for r in members)
    w_confidence = max(r["confidence"] for r in members)

    bw = x2 - x1
    bh = y2 - y1

    return {
        "bbox": [int(x1), int(y1), int(x2), int(y2)],
        "area": int(total_area),
        "mean_color_diff": round(w_mean_color, 1),
        "max_color_diff": round(w_max_color, 1),
        "mean_ssim_diff": round(w_mean_ssim, 3),
        "aspect_ratio": round(bw / max(bh, 1), 2),
        "compactness": round(total_area / max(bw * bh, 1), 2),
        "region_type": label,
        "severity": w_severity,
        "confidence": w_confidence,
        "source": "clean_diff",
        "merged_from": len(members),
    }


def _classify_edge_zone(bbox: list, img_w: int, img_h: int) -> str:
    """Assign an edge_wear region to a zone: top, bottom, right, or spine."""
    x1, y1, x2, y2 = bbox
    cx = (x1 + x2) / 2
    cy = (y1 + y2) / 2
    margin = img_w * 0.15

    # Left edge -> spine
    if cx < margin:
        return "spine"
    # Top edge
    if cy < img_h * 0.15:
        return "top"
    # Bottom edge
    if cy > img_h * 0.85:
        return "bottom"
    # Right edge
    return "right"


def merge_blob_classes(regions: list, img_w: int, img_h: int,
                       proximity_frac: float = 0.12) -> list:
    """Merge blob-based classes into larger zones.

    - stain/surface_wear: proximity-merged into coverage blobs
    - edge_wear: merged per edge zone (top/bottom/right/spine)
    - writing_marking: DROPPED (diff FPs on artwork; VLM handles real writing)
    - instance classes (spine_tick, corner_wear, crease_bend): untouched

    Args:
        regions: list of region dicts
        img_w, img_h: aligned image dimensions (pixels)
        proximity_frac: max gap for stain/surface_wear proximity merge

    Returns:
        New list of regions with blob classes consolidated.
    """
    instance_regions = [r for r in regions if r["region_type"] in INSTANCE_CLASSES]
    stain_regions = [r for r in regions
                     if r["region_type"] in ("stain", "surface_wear")]
    edge_regions = [r for r in regions if r["region_type"] == "edge_wear"]
    writing_regions = [r for r in regions if r["region_type"] == "writing_marking"]

    merged = list(instance_regions)
    stats = []

    # --- 1. Stain/surface_wear: proximity merge ---
    if stain_regions:
        diag = (img_w ** 2 + img_h ** 2) ** 0.5
        max_gap = diag * proximity_frac
        groups = _union_find_merge(stain_regions, max_gap)
        for members in groups:
            has_stain = any(r["region_type"] == "stain" for r in members)
            label = "stain" if has_stain else "surface_wear"
            merged.append(_merge_group(members, label))
        stats.append(f"stain/surface: {len(stain_regions)} -> {len(groups)}")

    # --- 2. Edge wear: merge per edge zone ---
    if edge_regions:
        edge_zones = {}
        for r in edge_regions:
            zone = _classify_edge_zone(r["bbox"], img_w, img_h)
            edge_zones.setdefault(zone, []).append(r)
        for zone, members in edge_zones.items():
            blob = _merge_group(members, "edge_wear")
            blob["edge_zone"] = zone
            merged.append(blob)
        stats.append(f"edge_wear: {len(edge_regions)} -> {len(edge_zones)} zones")

    # --- 3. Writing_marking: drop from diff output ---
    # The diff pipeline produces too many FPs on artwork for this class.
    # Real writing (pencil marks, stamps) is low-contrast and better caught
    # by the VLM which understands what writing looks like vs. printed art.
    if writing_regions:
        stats.append(f"writing_marking: {len(writing_regions)} dropped (VLM task)")

    merged.sort(key=lambda r: -r["area"])

    stats_str = ", ".join(stats) if stats else "no blob classes"
    print(f"  [diff] Blob merge: {stats_str}; "
          f"{len(instance_regions)} instance regions unchanged; "
          f"{len(merged)} total")

    return merged


# ── Map defect severity from diff magnitude ──────────────────────

def map_severity(mean_diff: float, area: int, img_area: int) -> int:
    """Map color difference magnitude + area to CGC-aligned severity 1-3.

    Since all regions already passed the DE >= 65 filter, we need to
    differentiate using BOTH intensity AND size. A tiny high-DE chip
    is minor; a large high-DE stain is severe.

    Severity is also modulated by area fraction:
      - < 0.1% of image: minor regardless of DE (small chip)
      - 0.1-1% of image: moderate (noticeable defect)
      - > 1% of image: severity depends on DE intensity
      - > 5% of image: severe (major damage)
    """
    area_frac = area / max(img_area, 1)

    # Very large area = always severe
    if area_frac > 0.05:
        return 3

    # Size-intensity matrix
    if area_frac < 0.001:
        # Tiny region (< 0.1% of cover) — minor regardless of intensity
        return 1
    elif area_frac < 0.005:
        # Small region (0.1-0.5%) — moderate only if very intense
        if mean_diff > 110:
            return 2
        return 1
    elif area_frac < 0.01:
        # Medium region (0.5-1%)
        if mean_diff > 100:
            return 3
        elif mean_diff > 80:
            return 2
        return 1
    else:
        # Large region (1-5%)
        if mean_diff > 90:
            return 3
        elif mean_diff > 70:
            return 2
        return 1


def map_confidence(mean_diff: float, area: int, min_area: int) -> float:
    """Map diff characteristics to detection confidence."""
    # Higher diff and larger area = more confident
    diff_conf = min(1.0, mean_diff / 80.0)
    area_conf = min(1.0, area / (min_area * 10))
    return round(min(0.95, (diff_conf + area_conf) / 2 + 0.3), 2)


# ── Visualization ────────────────────────────────────────────────

def draw_diff_overlay(scan: np.ndarray, clean: np.ndarray,
                      aligned: np.ndarray, color_diff: np.ndarray,
                      regions: list, output_dir: str, stem: str,
                      toning_mag: np.ndarray = None):
    """Save visualization images for review."""

    # 1. Side-by-side: scan vs clean
    h, w = clean.shape[:2]
    scan_resized = cv2.resize(scan, (w, h), interpolation=cv2.INTER_LANCZOS4)
    side_by_side = np.hstack([scan_resized, clean])
    cv2.imwrite(os.path.join(output_dir, f"{stem}_side_by_side.jpg"), side_by_side)

    # 2. Color diff heatmap (after toning normalization)
    diff_norm = cv2.normalize(color_diff, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)
    heatmap = cv2.applyColorMap(diff_norm, cv2.COLORMAP_JET)
    cv2.imwrite(os.path.join(output_dir, f"{stem}_diff_heatmap.jpg"), heatmap)

    # 2b. Toning field visualization (what was removed)
    if toning_mag is not None:
        toning_norm = cv2.normalize(toning_mag, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)
        toning_heat = cv2.applyColorMap(toning_norm, cv2.COLORMAP_INFERNO)
        cv2.imwrite(os.path.join(output_dir, f"{stem}_toning_field.jpg"), toning_heat)

    # 3. Diff overlay on aligned scan — only show areas above threshold
    overlay = aligned.copy()
    threshold = 15.0  # show Delta E > 15 regions
    mask = (color_diff > threshold).astype(np.float32)
    mask_3ch = np.stack([mask, mask, mask], axis=2)
    overlay = (overlay * (1 - mask_3ch * 0.5) + heatmap * mask_3ch * 0.5).astype(np.uint8)
    cv2.imwrite(os.path.join(output_dir, f"{stem}_diff_overlay.jpg"), overlay)

    # 4. Detected regions on scan
    annotated = scan_resized.copy()
    colors = {
        "crease_bend": (0, 255, 255),    # Yellow
        "stain": (128, 0, 128),            # Purple
        "edge_wear": (255, 0, 128),        # Magenta-blue
        "surface_wear": (0, 255, 0),       # Green
        "writing_marking": (255, 0, 255),  # Magenta
        "spine_tick": (0, 0, 255),         # Red
    }

    for i, r in enumerate(regions):
        x1, y1, x2, y2 = r["bbox"]
        rtype = r["region_type"]
        color = colors.get(rtype, (255, 255, 255))
        severity = r.get("severity", 1)
        thickness = 1 + severity

        cv2.rectangle(annotated, (x1, y1), (x2, y2), color, thickness)

        label = f"DIFF:{rtype} s{severity} d{r['mean_color_diff']:.0f}"
        font = cv2.FONT_HERSHEY_SIMPLEX
        font_scale = 0.35
        (tw, th), _ = cv2.getTextSize(label, font, font_scale, 1)
        label_y = y1 - 3 if y1 > th + 6 else y2 + th + 3
        cv2.rectangle(annotated, (x1, label_y - th - 2),
                      (x1 + tw + 2, label_y + 2), color, -1)
        cv2.putText(annotated, label, (x1 + 1, label_y),
                    font, font_scale, (255, 255, 255), 1)

    cv2.imwrite(os.path.join(output_dir, f"{stem}_diff_detections.jpg"), annotated)

    print(f"    [vis] Saved 4 images to {output_dir}/")


# ── Scale regions to target coordinate space ─────────────────────

def _matrix_to_list(matrix) -> Optional[list]:
    if matrix is None:
        return None
    return [[float(value) for value in row] for row in matrix.tolist()]


def _canonical_region_type(region_type: str) -> str:
    aliases = {
        "edge_wear": "corner_wear",
        "spine_tick": "spine_stress",
    }
    return aliases.get(region_type, region_type)


def _project_bbox_xyxy(bbox: list, homography) -> Optional[list]:
    """Project an xyxy bbox through a homography and return enclosing xyxy."""
    if homography is None:
        return None
    x1, y1, x2, y2 = [float(value) for value in bbox[:4]]
    points = np.float32(
        [
            [x1, y1],
            [x2, y1],
            [x2, y2],
            [x1, y2],
        ]
    ).reshape(-1, 1, 2)
    try:
        projected = cv2.perspectiveTransform(points, homography).reshape(-1, 2)
    except cv2.error:
        return None
    xs = projected[:, 0]
    ys = projected[:, 1]
    return [float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max())]


def _clamp_xyxy(bbox: list, width: int, height: int) -> Optional[list]:
    x1, y1, x2, y2 = [float(value) for value in bbox[:4]]
    x1 = max(0.0, min(float(width), x1))
    y1 = max(0.0, min(float(height), y1))
    x2 = max(0.0, min(float(width), x2))
    y2 = max(0.0, min(float(height), y2))
    if x2 < x1:
        x1, x2 = x2, x1
    if y2 < y1:
        y1, y2 = y2, y1
    if (x2 - x1) < 1.0 or (y2 - y1) < 1.0:
        return None
    return [round(x1, 1), round(y1, 1), round(x2, 1), round(y2, 1)]


def map_regions_to_scan_space(
    regions: list,
    *,
    homography_scan_to_clean,
    scan_size: tuple,
    clean_size: tuple,
) -> tuple[list, Optional[list], str]:
    """Map clean/aligned-space diff regions back to scan/detector pixels."""
    scan_w, scan_h = scan_size
    clean_w, clean_h = clean_size
    H_clean_to_scan = None
    alignment_status = "resized"

    if homography_scan_to_clean is not None:
        try:
            H_clean_to_scan = np.linalg.inv(homography_scan_to_clean)
            alignment_status = "homography"
        except np.linalg.LinAlgError:
            H_clean_to_scan = None
            alignment_status = "failed"

    mapped = []
    for region in regions:
        if H_clean_to_scan is not None:
            bbox = _project_bbox_xyxy(region["bbox"], H_clean_to_scan)
        elif alignment_status == "resized" and clean_w > 0 and clean_h > 0:
            sx = scan_w / clean_w
            sy = scan_h / clean_h
            x1, y1, x2, y2 = region["bbox"]
            bbox = [x1 * sx, y1 * sy, x2 * sx, y2 * sy]
        else:
            bbox = None
        if bbox is None:
            continue
        clamped = _clamp_xyxy(bbox, scan_w, scan_h)
        if clamped is None:
            continue
        mapped_region = dict(region)
        mapped_region["source_bbox"] = list(region["bbox"])
        mapped_region["bbox"] = clamped
        mapped_region["region_type"] = _canonical_region_type(region["region_type"])
        mapped.append(mapped_region)

    return mapped, _matrix_to_list(H_clean_to_scan), alignment_status


def scale_regions_to_target(regions: list, from_size: tuple,
                             to_size: tuple) -> list:
    """Scale region bboxes from one image size to another."""
    fw, fh = from_size
    tw, th = to_size
    sx = tw / fw
    sy = th / fh

    scaled = []
    for r in regions:
        x1, y1, x2, y2 = r["bbox"]
        r_copy = dict(r)
        r_copy["bbox"] = [
            round(x1 * sx, 1), round(y1 * sy, 1),
            round(x2 * sx, 1), round(y2 * sy, 1),
        ]
        scaled.append(r_copy)
    return scaled


# ── Main diff pipeline ───────────────────────────────────────────

def run_diff(scan_path: str, clean_path: str,
             color_threshold: float = 25.0,
             ssim_threshold: float = 0.15,
             min_area: int = 80,
             merge_distance: int = 12,
             target_width: int = 0,
             save_images: bool = False,
             output_dir: str = "") -> dict:
    """Run the full clean cover diff pipeline on a single image pair.

    Returns a dict with detected diff regions in V3-compatible format.
    """
    print(f"\n  [diff] Scan: {Path(scan_path).name}")
    print(f"  [diff] Clean: {Path(clean_path).name}")

    # Load images
    scan = cv2.imread(scan_path)
    clean = cv2.imread(clean_path)

    if scan is None:
        raise ValueError(f"Could not load scan: {scan_path}")
    if clean is None:
        raise ValueError(f"Could not load clean: {clean_path}")

    h_scan, w_scan = scan.shape[:2]
    h_clean, w_clean = clean.shape[:2]
    print(f"  [diff] Scan size: {w_scan}x{h_scan}, Clean size: {w_clean}x{h_clean}")

    # Optionally normalize scan to target width first
    if target_width > 0 and w_scan != target_width:
        scale = target_width / w_scan
        new_h = int(h_scan * scale)
        scan = cv2.resize(scan, (target_width, new_h), interpolation=cv2.INTER_LANCZOS4)
        h_scan, w_scan = scan.shape[:2]
        print(f"  [diff] Scan normalized to {w_scan}x{h_scan}")

    # Step 1: Align scan to clean reference
    aligned, clean_ref, H, match_count = align_images(scan, clean)
    h_aligned, w_aligned = aligned.shape[:2]
    print(f"  [diff] Aligned size: {w_aligned}x{h_aligned}, matches: {match_count}")

    # Step 2: Compute color difference (with toning normalization)
    # Use smaller block size (32) for more aggressive local normalization
    # This better handles uneven fading (e.g., sun damage on one side)
    color_diff, toning_mag = compute_color_diff(aligned, clean_ref,
                                                 normalize_for_toning=True,
                                                 toning_block_size=32)
    mean_global_diff = float(color_diff.mean())
    mean_toning = float(toning_mag.mean()) if toning_mag is not None else 0
    print(f"  [diff] Mean Delta E (after toning norm): {mean_global_diff:.1f}")
    print(f"  [diff] Mean toning removed: {mean_toning:.1f}")

    # Step 3: Compute structural similarity diff
    ssim_diff = compute_ssim_diff(aligned, clean_ref)
    mean_global_ssim = float(ssim_diff.mean())
    print(f"  [diff] Mean global SSIM diff: {mean_global_ssim:.3f}")

    # Step 4: Extract diff regions
    regions = extract_diff_regions(
        color_diff, ssim_diff,
        color_threshold=color_threshold,
        ssim_threshold=ssim_threshold,
        min_area=min_area,
        merge_distance=merge_distance,
    )

    # Add severity and confidence
    img_area = w_aligned * h_aligned
    for r in regions:
        r["severity"] = map_severity(r["mean_color_diff"], r["area"], img_area)
        r["confidence"] = map_confidence(r["mean_color_diff"], r["area"], min_area)
        r["source"] = "clean_diff"

    print(f"  [diff] Found {len(regions)} raw diff regions")

    # Filter: keep only HIGH-CONFIDENCE signals (mean Delta E >= 65)
    # Based on empirical testing with CoverBrowser/GCD references at ~420px,
    # Delta E < 65 is dominated by scan-to-scan variation (different paper,
    # scanner, JPEG artifacts). Only mean Delta E >= 65 reliably indicates
    # real physical defects that differ from the clean reference.
    # The secondary max_de filter was removed because at low reference
    # resolution, many noise regions have high max values even with low means.
    strong_regions = []
    for r in regions:
        de = r["mean_color_diff"]
        if de >= 65:
            strong_regions.append(r)

    print(f"  [diff] Filtered to {len(strong_regions)} strong regions "
          f"(from {len(regions)} raw)")
    regions = strong_regions

    # Merge blob-based classes into larger zones:
    # - stain/surface_wear: proximity-merged (graded by coverage, not count)
    # - edge_wear: merged per edge zone (top/bottom/right/spine)
    # - writing_marking: dropped (FPs on artwork; VLM handles real writing)
    # - instance classes (spine_tick, corner_wear, crease_bend): untouched
    regions = merge_blob_classes(regions, w_aligned, h_aligned)

    # Classify by type
    type_counts = {}
    for r in regions:
        t = r["region_type"]
        type_counts[t] = type_counts.get(t, 0) + 1
    if type_counts:
        print(f"  [diff] Types: {type_counts}")

    # Step 5: Scale to V3 coordinate space (1200px width)
    v3_regions = scale_regions_to_target(
        regions,
        from_size=(w_aligned, h_aligned),
        to_size=(1200, int(1200 * h_aligned / w_aligned)),
    )

    scan_regions, H_clean_to_scan, alignment_status = map_regions_to_scan_space(
        regions,
        homography_scan_to_clean=H,
        scan_size=(w_scan, h_scan),
        clean_size=(w_aligned, h_aligned),
    )
    alignment_quality = round(min(1.0, match_count / 30.0), 3)

    # Convert to V3-compatible defect format
    v3_defects = []
    for r in v3_regions:
        v3_defects.append({
            "label": _canonical_region_type(r["region_type"]),
            "severity": r["severity"],
            "confidence": r["confidence"],
            "bbox": r["bbox"],
            "evidence": f"clean cover diff: Delta E={r['mean_color_diff']:.0f}, "
                        f"area={r['area']}px",
            "source": "clean_diff",
            "diff_stats": {
                "mean_color_diff": r["mean_color_diff"],
                "max_color_diff": r["max_color_diff"],
                "mean_ssim_diff": r["mean_ssim_diff"],
                "compactness": r["compactness"],
                "aspect_ratio": r["aspect_ratio"],
            },
            "bbox_source_format": "xyxy",
            "bbox_coordinate_width": 1200,
            "bbox_coordinate_height": int(1200 * h_aligned / w_aligned),
            "bbox_space": "v3_xyxy",
            "alignment_status": alignment_status,
            "alignment_quality": alignment_quality,
            "homography_clean_to_scan": H_clean_to_scan,
        })

    scan_defects = []
    for r in scan_regions:
        scan_defects.append({
            "label": r["region_type"],
            "class_name": r["region_type"],
            "severity": r["severity"],
            "confidence": r["confidence"],
            "bbox": r["bbox"],
            "source_bbox": r.get("source_bbox"),
            "source_bbox_space": "clean_aligned_xyxy",
            "evidence": f"clean cover diff: Delta E={r['mean_color_diff']:.0f}, "
                        f"area={r['area']}px",
            "source": "clean_diff",
            "diff_stats": {
                "mean_color_diff": r["mean_color_diff"],
                "max_color_diff": r["max_color_diff"],
                "mean_ssim_diff": r["mean_ssim_diff"],
                "compactness": r["compactness"],
                "aspect_ratio": r["aspect_ratio"],
            },
            "bbox_source_format": "xyxy",
            "bbox_space": "image_xyxy",
            "coordinate_width": w_scan,
            "coordinate_height": h_scan,
            "alignment_status": alignment_status,
            "alignment_quality": alignment_quality,
            "homography_clean_to_scan": H_clean_to_scan,
            "clean_reference_provenance": "clean_cover_diff",
        })

    # Step 6: Visualization
    if save_images and output_dir:
        os.makedirs(output_dir, exist_ok=True)
        stem = Path(scan_path).stem
        draw_diff_overlay(scan, clean_ref, aligned, color_diff,
                          regions, output_dir, stem, toning_mag=toning_mag)

    result = {
        "scan_path": str(scan_path),
        "clean_path": str(clean_path),
        "scan_size": [w_scan, h_scan],
        "clean_size": [w_clean, h_clean],
        "aligned_size": [w_aligned, h_aligned],
        "alignment": {
            "method": "ORB + homography" if H is not None else "simple resize",
            "match_count": match_count,
            "homography_used": H is not None,
            "status": alignment_status,
            "quality": alignment_quality,
            "homography_clean_to_scan": H_clean_to_scan,
        },
        "global_stats": {
            "mean_delta_e_after_toning_norm": round(mean_global_diff, 1),
            "mean_toning_removed": round(mean_toning, 1),
            "mean_ssim_diff": round(mean_global_ssim, 3),
        },
        "color_threshold": color_threshold,
        "ssim_threshold": ssim_threshold,
        "min_area": min_area,
        "diff_regions": len(regions),
        "regions_raw": regions,
        "regions_scan": scan_regions,
        "defects_scan": scan_defects,
        "defects_v3": v3_defects,
    }

    return result


# ── Merge with V3 annotations ───────────────────────────────────

def merge_with_v3(diff_result: dict, v3_path: str,
                  scan_filename: str) -> dict:
    """Merge diff detections with existing V3 VLM annotations.

    Returns combined defect list (V3 detections + new diff detections
    that don't overlap with existing V3 boxes).
    """
    # Load V3 results
    with open(v3_path) as f:
        v3_data = json.load(f)

    # Find matching image in V3 results
    v3_image = None
    for img in v3_data.get("images", []):
        if Path(img["image_path"]).name == scan_filename:
            v3_image = img
            break

    if v3_image is None:
        print(f"    [merge] No V3 result found for {scan_filename}")
        return {
            "v3_defects": [],
            "diff_defects": diff_result["defects_v3"],
            "merged_defects": diff_result["defects_v3"],
            "new_from_diff": len(diff_result["defects_v3"]),
        }

    v3_defects = v3_image.get("defects", [])
    diff_defects = diff_result["defects_v3"]

    # Check overlap: for each diff defect, see if it overlaps with any V3 defect
    def iou(box_a, box_b):
        xa = max(box_a[0], box_b[0])
        ya = max(box_a[1], box_b[1])
        xb = min(box_a[2], box_b[2])
        yb = min(box_a[3], box_b[3])
        inter = max(0, xb - xa) * max(0, yb - ya)
        area_a = (box_a[2] - box_a[0]) * (box_a[3] - box_a[1])
        area_b = (box_b[2] - box_b[0]) * (box_b[3] - box_b[1])
        union = area_a + area_b - inter
        return inter / union if union > 0 else 0

    new_defects = []
    for dd in diff_defects:
        overlaps = False
        for vd in v3_defects:
            if iou(dd["bbox"], vd["bbox"]) > 0.2:
                overlaps = True
                break
        if not overlaps:
            new_defects.append(dd)

    # Merged = V3 defects + new diff defects
    merged = list(v3_defects) + new_defects

    print(f"    [merge] V3: {len(v3_defects)} defects, "
          f"Diff: {len(diff_defects)} regions, "
          f"New (non-overlapping): {len(new_defects)}")

    return {
        "v3_defects": v3_defects,
        "diff_defects": diff_defects,
        "new_from_diff": new_defects,
        "merged_defects": merged,
        "v3_count": len(v3_defects),
        "diff_count": len(diff_defects),
        "new_count": len(new_defects),
        "merged_count": len(merged),
    }


# ── Main ─────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Clean cover diff — detect defects by comparing to clean reference")
    parser.add_argument("--scan", required=True,
                        help="Path to the user's comic scan")
    parser.add_argument("--clean", required=True,
                        help="Path to clean reference cover image")
    parser.add_argument("--output", default="comparison_results/diff_result.json",
                        help="Output JSON path")
    parser.add_argument("--v3-annotations",
                        help="V3 annotation JSON to merge with (optional)")
    parser.add_argument("--color-threshold", type=float, default=25.0,
                        help="CIELAB Delta E threshold (lower = more sensitive)")
    parser.add_argument("--ssim-threshold", type=float, default=0.15,
                        help="SSIM diff threshold (lower = more sensitive)")
    parser.add_argument("--min-area", type=int, default=80,
                        help="Minimum region area in pixels")
    parser.add_argument("--merge-distance", type=int, default=12,
                        help="Dilation to merge nearby regions")
    parser.add_argument("--target-width", type=int, default=0,
                        help="Normalize scan width before alignment (0=disable)")
    parser.add_argument("--save-images", action="store_true",
                        help="Save visualization images")
    args = parser.parse_args()

    print(f"\n{'='*60}")
    print(f"  Clean Cover Diff Pipeline")
    print(f"{'='*60}")
    print(f"  Color threshold: {args.color_threshold}")
    print(f"  SSIM threshold:  {args.ssim_threshold}")
    print(f"  Min area:        {args.min_area}px")
    print(f"  Merge distance:  {args.merge_distance}px")

    # Run diff
    output_dir = str(Path(args.output).parent / "diff_images")
    result = run_diff(
        args.scan, args.clean,
        color_threshold=args.color_threshold,
        ssim_threshold=args.ssim_threshold,
        min_area=args.min_area,
        merge_distance=args.merge_distance,
        target_width=args.target_width,
        save_images=args.save_images,
        output_dir=output_dir,
    )

    # Merge with V3 if provided
    merge_result = None
    if args.v3_annotations:
        scan_filename = Path(args.scan).name
        merge_result = merge_with_v3(result, args.v3_annotations, scan_filename)

    # Save output
    output = {
        "diff_result": result,
        "merge_result": merge_result,
    }

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w") as f:
        json.dump(output, f, indent=2, default=str)

    print(f"\n  [output] Saved to {args.output}")

    # Summary
    print(f"\n{'='*60}")
    print(f"  Summary")
    print(f"{'='*60}")
    print(f"  Diff regions found:  {result['diff_regions']}")
    print(f"  Delta E (post-norm): {result['global_stats']['mean_delta_e_after_toning_norm']:.1f}")
    print(f"  Toning removed:      {result['global_stats']['mean_toning_removed']:.1f}")
    print(f"  SSIM diff:           {result['global_stats']['mean_ssim_diff']:.3f}")

    if merge_result:
        print(f"\n  V3 VLM detections:   {merge_result['v3_count']}")
        print(f"  Diff detections:     {merge_result['diff_count']}")
        print(f"  NEW from diff:       {merge_result['new_count']} "
              f"(non-overlapping with V3)")
        print(f"  TOTAL merged:        {merge_result['merged_count']}")

    # List new detections from diff
    if merge_result and merge_result.get("new_from_diff"):
        print(f"\n  New defects found by diff (missed by VLM):")
        for d in merge_result["new_from_diff"]:
            bbox = d["bbox"]
            print(f"    {d['label']:20s} sev={d['severity']} "
                  f"conf={d['confidence']:.2f} "
                  f"bbox=[{bbox[0]:.0f},{bbox[1]:.0f},{bbox[2]:.0f},{bbox[3]:.0f}] "
                  f"| {d['evidence']}")

    print(f"\n{'='*60}")


if __name__ == "__main__":
    main()
