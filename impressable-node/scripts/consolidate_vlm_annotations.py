#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Consolidate VLM annotations from multiple directories into COCO format dataset.

This script:
1. Searches entire project for *_vlm.json files
2. Merges annotations from all locations
3. Converts to COCO format
4. Creates train/val split (80/20)
5. Generates quality report
6. Outputs to data/annotations_v3/
"""

import json
import shutil
from pathlib import Path
from typing import Dict, List, Tuple
from datetime import datetime
import random
from PIL import Image


PROJECT_ROOT = Path(__file__).resolve().parents[2]  # Goes up to comic_grader/
IMPRESSABLE_NODE = Path(__file__).resolve().parents[1]
OUTPUT_DIR = IMPRESSABLE_NODE / "data" / "annotations_v3"


# COCO category mapping (based on defect taxonomy)
DEFECT_CATEGORIES = [
    "corner_crease", "edge_crease", "surface_crease",
    "corner_chip", "edge_chip", "surface_chip",
    "spine_stress", "spine_split", "spine_roll", "spine_tick",
    "color_break", "color_fade", "sun_damage",
    "water_damage", "stain", "dirt", "foxing",
    "staple_rust", "writing", "tear", "hole", "missing_piece", "restoration"
]

# Defect type aliases/mappings (for VLM variations)
DEFECT_ALIASES = {
    # Corner variations
    "top_left_corner_chip": "corner_chip",
    "top_right_corner_chip": "corner_chip",
    "bottom_left_corner_chip": "corner_chip",
    "bottom_right_corner_chip": "corner_chip",
    "top_left_corner_crease": "corner_crease",
    "top_right_corner_crease": "corner_crease",
    "bottom_left_corner_crease": "corner_crease",
    "bottom_right_corner_crease": "corner_crease",
    # Wear variations
    "edge_wear": "edge_chip",
    "corner_wear": "corner_chip",
    "surface_wear": "surface_chip",
    # Stain variations
    "surface_stain": "stain",
}


def find_all_vlm_annotations() -> List[Path]:
    """Search entire project for VLM annotation JSON files."""
    print("[INFO] Searching for VLM annotations across project...")

    vlm_files = []

    # Search both main repo and impressable-node
    for root_dir in [PROJECT_ROOT, IMPRESSABLE_NODE]:
        vlm_pattern = list(root_dir.rglob("*_vlm.json"))
        vlm_files.extend(vlm_pattern)

    # Remove duplicates (in case of overlapping paths)
    unique_files = list(set(vlm_files))

    print(f"[OK] Found {len(unique_files)} VLM annotation files")

    # Group by directory for reporting
    by_dir = {}
    for f in unique_files:
        dir_name = str(f.parent.relative_to(PROJECT_ROOT))
        by_dir[dir_name] = by_dir.get(dir_name, 0) + 1

    print("\n[INFO] Distribution by directory:")
    for dir_name, count in sorted(by_dir.items()):
        print(f"  {dir_name}: {count} files")

    return unique_files


def find_corresponding_image(vlm_json_path: Path) -> Path:
    """Find the actual image file corresponding to a VLM JSON annotation."""
    # Extract image filename from JSON
    with open(vlm_json_path, 'r', encoding='utf-8') as f:
        data = json.load(f)

    image_filename = data.get("image", "")

    if not image_filename:
        return None

    # Search in multiple possible directories
    search_dirs = [
        IMPRESSABLE_NODE / "data" / "test_images",
        IMPRESSABLE_NODE / "data" / "yolo_dataset" / "train" / "images",
        IMPRESSABLE_NODE / "data" / "yolo_dataset" / "val" / "images",
        IMPRESSABLE_NODE / "data" / "kaggle_covers" / "train",
        IMPRESSABLE_NODE / "data" / "kaggle_covers" / "test",
    ]

    for search_dir in search_dirs:
        if not search_dir.exists():
            continue

        # Try exact match
        image_path = search_dir / image_filename
        if image_path.exists():
            return image_path

        # Try recursive search for kaggle_covers (has subdirectories)
        if "kaggle_covers" in str(search_dir):
            for img_path in search_dir.rglob(image_filename):
                return img_path

        # Try without extension and search
        base_name = Path(image_filename).stem
        for ext in [".jpg", ".jpeg", ".JPG", ".JPEG", ".png", ".PNG"]:
            potential_path = search_dir / f"{base_name}{ext}"
            if potential_path.exists():
                return potential_path

    return None


def convert_vlm_to_coco_annotation(vlm_data: dict, image_id: int, annotation_start_id: int) -> Tuple[List[dict], int]:
    """Convert VLM format to COCO annotation format.

    Returns:
        Tuple of (list of COCO annotations, next_annotation_id)
    """
    coco_annotations = []
    annotation_id = annotation_start_id

    for defect in vlm_data.get("defects", []):
        defect_type = defect.get("defect_type", "")

        # Map aliases to canonical types
        if defect_type in DEFECT_ALIASES:
            defect_type = DEFECT_ALIASES[defect_type]

        # Map to COCO category
        if defect_type not in DEFECT_CATEGORIES:
            # Try to find closest match or skip
            print(f"[WARNING] Unknown defect type: {defect_type}, skipping")
            continue

        category_id = DEFECT_CATEGORIES.index(defect_type) + 1  # COCO categories are 1-indexed

        # Get bbox in original coordinates (not normalized)
        bbox = defect.get("bbox", [])
        if len(bbox) != 4:
            print(f"[WARNING] Invalid bbox format: {bbox}, skipping")
            continue

        # COCO format: [x, y, width, height]
        x, y, w, h = bbox

        # Create COCO annotation
        coco_ann = {
            "id": annotation_id,
            "image_id": image_id,
            "category_id": category_id,
            "bbox": [float(x), float(y), float(w), float(h)],
            "area": float(w * h),
            "iscrowd": 0,
            "severity": defect.get("severity", 0),
            "description": defect.get("description", "")
        }

        coco_annotations.append(coco_ann)
        annotation_id += 1

    return coco_annotations, annotation_id


def consolidate_to_coco(vlm_files: List[Path]) -> dict:
    """Consolidate all VLM annotations into COCO format."""
    print("\n[INFO] Converting VLM annotations to COCO format...")

    # COCO structure
    coco_dataset = {
        "info": {
            "description": "Comic Book Defect Detection Dataset",
            "version": "3.0",
            "year": 2026,
            "contributor": "Im-Pressable Comic Grader",
            "date_created": datetime.now().isoformat()
        },
        "licenses": [],
        "images": [],
        "annotations": [],
        "categories": []
    }

    # Create categories
    for idx, defect_name in enumerate(DEFECT_CATEGORIES, start=1):
        coco_dataset["categories"].append({
            "id": idx,
            "name": defect_name,
            "supercategory": "defect"
        })

    # Process each VLM file
    image_id = 1
    annotation_id = 1
    skipped_no_image = 0
    skipped_no_defects = 0

    for vlm_path in vlm_files:
        # Load VLM annotation
        try:
            with open(vlm_path, 'r', encoding='utf-8') as f:
                vlm_data = json.load(f)
        except Exception as e:
            print(f"[ERROR] Failed to load {vlm_path}: {e}")
            continue

        # Find corresponding image
        image_path = find_corresponding_image(vlm_path)
        if not image_path:
            skipped_no_image += 1
            continue

        # Skip if no defects
        if not vlm_data.get("defects"):
            skipped_no_defects += 1
            continue

        # Get image dimensions
        original_size = vlm_data.get("original_size", [0, 0])
        width, height = original_size[0], original_size[1]

        # If dimensions are missing, read from actual image file
        if width == 0 or height == 0:
            try:
                with Image.open(image_path) as img:
                    width, height = img.size
            except Exception as e:
                print(f"[ERROR] Failed to read image dimensions for {image_path.name}: {e}")
                continue

        # Create COCO image entry
        coco_image = {
            "id": image_id,
            "file_name": image_path.name,
            "width": width,
            "height": height,
            "date_captured": datetime.now().isoformat()
        }
        coco_dataset["images"].append(coco_image)

        # Convert annotations
        coco_anns, next_ann_id = convert_vlm_to_coco_annotation(vlm_data, image_id, annotation_id)
        coco_dataset["annotations"].extend(coco_anns)
        annotation_id = next_ann_id

        image_id += 1

    print(f"[OK] Processed {len(coco_dataset['images'])} images with {len(coco_dataset['annotations'])} annotations")
    print(f"[INFO] Skipped {skipped_no_image} files (no corresponding image)")
    print(f"[INFO] Skipped {skipped_no_defects} files (no defects)")

    return coco_dataset


def split_train_val(coco_dataset: dict, train_ratio: float = 0.8) -> Tuple[dict, dict]:
    """Split COCO dataset into train and validation sets."""
    print(f"\n[INFO] Splitting dataset (train: {train_ratio*100}%, val: {(1-train_ratio)*100}%)...")

    # Shuffle images
    images = coco_dataset["images"].copy()
    random.shuffle(images)

    # Split
    split_idx = int(len(images) * train_ratio)
    train_images = images[:split_idx]
    val_images = images[split_idx:]

    # Get image IDs
    train_image_ids = {img["id"] for img in train_images}
    val_image_ids = {img["id"] for img in val_images}

    # Split annotations
    train_annotations = [ann for ann in coco_dataset["annotations"] if ann["image_id"] in train_image_ids]
    val_annotations = [ann for ann in coco_dataset["annotations"] if ann["image_id"] in val_image_ids]

    # Create train dataset
    train_dataset = {
        "info": coco_dataset["info"],
        "licenses": coco_dataset["licenses"],
        "images": train_images,
        "annotations": train_annotations,
        "categories": coco_dataset["categories"]
    }

    # Create val dataset
    val_dataset = {
        "info": coco_dataset["info"],
        "licenses": coco_dataset["licenses"],
        "images": val_images,
        "annotations": val_annotations,
        "categories": coco_dataset["categories"]
    }

    print(f"[OK] Train: {len(train_images)} images, {len(train_annotations)} annotations")
    print(f"[OK] Val: {len(val_images)} images, {len(val_annotations)} annotations")

    return train_dataset, val_dataset


def generate_quality_report(all_dataset: dict, train_dataset: dict, val_dataset: dict) -> str:
    """Generate quality report for the consolidated dataset."""
    report_lines = []

    report_lines.append("# Consolidated VLM Annotations Quality Report")
    report_lines.append(f"\n**Generated:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    report_lines.append(f"\n## Dataset Summary")
    report_lines.append(f"\n- **Total Images:** {len(all_dataset['images'])}")
    report_lines.append(f"- **Total Annotations:** {len(all_dataset['annotations'])}")
    report_lines.append(f"- **Train Images:** {len(train_dataset['images'])}")
    report_lines.append(f"- **Val Images:** {len(val_dataset['images'])}")
    report_lines.append(f"- **Avg Annotations/Image:** {len(all_dataset['annotations']) / max(len(all_dataset['images']), 1):.2f}")

    # Defect distribution
    defect_counts = {}
    for ann in all_dataset["annotations"]:
        cat_id = ann["category_id"]
        cat_name = next((c["name"] for c in all_dataset["categories"] if c["id"] == cat_id), "unknown")
        defect_counts[cat_name] = defect_counts.get(cat_name, 0) + 1

    report_lines.append(f"\n## Defect Distribution\n")
    report_lines.append("| Defect Type | Count | Percentage |")
    report_lines.append("|-------------|-------|------------|")

    total_defects = sum(defect_counts.values())
    for defect_type, count in sorted(defect_counts.items(), key=lambda x: x[1], reverse=True):
        pct = (count / total_defects * 100) if total_defects > 0 else 0
        report_lines.append(f"| {defect_type} | {count} | {pct:.1f}% |")

    # Dataset quality assessment
    report_lines.append(f"\n## Quality Metrics\n")
    report_lines.append("### Training Readiness\n")

    min_count = min(defect_counts.values()) if defect_counts else 0

    check_100 = "✅ PASS" if min_count >= 100 else f"❌ FAIL (min: {min_count})"
    check_500 = "✅ PASS" if total_defects >= 500 else f"❌ NEED MORE ({total_defects})"

    report_lines.append(f"- 100+ examples per class: {check_100}")
    report_lines.append(f"- 500+ total annotations: {check_500}")

    # Recommendations
    report_lines.append(f"\n## Recommendations\n")

    if total_defects < 500:
        report_lines.append(f"- ⚠️ **WARNING**: {total_defects} annotations may not be sufficient for production.")

    if min_count < 100:
        underrep_classes = [name for name, count in defect_counts.items() if count < 100]
        report_lines.append(f"- ⚠️ **CRITICAL**: {len(underrep_classes)} classes have <100 examples:")
        for cls in underrep_classes[:10]:  # Show top 10
            report_lines.append(f"  - {cls}: {defect_counts[cls]} examples")

    # Comparison with v2
    report_lines.append(f"\n## Improvement vs annotations_v2\n")
    report_lines.append(f"- **v2 Images:** 110")
    report_lines.append(f"- **v3 Images:** {len(all_dataset['images'])} ({(len(all_dataset['images'])/110):.1f}x)")
    report_lines.append(f"- **v2 Annotations:** 1,496")
    report_lines.append(f"- **v3 Annotations:** {len(all_dataset['annotations'])} ({(len(all_dataset['annotations'])/1496):.1f}x)")

    return "\n".join(report_lines)


def main():
    print("="*80)
    print("VLM ANNOTATIONS CONSOLIDATION")
    print("="*80)

    # Set random seed for reproducibility
    random.seed(42)

    # Step 1: Find all VLM annotations
    vlm_files = find_all_vlm_annotations()

    if not vlm_files:
        print("[ERROR] No VLM annotation files found!")
        return

    # Step 2: Convert to COCO
    coco_dataset = consolidate_to_coco(vlm_files)

    # Step 3: Split train/val
    train_dataset, val_dataset = split_train_val(coco_dataset, train_ratio=0.8)

    # Step 4: Create output directory
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    print(f"\n[INFO] Creating output directory: {OUTPUT_DIR}")

    # Step 5: Save datasets
    print("[INFO] Saving datasets...")

    with open(OUTPUT_DIR / "all.json", 'w', encoding='utf-8') as f:
        json.dump(coco_dataset, f, indent=2)

    with open(OUTPUT_DIR / "train.json", 'w', encoding='utf-8') as f:
        json.dump(train_dataset, f, indent=2)

    with open(OUTPUT_DIR / "val.json", 'w', encoding='utf-8') as f:
        json.dump(val_dataset, f, indent=2)

    print(f"[OK] Saved all.json ({len(coco_dataset['images'])} images)")
    print(f"[OK] Saved train.json ({len(train_dataset['images'])} images)")
    print(f"[OK] Saved val.json ({len(val_dataset['images'])} images)")

    # Step 6: Generate quality report
    print("\n[INFO] Generating quality report...")
    report = generate_quality_report(coco_dataset, train_dataset, val_dataset)

    with open(OUTPUT_DIR / "QUALITY_REPORT.md", 'w', encoding='utf-8') as f:
        f.write(report)

    print(f"[OK] Saved QUALITY_REPORT.md")

    # Print summary (avoid Unicode in console)
    print("\n" + "="*80)
    print("CONSOLIDATION COMPLETE")
    print("="*80)
    print(f"\n[OK] All files saved to: {OUTPUT_DIR}")
    print(f"\n[NEXT STEPS]")
    print(f"1. Review QUALITY_REPORT.md for full details")
    print(f"2. Total: {len(coco_dataset['images'])} images, {len(coco_dataset['annotations'])} annotations")
    print(f"3. Retrain YOLOv8 with expanded dataset:")
    print(f"   poetry run python scripts/train_yolo_detector.py \\")
    print(f"     --train-json data/annotations_v3/train.json \\")
    print(f"     --val-json data/annotations_v3/val.json \\")
    print(f"     --epochs 100")


if __name__ == "__main__":
    main()
