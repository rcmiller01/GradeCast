#!/usr/bin/env python3
"""
Convert VLM annotations to YOLO format for training.

This script converts the JSON annotations from VLM providers (GPT-4o, Claude)
into YOLO format with proper train/val/test splits.

YOLO Format:
- One .txt file per image with same name
- Each line: class_id x_center y_center width height (normalized 0-1)
- Dataset structure:
    dataset/
        images/
            train/
            val/
            test/
        labels/
            train/
            val/
            test/
        data.yaml
"""

import json
import argparse
import shutil
from pathlib import Path
from typing import Dict, List, Tuple
import random
from collections import defaultdict


# Define defect type to class ID mapping (alphabetical order)
DEFECT_CLASSES = {
    "chip_out": 0,
    "color_loss": 1,
    "corner_crease": 2,
    "spine_roll": 3,
    "spine_stress": 4,
    "spine_tick": 5,
    "surface_crease": 6,
    "surface_damage": 7,
    "surface_dirt": 8,
    "tape": 9,
    "tear": 10,
    "water_damage": 11,
    "writing": 12,
}


def convert_bbox_to_yolo(bbox: List[int], img_width: int, img_height: int) -> Tuple[float, float, float, float]:
    """
    Convert absolute bbox [x1, y1, x2, y2] to YOLO format [x_center, y_center, width, height].
    All values normalized to 0-1.
    """
    x1, y1, x2, y2 = bbox

    # Calculate center and dimensions
    x_center = (x1 + x2) / 2.0
    y_center = (y1 + y2) / 2.0
    width = x2 - x1
    height = y2 - y1

    # Normalize to 0-1
    x_center_norm = x_center / img_width
    y_center_norm = y_center / img_height
    width_norm = width / img_width
    height_norm = height / img_height

    # Clamp to valid range [0, 1]
    x_center_norm = max(0.0, min(1.0, x_center_norm))
    y_center_norm = max(0.0, min(1.0, y_center_norm))
    width_norm = max(0.0, min(1.0, width_norm))
    height_norm = max(0.0, min(1.0, height_norm))

    return x_center_norm, y_center_norm, width_norm, height_norm


def create_yolo_annotation(image_data: Dict) -> List[str]:
    """Create YOLO format annotation lines for an image."""
    lines = []

    img_width = image_data['width']
    img_height = image_data['height']

    for defect in image_data['defects']:
        defect_type = defect['type']

        # Skip unknown defect types
        if defect_type not in DEFECT_CLASSES:
            print(f"Warning: Unknown defect type '{defect_type}' in {image_data['image_name']}")
            continue

        class_id = DEFECT_CLASSES[defect_type]
        bbox = defect['bbox']

        # Convert to YOLO format
        x_center, y_center, width, height = convert_bbox_to_yolo(bbox, img_width, img_height)

        # Format: class_id x_center y_center width height
        line = f"{class_id} {x_center:.6f} {y_center:.6f} {width:.6f} {height:.6f}"
        lines.append(line)

    return lines


def split_dataset(
    images: List[Dict],
    train_ratio: float = 0.8,
    val_ratio: float = 0.15,
    test_ratio: float = 0.05,
    seed: int = 42
) -> Tuple[List[Dict], List[Dict], List[Dict]]:
    """
    Split dataset into train/val/test sets with stratification by defect count bins.

    This ensures each split has a good distribution of easy (few defects) to
    hard (many defects) examples.
    """
    random.seed(seed)

    # Create bins by defect count
    bins = defaultdict(list)
    for img in images:
        defect_count = img['defects_merged']
        # Bin by groups of 20 defects
        bin_key = defect_count // 20
        bins[bin_key].append(img)

    train_set = []
    val_set = []
    test_set = []

    # Split each bin proportionally
    for bin_images in bins.values():
        random.shuffle(bin_images)
        n = len(bin_images)

        n_train = int(n * train_ratio)
        n_val = int(n * val_ratio)

        train_set.extend(bin_images[:n_train])
        val_set.extend(bin_images[n_train:n_train + n_val])
        test_set.extend(bin_images[n_train + n_val:])

    # Final shuffle
    random.shuffle(train_set)
    random.shuffle(val_set)
    random.shuffle(test_set)

    return train_set, val_set, test_set


def create_yolo_dataset(
    input_json: Path,
    output_dir: Path,
    train_ratio: float = 0.8,
    val_ratio: float = 0.15,
    test_ratio: float = 0.05,
    seed: int = 42
):
    """Convert VLM annotations to YOLO dataset format."""

    # Load annotations
    print(f"Loading annotations from {input_json}...")
    with open(input_json) as f:
        data = json.load(f)

    images = data['images']
    print(f"Loaded {len(images)} images with {data['total_defects']} defects")

    # Split dataset
    print(f"\nSplitting dataset (train={train_ratio}, val={val_ratio}, test={test_ratio})...")
    train_images, val_images, test_images = split_dataset(
        images, train_ratio, val_ratio, test_ratio, seed
    )

    print(f"  Train: {len(train_images)} images")
    print(f"  Val:   {len(val_images)} images")
    print(f"  Test:  {len(test_images)} images")

    # Create directory structure
    output_dir.mkdir(parents=True, exist_ok=True)

    for split in ['train', 'val', 'test']:
        (output_dir / 'images' / split).mkdir(parents=True, exist_ok=True)
        (output_dir / 'labels' / split).mkdir(parents=True, exist_ok=True)

    # Process each split
    splits = {
        'train': train_images,
        'val': val_images,
        'test': test_images
    }

    stats = defaultdict(lambda: {'images': 0, 'defects': 0, 'class_counts': defaultdict(int)})

    for split_name, split_images in splits.items():
        print(f"\nProcessing {split_name} split...")

        for img_data in split_images:
            # Copy image
            src_path = Path(img_data['image_path'])
            img_name = img_data['image_name']
            dst_path = output_dir / 'images' / split_name / img_name

            if src_path.exists():
                shutil.copy2(src_path, dst_path)
            else:
                print(f"  Warning: Image not found: {src_path}")
                continue

            # Create annotation file
            label_lines = create_yolo_annotation(img_data)
            label_path = output_dir / 'labels' / split_name / (src_path.stem + '.txt')

            with open(label_path, 'w') as f:
                f.write('\n'.join(label_lines))

            # Update stats
            stats[split_name]['images'] += 1
            stats[split_name]['defects'] += len(label_lines)

            for line in label_lines:
                class_id = int(line.split()[0])
                stats[split_name]['class_counts'][class_id] += 1

    # Create data.yaml
    yaml_content = f"""# Comic Grader Dataset Configuration
# Generated from {input_json.name}

# Dataset paths (relative to this file)
path: {output_dir.absolute()}
train: images/train
val: images/val
test: images/test

# Number of classes
nc: {len(DEFECT_CLASSES)}

# Class names (order matters - must match class IDs)
names:
"""

    # Add class names in order
    for defect_type, class_id in sorted(DEFECT_CLASSES.items(), key=lambda x: x[1]):
        yaml_content += f"  {class_id}: {defect_type}\n"

    yaml_path = output_dir / 'data.yaml'
    with open(yaml_path, 'w') as f:
        f.write(yaml_content)

    print(f"\nCreated data.yaml at {yaml_path}")

    # Print statistics
    print("\n" + "="*60)
    print("DATASET STATISTICS")
    print("="*60)

    for split_name in ['train', 'val', 'test']:
        split_stats = stats[split_name]
        print(f"\n{split_name.upper()}:")
        print(f"  Images: {split_stats['images']}")
        print(f"  Defects: {split_stats['defects']}")
        print(f"  Avg defects/image: {split_stats['defects'] / split_stats['images']:.1f}")

        # Top 5 classes
        top_classes = sorted(split_stats['class_counts'].items(), key=lambda x: x[1], reverse=True)[:5]
        print(f"  Top 5 classes:")
        for class_id, count in top_classes:
            class_name = [k for k, v in DEFECT_CLASSES.items() if v == class_id][0]
            print(f"    {class_name}: {count}")

    print("\n" + "="*60)
    print(f"Dataset ready for YOLO training at: {output_dir}")
    print("="*60)


def main():
    parser = argparse.ArgumentParser(
        description="Convert VLM annotations to YOLO format",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Example:
    python scripts/convert_vlm_to_yolo.py \\
        --input data/vlm_annotations_final_411.json \\
        --output data/yolo_dataset \\
        --train-split 0.8 \\
        --val-split 0.15 \\
        --test-split 0.05
        """
    )

    parser.add_argument(
        '--input',
        type=Path,
        required=True,
        help='Input JSON file with VLM annotations'
    )

    parser.add_argument(
        '--output',
        type=Path,
        required=True,
        help='Output directory for YOLO dataset'
    )

    parser.add_argument(
        '--train-split',
        type=float,
        default=0.8,
        help='Training set ratio (default: 0.8)'
    )

    parser.add_argument(
        '--val-split',
        type=float,
        default=0.15,
        help='Validation set ratio (default: 0.15)'
    )

    parser.add_argument(
        '--test-split',
        type=float,
        default=0.05,
        help='Test set ratio (default: 0.05)'
    )

    parser.add_argument(
        '--seed',
        type=int,
        default=42,
        help='Random seed for reproducible splits (default: 42)'
    )

    args = parser.parse_args()

    # Validate splits sum to 1.0
    total = args.train_split + args.val_split + args.test_split
    if abs(total - 1.0) > 0.01:
        parser.error(f"Split ratios must sum to 1.0 (got {total})")

    create_yolo_dataset(
        input_json=args.input,
        output_dir=args.output,
        train_ratio=args.train_split,
        val_ratio=args.val_split,
        test_ratio=args.test_split,
        seed=args.seed
    )


if __name__ == '__main__':
    main()
