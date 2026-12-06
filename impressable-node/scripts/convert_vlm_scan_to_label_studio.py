#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Convert vlm_scan_combined_checkpoint.json to Label Studio task format.

The source data has:
  - 1,034 images scanned with Claude Haiku (VLM-SAHI tiled pipeline)
  - 5,816 defects across 8 classes
  - Bboxes in [x1, y1, x2, y2] pixel coords relative to upscaled image_size

This script:
  1. Reads the combined checkpoint JSON
  2. Locates each image in the local test_images directory
  3. Converts bboxes from [x1,y1,x2,y2] pixels -> Label Studio percentages
  4. Maps defect classes to Label Studio labels
  5. Outputs a Label Studio-compatible tasks JSON + updated label config XML

Usage:
    python scripts/convert_vlm_scan_to_label_studio.py
"""

import json
import os
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Source and destination paths
CHECKPOINT_PATH = PROJECT_ROOT.parent / "comparison_results" / "vlm_scan_combined_checkpoint.json"
IMAGE_DIR = PROJECT_ROOT / "data" / "test_images"
LABEL_STUDIO_DIR = PROJECT_ROOT / "data" / "label_studio"

# Additional image search directories (fallback)
FALLBACK_IMAGE_DIRS = [
    PROJECT_ROOT / "data" / "kaggle_covers",
    PROJECT_ROOT / "data" / "yolo_dataset",
]

# Class mapping: source label -> Label Studio label
CLASS_CONFIG = {
    "spine_stress":     {"color": "#FF6B6B", "display": "spine_stress"},
    "corner_wear":      {"color": "#FFD93D", "display": "corner_wear"},
    "crease_bend":      {"color": "#F38181", "display": "crease_bend"},
    "tear_chip":        {"color": "#95E1D3", "display": "tear_chip"},
    "stain":            {"color": "#AA96DA", "display": "stain"},
    "foxing":           {"color": "#A8D8EA", "display": "foxing"},
    "surface_wear":     {"color": "#FFB6B9", "display": "surface_wear"},
    "writing_marking":  {"color": "#B4E7CE", "display": "writing_marking"},
}


def build_image_index(image_dir, fallback_dirs):
    """Build a filename -> full path index for all images."""
    index = {}

    # Primary directory
    if image_dir.exists():
        for f in image_dir.rglob("*"):
            if f.suffix.lower() in ('.jpg', '.jpeg', '.png', '.webp'):
                if f.name not in index:
                    index[f.name] = f

    # Fallback directories
    for fdir in fallback_dirs:
        if fdir.exists():
            for f in fdir.rglob("*"):
                if f.suffix.lower() in ('.jpg', '.jpeg', '.png', '.webp'):
                    if f.name not in index:
                        index[f.name] = f

    return index


def convert_bbox_to_percent(bbox, image_size):
    """
    Convert [x1, y1, x2, y2] pixel bbox to Label Studio percentage format.
    Bboxes are relative to image_size (the upscaled version).
    """
    x1, y1, x2, y2 = bbox
    ref_w, ref_h = image_size[0], image_size[1]

    if ref_w <= 0 or ref_h <= 0:
        return None

    x_pct = (x1 / ref_w) * 100.0
    y_pct = (y1 / ref_h) * 100.0
    w_pct = ((x2 - x1) / ref_w) * 100.0
    h_pct = ((y2 - y1) / ref_h) * 100.0

    # Clamp to valid range
    x_pct = max(0, min(100, x_pct))
    y_pct = max(0, min(100, y_pct))
    w_pct = max(0, min(100 - x_pct, w_pct))
    h_pct = max(0, min(100 - y_pct, h_pct))

    # Skip tiny/degenerate boxes
    if w_pct < 0.5 or h_pct < 0.5:
        return None

    return {
        "x": round(x_pct, 2),
        "y": round(y_pct, 2),
        "width": round(w_pct, 2),
        "height": round(h_pct, 2),
    }


def create_label_config(output_path):
    """Create Label Studio labeling configuration matching our 8 classes."""
    label_lines = []
    for cfg in CLASS_CONFIG.values():
        display = cfg["display"]
        color = cfg["color"]
        line = '    <Label value="' + display + '" background="' + color + '"/>'
        label_lines.append(line)
    labels_xml = "\n".join(label_lines)

    config = "<View>\n"
    config += '  <Header value="Comic Defect Annotation Review - VLM Scan v5 (1034 images)"/>\n\n'
    config += '  <Image name="image" value="$image" zoom="true" zoomControl="true" rotateControl="true"/>\n\n'
    config += '  <RectangleLabels name="label" toName="image" strokeWidth="3" smart="true">\n'
    config += labels_xml + "\n"
    config += '  </RectangleLabels>\n\n'
    config += '  <Choices name="severity" toName="image" choice="single" showInline="true">\n'
    config += '    <Choice value="minor"/>\n'
    config += '    <Choice value="moderate"/>\n'
    config += '    <Choice value="severe"/>\n'
    config += '  </Choices>\n\n'
    config += '  <TextArea name="notes" toName="image" placeholder="Optional notes about this image" rows="2"/>\n'
    config += '</View>'

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(config, encoding='utf-8')
    print("[OK] Label config saved to: " + str(output_path))
    return config


def convert_checkpoint_to_tasks(checkpoint_path, image_index, image_dir):
    """Convert VLM scan checkpoint to Label Studio task format."""

    with open(checkpoint_path, 'r', encoding='utf-8') as f:
        data = json.load(f)

    images = data.get('images', [])
    config = data.get('config', {})
    summary = data.get('summary', {})

    print("\n=== Source Data ===")
    print("Images: " + str(len(images)))
    print("Model: " + config.get('model', 'unknown'))
    print("Total defects: " + str(summary.get('total_defects', 'N/A')))

    tasks = []
    stats = {
        "total_images": 0,
        "images_with_defects": 0,
        "images_missing": 0,
        "total_defects": 0,
        "defects_skipped": 0,
        "class_counts": {},
    }

    for img_entry in images:
        image_path_str = img_entry.get('image_path', '')
        filename = os.path.basename(image_path_str)
        image_size = img_entry.get('image_size', [0, 0])  # upscaled [w, h]
        original_size = img_entry.get('original_size', None)
        defects = img_entry.get('defects', [])

        # Find local image
        local_path = image_index.get(filename)
        if not local_path:
            stats["images_missing"] += 1
            continue

        stats["total_images"] += 1

        # Build Label Studio image URL for local file serving
        ls_image_url = "/data/local-files/?d=" + local_path.as_posix()

        # Convert defects to Label Studio predictions
        predictions = []
        for i, defect in enumerate(defects):
            label = defect.get('label', 'unknown')
            bbox = defect.get('bbox', [])
            confidence = defect.get('confidence', 0.5)

            # Skip unknown classes
            if label not in CLASS_CONFIG:
                stats["defects_skipped"] += 1
                continue

            if len(bbox) != 4:
                stats["defects_skipped"] += 1
                continue

            # Convert bbox to percentages
            pct = convert_bbox_to_percent(bbox, image_size)
            if pct is None:
                stats["defects_skipped"] += 1
                continue

            display_label = CLASS_CONFIG[label]["display"]

            prediction = {
                "value": {
                    "x": pct["x"],
                    "y": pct["y"],
                    "width": pct["width"],
                    "height": pct["height"],
                    "rotation": 0,
                    "rectanglelabels": [display_label],
                },
                "id": "defect_" + str(stats['total_images']) + "_" + str(i),
                "from_name": "label",
                "to_name": "image",
                "type": "rectanglelabels",
                "origin": "manual",
                "score": confidence,
            }
            predictions.append(prediction)
            stats["total_defects"] += 1
            stats["class_counts"][display_label] = stats["class_counts"].get(display_label, 0) + 1

        if predictions:
            stats["images_with_defects"] += 1

        # Get actual image dimensions
        if original_size:
            actual_w, actual_h = original_size
        else:
            actual_w, actual_h = image_size

        # Create task
        task = {
            "data": {
                "image": ls_image_url,
                "filename": filename,
                "vlm_source": "claude-haiku-4-5",
                "image_width": actual_w,
                "image_height": actual_h,
            },
        }

        if predictions:
            task["predictions"] = [{
                "model_version": config.get("model", "claude-haiku-4-5"),
                "score": 0.85,
                "result": predictions,
            }]
        else:
            task["predictions"] = []

        tasks.append(task)

    return tasks, stats


def main():
    print("=" * 70)
    print("CONVERT VLM SCAN CHECKPOINT -> LABEL STUDIO FORMAT")
    print("=" * 70)

    # Validate source file
    if not CHECKPOINT_PATH.exists():
        print("[ERROR] Checkpoint not found: " + str(CHECKPOINT_PATH))
        sys.exit(1)

    # Build image index
    print("\n=== Building image index ===")
    image_index = build_image_index(IMAGE_DIR, FALLBACK_IMAGE_DIRS)
    print("[OK] Indexed " + str(len(image_index)) + " images")

    # Convert
    tasks, stats = convert_checkpoint_to_tasks(CHECKPOINT_PATH, image_index, IMAGE_DIR)

    # Save tasks
    LABEL_STUDIO_DIR.mkdir(parents=True, exist_ok=True)
    output_path = LABEL_STUDIO_DIR / "tasks_vlm_scan_v5.json"
    with open(output_path, 'w', encoding='utf-8') as f:
        json.dump(tasks, f, indent=2)

    # Save updated label config
    config_path = LABEL_STUDIO_DIR / "label_config_v5.xml"
    create_label_config(config_path)

    # Print summary
    print("\n=== Conversion Summary ===")
    print("Tasks created:        " + str(len(tasks)))
    print("Images with defects:  " + str(stats['images_with_defects']))
    print("Images missing:       " + str(stats['images_missing']))
    print("Total annotations:    " + str(stats['total_defects']))
    print("Annotations skipped:  " + str(stats['defects_skipped']))

    print("\n=== Class Distribution ===")
    for cls, count in sorted(stats["class_counts"].items(), key=lambda x: -x[1]):
        print("  {:20s}: {:5d}".format(cls, count))

    print("\n=== Output Files ===")
    print("Tasks JSON:    " + str(output_path))
    print("Label Config:  " + str(config_path))

    print("\n=== Next Steps ===")
    print("1. Open Label Studio: http://localhost:8080")
    print("2. Create new project: 'VLM Scan v5 Review'")
    print("3. Settings > Labeling Interface > Code tab")
    print("   Paste contents from: " + str(config_path))
    print("4. Import tasks from: " + str(output_path))
    print("5. Settings > Cloud Storage > Add Local Files")
    print("   Path: " + str(IMAGE_DIR))
    print("   Check 'Treat URLs as local files'")
    print("6. Start reviewing annotations!")
    print("=" * 70)


if __name__ == "__main__":
    main()
