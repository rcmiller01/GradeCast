#!/usr/bin/env python3
"""
Convert GPT-4o SAHI annotations to YOLO format.

Reads the JSON annotations from GPT-4o SAHI pipeline and converts to:
- YOLO text files (one per image)
- data.yaml configuration file
- Train/val split

Output structure:
    data/yolo_dataset/
        images/
            train/
            val/
        labels/
            train/
            val/
        data.yaml

Usage:
    poetry run python scripts/convert_to_yolo.py \
        --input data/vlm_annotations_gpt4o_sahi_full.json \
        --output data/yolo_dataset \
        --val-split 0.15
"""

import argparse
import json
import shutil
import random
from pathlib import Path
from typing import List, Dict, Any, Tuple

# Defect class mapping (order matters - becomes class IDs)
DEFECT_CLASSES = [
    "spine_stress",
    "spine_roll",
    "spine_tick",
    "corner_crease",
    "surface_crease",
    "surface_dirt",
    "color_loss",
    "tear",
    "chip_out",
    "water_damage",
    "writing",
    "tape"
]

CLASS_TO_ID = {cls: idx for idx, cls in enumerate(DEFECT_CLASSES)}


def convert_bbox_to_yolo(
    bbox: List[float],
    img_width: int,
    img_height: int
) -> Tuple[float, float, float, float]:
    """
    Convert [x1, y1, x2, y2] bbox to YOLO format [x_center, y_center, width, height].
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

    # Clamp to valid range
    x_center_norm = max(0.0, min(1.0, x_center_norm))
    y_center_norm = max(0.0, min(1.0, y_center_norm))
    width_norm = max(0.0, min(1.0, width_norm))
    height_norm = max(0.0, min(1.0, height_norm))

    return x_center_norm, y_center_norm, width_norm, height_norm


def convert_annotations_to_yolo(
    annotations_file: Path,
    output_dir: Path,
    images_dir: Path,
    val_split: float = 0.15,
    seed: int = 42
):
    """Convert GPT-4o SAHI annotations to YOLO format."""

    print(f"Loading annotations from: {annotations_file}")

    with open(annotations_file) as f:
        data = json.load(f)

    images_data = data.get("images", [])
    print(f"Found {len(images_data)} annotated images")

    # Create output directories
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    for split in ["train", "val"]:
        (output_dir / "images" / split).mkdir(parents=True, exist_ok=True)
        (output_dir / "labels" / split).mkdir(parents=True, exist_ok=True)

    # Split into train/val
    random.seed(seed)
    random.shuffle(images_data)

    val_count = int(len(images_data) * val_split)
    val_images = images_data[:val_count]
    train_images = images_data[val_count:]

    print(f"\nSplit: {len(train_images)} train, {len(val_images)} val")

    # Process each split
    for split, split_data in [("train", train_images), ("val", val_images)]:
        print(f"\nProcessing {split} split...")

        for img_data in split_data:
            image_name = img_data["image_name"]
            image_width = img_data["width"]
            image_height = img_data["height"]
            defects = img_data.get("defects", [])

            # Copy image
            src_image = images_dir / image_name
            dst_image = output_dir / "images" / split / image_name

            if src_image.exists():
                shutil.copy2(src_image, dst_image)
            else:
                print(f"  Warning: Image not found: {src_image}")
                continue

            # Create YOLO label file
            label_file = output_dir / "labels" / split / (Path(image_name).stem + ".txt")

            with open(label_file, "w") as f:
                for defect in defects:
                    defect_type = defect.get("type")
                    bbox = defect.get("bbox")

                    if not defect_type or not bbox:
                        continue

                    # Get class ID
                    class_id = CLASS_TO_ID.get(defect_type)
                    if class_id is None:
                        print(f"  Warning: Unknown defect type: {defect_type}")
                        continue

                    # Convert bbox to YOLO format
                    try:
                        x_center, y_center, width, height = convert_bbox_to_yolo(
                            bbox, image_width, image_height
                        )

                        # Write YOLO annotation line
                        f.write(f"{class_id} {x_center:.6f} {y_center:.6f} {width:.6f} {height:.6f}\n")
                    except Exception as e:
                        print(f"  Warning: Failed to convert bbox {bbox}: {e}")

    # Create data.yaml
    yaml_content = f"""# Comic Defect Detection Dataset
# Generated from GPT-4o SAHI annotations

path: {output_dir.absolute()}
train: images/train
val: images/val

# Number of classes
nc: {len(DEFECT_CLASSES)}

# Class names
names:
"""

    for idx, cls_name in enumerate(DEFECT_CLASSES):
        yaml_content += f"  {idx}: {cls_name}\n"

    yaml_file = output_dir / "data.yaml"
    with open(yaml_file, "w") as f:
        f.write(yaml_content)

    print(f"\nDataset created successfully!")
    print(f"  Output directory: {output_dir}")
    print(f"  Train images: {len(train_images)}")
    print(f"  Val images: {len(val_images)}")
    print(f"  Classes: {len(DEFECT_CLASSES)}")
    print(f"  Config file: {yaml_file}")


def main():
    parser = argparse.ArgumentParser(description="Convert GPT-4o SAHI annotations to YOLO format")
    parser.add_argument("--input", type=Path, required=True, help="Input JSON annotations file")
    parser.add_argument("--output", type=Path, default=Path("data/yolo_dataset"), help="Output directory")
    parser.add_argument("--images", type=Path, default=Path("data/test_images"), help="Source images directory")
    parser.add_argument("--val-split", type=float, default=0.15, help="Validation split ratio (default: 0.15)")
    parser.add_argument("--seed", type=int, default=42, help="Random seed for train/val split")

    args = parser.parse_args()

    convert_annotations_to_yolo(
        annotations_file=args.input,
        output_dir=args.output,
        images_dir=args.images,
        val_split=args.val_split,
        seed=args.seed
    )


if __name__ == "__main__":
    main()
