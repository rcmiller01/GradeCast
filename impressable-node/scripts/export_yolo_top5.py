"""
Export VLM annotations to YOLO format - TOP 5 CLASSES ONLY.

Filters to only the 5 most common defect types for initial training.
"""

import json
import shutil
from pathlib import Path
from datetime import datetime
from PIL import Image
from typing import Dict, List


# TOP 5 defect classes (most common in VLM v2 annotations)
TOP_5_CLASSES = [
    "corner_crease",   # 506 instances
    "corner_chip",     # 397 instances
    "spine_stress",    # 310 instances
    "surface_crease",  # 248 instances
    "edge_crease",     # 163 instances
]

# Category name -> YOLO class ID
CATEGORY_TO_CLASS = {name: idx for idx, name in enumerate(TOP_5_CLASSES)}


def export_to_yolo_top5(
    coco_annotations_path: Path,
    images_dir: Path,
    output_dir: Path,
    train_split: float = 0.8
):
    """
    Export COCO annotations to YOLO format, filtering to top 5 classes only.
    """
    print("="*70)
    print("YOLO DATASET EXPORT - TOP 5 CLASSES")
    print("="*70)
    print(f"Classes: {TOP_5_CLASSES}")
    
    # Load COCO annotations
    with open(coco_annotations_path, 'r', encoding='utf-8') as f:
        coco = json.load(f)
    
    print(f"Loaded {len(coco['images'])} images, {len(coco['annotations'])} total annotations")
    
    # Build category ID -> name mapping
    cat_id_to_name = {cat['id']: cat['name'] for cat in coco.get('categories', [])}
    
    # Filter annotations to top 5 classes
    filtered_annos = []
    for anno in coco['annotations']:
        cat_name = cat_id_to_name.get(anno['category_id'], '')
        if cat_name in TOP_5_CLASSES:
            anno['_class_name'] = cat_name
            filtered_annos.append(anno)
    
    print(f"Filtered to {len(filtered_annos)} annotations in top 5 classes")
    
    # Group annotations by image
    annos_by_image = {}
    for anno in filtered_annos:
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
    
    # Process images that have annotations
    images_with_annos = [img for img in coco['images'] if img['id'] in annos_by_image]
    processed = 0
    skipped = 0
    split_idx = int(len(images_with_annos) * train_split)
    
    print(f"Processing {len(images_with_annos)} images with annotations...")
    
    for idx, img_info in enumerate(images_with_annos):
        img_id = img_info['id']
        filename = img_info['file_name']
        
        # Find image file
        img_path = images_dir / filename
        if not img_path.exists():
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
            skipped += 1
            continue
        
        # Create YOLO label file
        label_path = dest_labels / f"{Path(filename).stem}.txt"
        
        annotations = annos_by_image.get(img_id, [])
        yolo_lines = []
        
        for anno in annotations:
            cat_name = anno['_class_name']
            yolo_class = CATEGORY_TO_CLASS[cat_name]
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
        
        with open(label_path, 'w') as f:
            f.write('\n'.join(yolo_lines))
        
        processed += 1
        
        if processed % 50 == 0:
            print(f"  Processed {processed} images...")
    
    # Create data.yaml
    data_yaml = f"""# YOLO Training Dataset - TOP 5 CLASSES
# Generated: {datetime.now().isoformat()}
# Source: {coco_annotations_path.name}

path: {output_dir.absolute()}
train: train/images
val: val/images

nc: {len(TOP_5_CLASSES)}
names: {TOP_5_CLASSES}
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
    print(f"Classes: {TOP_5_CLASSES}")
    print(f"\nOutput: {output_dir}")
    
    return output_dir


if __name__ == "__main__":
    import argparse
    
    parser = argparse.ArgumentParser(description="Export COCO to YOLO format (top 5 classes)")
    parser.add_argument("--input", type=str, default="data/vlm_annotations_v2.json")
    parser.add_argument("--images", type=str, default="data/test_images")
    parser.add_argument("--output", type=str, default="data/yolo_dataset_top5")
    parser.add_argument("--split", type=float, default=0.8)
    
    args = parser.parse_args()
    
    export_to_yolo_top5(
        coco_annotations_path=Path(args.input),
        images_dir=Path(args.images),
        output_dir=Path(args.output),
        train_split=args.split
    )
