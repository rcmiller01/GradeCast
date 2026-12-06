#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Export human-corrected Label Studio annotations to training formats.

This script:
1. Loads corrected annotations from Label Studio export
2. Converts to COCO format
3. Converts to YOLO format
4. Creates train/val splits
5. Generates quality report

Usage:
    poetry run python scripts/export_corrected_annotations.py \
        --input data/label_studio/annotations_corrected.json \
        --output data/annotations_human_corrected
"""

import argparse
import json
import shutil
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def parse_label_studio_export(
    ls_json_path: Path
) -> Tuple[List[Dict], Dict[str, int]]:
    """
    Parse Label Studio export JSON.

    Args:
        ls_json_path: Path to Label Studio export JSON

    Returns:
        Tuple of (tasks with annotations, statistics)
    """
    print(f"\n=== Parsing Label Studio export ===")
    print(f"File: {ls_json_path}")

    with open(ls_json_path, 'r', encoding='utf-8') as f:
        ls_data = json.load(f)

    # Statistics
    stats = {
        'total_images': len(ls_data),
        'annotated_images': 0,
        'total_annotations': 0,
        'annotations_per_image': [],
        'defect_counts': Counter()
    }

    tasks = []
    for task in ls_data:
        # Get annotations (completed by user)
        annotations = task.get('annotations', [])

        if not annotations:
            # No user annotation, skip
            continue

        # Use the most recent annotation
        latest_annotation = annotations[-1]
        result = latest_annotation.get('result', [])

        # Get image dimensions from first result item
        img_width = 600  # defaults
        img_height = 800
        if result and len(result) > 0:
            img_width = result[0].get('original_width', 600)
            img_height = result[0].get('original_height', 800)

        if not result:
            # Empty annotation (user marked as clean)
            stats['annotated_images'] += 1
            stats['annotations_per_image'].append(0)
            tasks.append({
                'data': task['data'],
                'file_upload': task.get('file_upload'),
                'width': img_width,
                'height': img_height,
                'annotations': []
            })
            continue

        # Parse bounding boxes
        bboxes = []
        for item in result:
            if item['type'] == 'rectanglelabels':
                value = item['value']
                labels = value['rectanglelabels']

                if labels:
                    bbox_data = {
                        'label': labels[0],
                        'x_percent': value['x'],
                        'y_percent': value['y'],
                        'width_percent': value['width'],
                        'height_percent': value['height']
                    }
                    bboxes.append(bbox_data)
                    stats['defect_counts'][labels[0]] += 1

        stats['annotated_images'] += 1
        stats['total_annotations'] += len(bboxes)
        stats['annotations_per_image'].append(len(bboxes))

        tasks.append({
            'data': task['data'],
            'file_upload': task.get('file_upload'),
            'width': img_width,
            'height': img_height,
            'annotations': bboxes
        })

    print(f"\n[OK] Parsed {stats['total_images']} images")
    print(f"  Annotated: {stats['annotated_images']}")
    print(f"  Total defects: {stats['total_annotations']}")
    print(f"  Avg defects/image: {np.mean(stats['annotations_per_image']):.2f}")

    return tasks, stats


def convert_to_coco(
    tasks: List[Dict],
    image_dir: Path,
    output_path: Path,
    split: str = "all"
) -> Path:
    """
    Convert Label Studio tasks to COCO format.

    Args:
        tasks: List of tasks with annotations
        image_dir: Directory containing images
        output_path: Output path for COCO JSON
        split: Split name ('train', 'val', 'all')

    Returns:
        Path to created COCO JSON file
    """
    print(f"\n=== Converting to COCO format ({split} split) ===")

    # Get unique defect types
    all_labels = set()
    for task in tasks:
        for ann in task['annotations']:
            all_labels.add(ann['label'])

    # Create categories (sorted for consistency)
    categories = [
        {"id": i+1, "name": label, "supercategory": "defect"}
        for i, label in enumerate(sorted(all_labels))
    ]
    label_to_id = {cat['name']: cat['id'] for cat in categories}

    # Build COCO structure
    coco_data = {
        "info": {
            "description": "Human-Corrected Comic Defect Annotations",
            "version": "1.0",
            "year": datetime.now().year,
            "contributor": "Human Reviewer",
            "date_created": datetime.now().isoformat()
        },
        "licenses": [],
        "images": [],
        "annotations": [],
        "categories": categories
    }

    annotation_id = 1

    for img_id, task in enumerate(tasks, start=1):
        # Get image info - handle both old format (with filename) and new format (with file_upload)
        filename = task.get('file_upload') or task.get('data', {}).get('filename')
        img_width = task.get('width', 600)
        img_height = task.get('height', 800)

        # Add image
        coco_data['images'].append({
            "id": img_id,
            "file_name": filename,
            "width": img_width,
            "height": img_height,
            "date_captured": datetime.now().isoformat()
        })

        # Add annotations
        for bbox_data in task['annotations']:
            # Convert from percentages to pixels
            x_percent = bbox_data['x_percent']
            y_percent = bbox_data['y_percent']
            width_percent = bbox_data['width_percent']
            height_percent = bbox_data['height_percent']

            x = (x_percent / 100) * img_width
            y = (y_percent / 100) * img_height
            width = (width_percent / 100) * img_width
            height = (height_percent / 100) * img_height

            # Ensure bbox is within image bounds
            x = max(0, min(x, img_width - 1))
            y = max(0, min(y, img_height - 1))
            width = max(1, min(width, img_width - x))
            height = max(1, min(height, img_height - y))

            # Add annotation
            coco_data['annotations'].append({
                "id": annotation_id,
                "image_id": img_id,
                "category_id": label_to_id[bbox_data['label']],
                "bbox": [x, y, width, height],
                "area": width * height,
                "iscrowd": 0,
                "segmentation": [],
                "attributes": {
                    "source": "human",
                    "annotator": "reviewer",
                    "timestamp": datetime.now().isoformat()
                }
            })
            annotation_id += 1

    # Save COCO JSON
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, 'w', encoding='utf-8') as f:
        json.dump(coco_data, f, indent=2)

    print(f"[OK] COCO JSON saved: {output_path}")
    print(f"  Images: {len(coco_data['images'])}")
    print(f"  Annotations: {len(coco_data['annotations'])}")
    print(f"  Categories: {len(coco_data['categories'])}")

    return output_path


def create_train_val_split(
    tasks: List[Dict],
    train_ratio: float = 0.8,
    seed: int = 42
) -> Tuple[List[Dict], List[Dict]]:
    """
    Split tasks into train/val sets.

    Args:
        tasks: List of tasks
        train_ratio: Ratio for training set
        seed: Random seed

    Returns:
        Tuple of (train_tasks, val_tasks)
    """
    print(f"\n=== Creating train/val split ({train_ratio:.0%} train) ===")

    np.random.seed(seed)

    # Shuffle tasks
    indices = np.random.permutation(len(tasks))
    split_idx = int(len(tasks) * train_ratio)

    train_indices = indices[:split_idx]
    val_indices = indices[split_idx:]

    train_tasks = [tasks[i] for i in train_indices]
    val_tasks = [tasks[i] for i in val_indices]

    print(f"[OK] Train: {len(train_tasks)} images")
    print(f"[OK] Val: {len(val_tasks)} images")

    return train_tasks, val_tasks


def generate_quality_report(
    tasks: List[Dict],
    stats: Dict,
    output_path: Path
):
    """Generate quality report."""

    report = f"""# Human-Corrected Annotation Quality Report

**Generated:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}

## Dataset Summary

- **Total Images:** {stats['total_images']}
- **Annotated Images:** {stats['annotated_images']}
- **Clean Images (0 defects):** {stats['annotated_images'] - sum(1 for n in stats['annotations_per_image'] if n > 0)}
- **Total Defects:** {stats['total_annotations']}
- **Avg Defects/Image:** {np.mean(stats['annotations_per_image']):.2f}
- **Min Defects/Image:** {min(stats['annotations_per_image'])}
- **Max Defects/Image:** {max(stats['annotations_per_image'])}

## Defect Distribution

| Defect Type | Count | Percentage |
|-------------|-------|------------|
"""

    for defect_type, count in stats['defect_counts'].most_common():
        pct = (count / stats['total_annotations']) * 100
        report += f"| {defect_type} | {count} | {pct:.1f}% |\n"

    report += f"""
## Defects Per Image Distribution

| Defect Count | Images | Percentage |
|--------------|--------|------------|
"""

    defects_distribution = Counter(stats['annotations_per_image'])
    for count in sorted(defects_distribution.keys()):
        img_count = defects_distribution[count]
        pct = (img_count / stats['annotated_images']) * 100
        report += f"| {count} | {img_count} | {pct:.1f}% |\n"

    report += f"""
## Quality Metrics

### Annotation Completeness
- **Images with 0 defects:** {sum(1 for n in stats['annotations_per_image'] if n == 0)} ({sum(1 for n in stats['annotations_per_image'] if n == 0) / stats['annotated_images'] * 100:.1f}%)
- **Images with 1+ defects:** {sum(1 for n in stats['annotations_per_image'] if n > 0)} ({sum(1 for n in stats['annotations_per_image'] if n > 0) / stats['annotated_images'] * 100:.1f}%)

### Dataset Quality for Training

**Minimum Requirements:**
- 100+ examples per class: {"✅ PASS" if min(stats['defect_counts'].values()) >= 100 else f"❌ FAIL (min: {min(stats['defect_counts'].values())})"}
- 500+ total annotations: {"✅ PASS" if stats['total_annotations'] >= 500 else f"❌ FAIL ({stats['total_annotations']})"}
- <50% clean images: {"✅ PASS" if sum(1 for n in stats['annotations_per_image'] if n == 0) / stats['annotated_images'] < 0.5 else "❌ FAIL"}

**Recommended for Production:**
- 500+ examples per class: {"✅ PASS" if min(stats['defect_counts'].values()) >= 500 else f"❌ NEED MORE ({min(stats['defect_counts'].values())} min)"}
- 2000+ total annotations: {"✅ PASS" if stats['total_annotations'] >= 2000 else f"❌ NEED MORE ({stats['total_annotations']})"}

## Recommendations

"""

    min_class_count = min(stats['defect_counts'].values()) if stats['defect_counts'] else 0
    total_anns = stats['total_annotations']

    if total_anns < 500:
        report += f"- ⚠️ **CRITICAL**: Only {total_anns} annotations. Need {500 - total_anns} more for minimum viability.\n"
    elif total_anns < 2000:
        report += f"- ⚠️ **WARNING**: {total_anns} annotations is sufficient for initial training but production quality needs 2000+.\n"
    else:
        report += f"- ✅ Dataset size ({total_anns}) is sufficient for production training.\n"

    if min_class_count < 100:
        report += f"- ⚠️ **CRITICAL**: Smallest class has only {min_class_count} examples. Need {100 - min_class_count} more.\n"
    elif min_class_count < 500:
        report += f"- ⚠️ **WARNING**: Smallest class has {min_class_count} examples. Aim for 500+ for production.\n"

    clean_pct = sum(1 for n in stats['annotations_per_image'] if n == 0) / stats['annotated_images']
    if clean_pct > 0.5:
        report += f"- ⚠️ **WARNING**: {clean_pct:.0%} of images have no defects. This may bias model to predict nothing.\n"

    report += """
## Next Steps

1. **If dataset is sufficient (500+ annotations):**
   ```bash
   poetry run python scripts/train_yolo_detector.py \\
     --train-json data/annotations_human_corrected/train.json \\
     --val-json data/annotations_human_corrected/val.json \\
     --epochs 200
   ```

2. **If dataset needs more data:**
   - Continue annotating more images
   - Focus on underrepresented defect types
   - Aim for 500+ examples per class

3. **After training:**
   - Evaluate on validation set
   - Deploy with VLM fallback
   - Capture user corrections via RL loop
   - Retrain weekly with corrections
"""

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(report, encoding='utf-8')

    print(f"\n[OK] Quality report saved: {output_path}")


def main():
    """Main export function."""
    parser = argparse.ArgumentParser(
        description="Export human-corrected Label Studio annotations"
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=PROJECT_ROOT / "data/label_studio/annotations_corrected.json",
        help="Label Studio export JSON"
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=PROJECT_ROOT / "data/annotations_human_corrected",
        help="Output directory"
    )
    parser.add_argument(
        "--image-dir",
        type=Path,
        default=PROJECT_ROOT / "data/test_images",
        help="Image directory"
    )
    parser.add_argument(
        "--train-ratio",
        type=float,
        default=0.8,
        help="Training set ratio"
    )

    args = parser.parse_args()

    print("="*80)
    print("EXPORT HUMAN-CORRECTED ANNOTATIONS")
    print("="*80)

    # Parse Label Studio export
    tasks, stats = parse_label_studio_export(args.input)

    if not tasks:
        print("\n[ERROR] No annotated tasks found in export")
        return

    # Create train/val split
    train_tasks, val_tasks = create_train_val_split(tasks, args.train_ratio)

    # Convert to COCO format
    args.output.mkdir(parents=True, exist_ok=True)

    train_coco = convert_to_coco(
        train_tasks,
        args.image_dir,
        args.output / "train.json",
        "train"
    )

    val_coco = convert_to_coco(
        val_tasks,
        args.image_dir,
        args.output / "val.json",
        "val"
    )

    all_coco = convert_to_coco(
        tasks,
        args.image_dir,
        args.output / "all.json",
        "all"
    )

    # Generate quality report
    report_path = args.output / "QUALITY_REPORT.md"
    generate_quality_report(tasks, stats, report_path)

    # Summary
    print("\n" + "="*80)
    print("EXPORT COMPLETE")
    print("="*80)
    print(f"\nOutput directory: {args.output}")
    print(f"  - train.json: {len(train_tasks)} images")
    print(f"  - val.json: {len(val_tasks)} images")
    print(f"  - all.json: {len(tasks)} images")
    print(f"  - QUALITY_REPORT.md: Review dataset quality\n")

    print("Next step: Review quality report and decide if ready to train:")
    print(f"  cat {report_path}")


if __name__ == "__main__":
    main()
