"""
Export VLM annotations to YOLO training format.

Converts COCO-format annotations to YOLO format for training YOLOv8.
"""

import json
import shutil
from pathlib import Path
from datetime import datetime
from PIL import Image
from typing import Dict, List


# Defect category mapping (id -> name)
CATEGORY_MAPPING = {
    1: "corner_crease",
    2: "edge_crease", 
    3: "surface_crease",
    4: "corner_chip",
    5: "edge_chip",
    6: "surface_chip",
    7: "spine_stress",
    8: "spine_split",
    9: "spine_roll",
    10: "color_fade",
    11: "sun_damage",
    12: "water_damage",
    13: "stain",
    14: "dirt",
    15: "writing",
    16: "tear",
    17: "hole",
    18: "missing_piece",
    19: "restoration",
    # Skip official_grade (20) - not a defect
}


def export_to_yolo(
    coco_annotations_path: Path,
    images_dir: Path,
    output_dir: Path,
    train_split: float = 0.8
):
    """
    Export COCO annotations to YOLO format.
    
    Args:
        coco_annotations_path: Path to COCO JSON file
        images_dir: Directory containing source images
        output_dir: Output directory for YOLO dataset
        train_split: Fraction for training (rest is validation)
    """
    print("="*70)
    print("YOLO DATASET EXPORT")
    print("="*70)
    
    # Load COCO annotations
    with open(coco_annotations_path, 'r', encoding='utf-8') as f:
        coco = json.load(f)
    
    print(f"Loaded {len(coco['images'])} images, {len(coco['annotations'])} annotations")
    
    # Build category name -> YOLO class ID mapping
    # Filter out official_grade and unknown categories
    category_to_class = {}
    class_names = []
    class_id = 0
    
    for cat in coco.get('categories', []):
        cat_name = cat['name']
        if cat_name != 'official_grade' and cat_name in CATEGORY_MAPPING.values():
            category_to_class[cat['id']] = class_id
            class_names.append(cat_name)
            class_id += 1
    
    print(f"YOLO classes ({len(class_names)}): {class_names}")
    
    # Group annotations by image
    annos_by_image = {}
    for anno in coco['annotations']:
        img_id = anno['image_id']
        if img_id not in annos_by_image:
            annos_by_image[img_id] = []
        annos_by_image[img_id].append(anno)
    
    # Create output directories
    train_images = output_dir / "train" / "images"
    train_labels = output_dir / "train" / "labels"
    val_images = output_dir / "val" / "images"
    val_labels = output_dir / "val" / "labels"
    
    for d in [train_images, train_labels, val_images, val_labels]:
        d.mkdir(parents=True, exist_ok=True)
    
    # Process images
    processed = 0
    skipped = 0
    split_idx = int(len(coco['images']) * train_split)
    
    for idx, img_info in enumerate(coco['images']):
        img_id = img_info['id']
        filename = img_info['file_name']
        
        # Find image file
        img_path = images_dir / filename
        if not img_path.exists():
            # Try searching recursively
            matches = list(images_dir.rglob(filename))
            if matches:
                img_path = matches[0]
            else:
                skipped += 1
                continue
        
        # Determine train/val split
        if idx < split_idx:
            dest_images = train_images
            dest_labels = train_labels
        else:
            dest_images = val_images
            dest_labels = val_labels
        
        # Copy image
        dest_img_path = dest_images / filename
        if not dest_img_path.exists():
            shutil.copy2(img_path, dest_img_path)
        
        # Get image dimensions
        try:
            with Image.open(img_path) as img:
                img_width, img_height = img.size
        except Exception as e:
            print(f"  [SKIP] Cannot read {filename}: {e}")
            skipped += 1
            continue
        
        # Create YOLO label file
        label_path = dest_labels / f"{Path(filename).stem}.txt"
        
        annotations = annos_by_image.get(img_id, [])
        yolo_lines = []
        
        for anno in annotations:
            cat_id = anno['category_id']
            
            # Skip if not in our class mapping
            if cat_id not in category_to_class:
                continue
            
            yolo_class = category_to_class[cat_id]
            bbox = anno.get('bbox', [0, 0, 0, 0])
            
            # COCO bbox: [x, y, width, height] (absolute)
            # YOLO bbox: [x_center, y_center, width, height] (normalized 0-1)
            x, y, w, h = bbox
            
            x_center = (x + w / 2) / img_width
            y_center = (y + h / 2) / img_height
            w_norm = w / img_width
            h_norm = h / img_height
            
            # Clamp to valid range
            x_center = max(0, min(1, x_center))
            y_center = max(0, min(1, y_center))
            w_norm = max(0.001, min(1, w_norm))
            h_norm = max(0.001, min(1, h_norm))
            
            yolo_lines.append(f"{yolo_class} {x_center:.6f} {y_center:.6f} {w_norm:.6f} {h_norm:.6f}")
        
        # Write label file (even if empty - YOLO needs it)
        with open(label_path, 'w') as f:
            f.write('\n'.join(yolo_lines))
        
        processed += 1
        
        if processed % 50 == 0:
            print(f"  Processed {processed} images...")
    
    # Create data.yaml
    data_yaml = f"""# YOLO Training Dataset
# Generated: {datetime.now().isoformat()}
# Source: {coco_annotations_path.name}

path: {output_dir.absolute()}
train: train/images
val: val/images

nc: {len(class_names)}
names: {class_names}
"""
    
    with open(output_dir / "data.yaml", 'w') as f:
        f.write(data_yaml)
    
    print("\n" + "="*70)
    print("EXPORT COMPLETE")
    print("="*70)
    print(f"Processed: {processed} images")
    print(f"Skipped: {skipped} images")
    print(f"Train: {len(list(train_images.glob('*')))} images")
    print(f"Val: {len(list(val_images.glob('*')))} images")
    print(f"Classes: {len(class_names)}")
    print(f"\nOutput: {output_dir}")
    print(f"Config: {output_dir / 'data.yaml'}")
    
    return output_dir


if __name__ == "__main__":
    import argparse
    
    parser = argparse.ArgumentParser(description="Export COCO to YOLO format")
    parser.add_argument("--input", type=str, default="data/vlm_annotations_v2.json",
                        help="Input COCO annotations file")
    parser.add_argument("--images", type=str, default="data/test_images",
                        help="Directory containing images")
    parser.add_argument("--output", type=str, default="data/yolo_dataset",
                        help="Output directory for YOLO dataset")
    parser.add_argument("--split", type=float, default=0.8,
                        help="Train/val split ratio")
    
    args = parser.parse_args()
    
    export_to_yolo(
        coco_annotations_path=Path(args.input),
        images_dir=Path(args.images),
        output_dir=Path(args.output),
        train_split=args.split
    )
