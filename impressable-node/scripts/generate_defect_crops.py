#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Defect Crop Generator - Phase 4 Implementation.

Generates isolated defect images cropped from full comic covers to emphasize
tiny objects in training. Creates a dataset of zoomed crops around each defect
with configurable padding, negative crops, and augmentation.

Usage:
    # Generate crops from COCO annotations
    poetry run python scripts/generate_defect_crops.py \
        --coco-json data/vlm_annotations_train_filtered.json \
        --images data/test_images \
        --output data/defect_crops

    # With augmentation
    poetry run python scripts/generate_defect_crops.py \
        --coco-json data/vlm_annotations_train_filtered.json \
        --images data/test_images \
        --output data/defect_crops \
        --augment \
        --negative-ratio 0.3
"""

import argparse
import json
import logging
import random
import shutil
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

# Add project root to path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


@dataclass
class CropConfig:
    """Configuration for defect crop generation."""
    
    # Crop sizing
    padding_factor: float = 2.0  # Crop size = bbox * padding_factor (2-4x recommended)
    min_crop_size: int = 64  # Minimum crop dimension
    max_crop_size: int = 640  # Maximum crop dimension
    
    # Output sizing
    output_size: Optional[int] = 256  # Resize crops to this size (None = keep original)
    maintain_aspect_ratio: bool = True
    
    # Negative sample generation
    generate_negatives: bool = True
    negative_ratio: float = 0.3  # Ratio of negative samples to positive
    negative_min_size: int = 64
    negative_max_size: int = 256
    
    # Augmentation
    augment: bool = False
    augment_multiplier: int = 4  # Number of augmented versions per crop
    
    # Quality control
    skip_small_defects: bool = False
    min_defect_area: int = 16  # Minimum defect area to include
    
    # Class balancing
    balance_classes: bool = False
    max_per_class: Optional[int] = None  # Maximum crops per class


@dataclass
class CropStats:
    """Statistics from crop generation."""
    
    total_crops: int = 0
    positive_crops: int = 0
    negative_crops: int = 0
    augmented_crops: int = 0
    skipped_small: int = 0
    skipped_oob: int = 0  # Out of bounds
    crops_per_class: Dict[str, int] = None
    
    def __post_init__(self):
        if self.crops_per_class is None:
            self.crops_per_class = {}
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'total_crops': self.total_crops,
            'positive_crops': self.positive_crops,
            'negative_crops': self.negative_crops,
            'augmented_crops': self.augmented_crops,
            'skipped_small': self.skipped_small,
            'skipped_oob': self.skipped_oob,
            'crops_per_class': self.crops_per_class
        }


def load_coco_annotations(coco_json_path: Path) -> Tuple[Dict, Dict, List]:
    """
    Load COCO format annotations.
    
    Returns:
        Tuple of (images_dict, categories_dict, annotations_list)
    """
    with open(coco_json_path, 'r') as f:
        coco_data = json.load(f)
    
    images = {img['id']: img for img in coco_data['images']}
    categories = {cat['id']: cat['name'] for cat in coco_data['categories']}
    annotations = coco_data['annotations']
    
    return images, categories, annotations


def calculate_crop_region(
    bbox: List[float],
    img_width: int,
    img_height: int,
    config: CropConfig
) -> Optional[Tuple[int, int, int, int]]:
    """
    Calculate crop region around a bounding box with padding.
    
    Args:
        bbox: COCO format bbox [x, y, width, height]
        img_width: Image width
        img_height: Image height
        config: Crop configuration
        
    Returns:
        Crop region (x1, y1, x2, y2) or None if invalid
    """
    x, y, w, h = bbox
    
    # Calculate center
    cx = x + w / 2
    cy = y + h / 2
    
    # Calculate padded size
    crop_w = w * config.padding_factor
    crop_h = h * config.padding_factor
    
    # Ensure minimum size
    crop_w = max(crop_w, config.min_crop_size)
    crop_h = max(crop_h, config.min_crop_size)
    
    # Cap at maximum size
    crop_w = min(crop_w, config.max_crop_size)
    crop_h = min(crop_h, config.max_crop_size)
    
    # Calculate crop coordinates
    x1 = int(cx - crop_w / 2)
    y1 = int(cy - crop_h / 2)
    x2 = int(cx + crop_w / 2)
    y2 = int(cy + crop_h / 2)
    
    # Adjust if out of bounds
    if x1 < 0:
        shift = -x1
        x1 = 0
        x2 = min(x2 + shift, img_width)
    if y1 < 0:
        shift = -y1
        y1 = 0
        y2 = min(y2 + shift, img_height)
    if x2 > img_width:
        shift = x2 - img_width
        x2 = img_width
        x1 = max(x1 - shift, 0)
    if y2 > img_height:
        shift = y2 - img_height
        y2 = img_height
        y1 = max(y1 - shift, 0)
    
    # Validate
    if x2 - x1 < config.min_crop_size or y2 - y1 < config.min_crop_size:
        return None
    
    return (x1, y1, x2, y2)


def transform_bbox_to_crop(
    original_bbox: List[float],
    crop_region: Tuple[int, int, int, int],
    output_size: Optional[int] = None
) -> List[float]:
    """
    Transform bbox coordinates from original image to crop coordinates.
    
    Args:
        original_bbox: COCO format bbox [x, y, width, height]
        crop_region: Crop region (x1, y1, x2, y2)
        output_size: If crop is resized, the output size
        
    Returns:
        Transformed bbox in COCO format
    """
    x, y, w, h = original_bbox
    crop_x1, crop_y1, crop_x2, crop_y2 = crop_region
    crop_w = crop_x2 - crop_x1
    crop_h = crop_y2 - crop_y1
    
    # Transform to crop coordinates
    new_x = x - crop_x1
    new_y = y - crop_y1
    
    # Scale if output size is specified
    if output_size:
        scale_x = output_size / crop_w
        scale_y = output_size / crop_h
        new_x *= scale_x
        new_y *= scale_y
        w *= scale_x
        h *= scale_y
    
    return [new_x, new_y, w, h]


def generate_negative_crop(
    img_width: int,
    img_height: int,
    existing_bboxes: List[List[float]],
    config: CropConfig,
    max_attempts: int = 50
) -> Optional[Tuple[int, int, int, int]]:
    """
    Generate a random crop region that doesn't overlap with existing defects.
    
    Args:
        img_width: Image width
        img_height: Image height
        existing_bboxes: List of existing defect bboxes
        config: Crop configuration
        max_attempts: Maximum attempts to find non-overlapping region
        
    Returns:
        Crop region (x1, y1, x2, y2) or None if no valid region found
    """
    for _ in range(max_attempts):
        # Random size
        size = random.randint(config.negative_min_size, config.negative_max_size)
        
        # Random position
        if size >= img_width or size >= img_height:
            continue
            
        x1 = random.randint(0, img_width - size)
        y1 = random.randint(0, img_height - size)
        x2 = x1 + size
        y2 = y1 + size
        
        # Check overlap with existing defects
        overlaps = False
        for bbox in existing_bboxes:
            bx, by, bw, bh = bbox
            bx2, by2 = bx + bw, by + bh
            
            # Check for intersection
            if not (x2 <= bx or x1 >= bx2 or y2 <= by or y1 >= by2):
                overlaps = True
                break
        
        if not overlaps:
            return (x1, y1, x2, y2)
    
    return None


def apply_augmentations(
    image: np.ndarray,
    bbox: List[float],
    num_augmentations: int = 4
) -> List[Tuple[np.ndarray, List[float]]]:
    """
    Apply augmentations to a crop.
    
    Args:
        image: Cropped image (numpy array)
        bbox: Transformed bbox in crop coordinates
        num_augmentations: Number of augmented versions to generate
        
    Returns:
        List of (augmented_image, transformed_bbox) tuples
    """
    try:
        import albumentations as A
    except ImportError:
        logger.warning("albumentations not installed, skipping augmentation")
        return []
    
    augmented = []
    h, w = image.shape[:2]
    
    # Define augmentation pipeline
    transform = A.Compose([
        A.HorizontalFlip(p=0.5),
        A.VerticalFlip(p=0.5),
        A.Rotate(limit=15, p=0.5),
        A.RandomBrightnessContrast(brightness_limit=0.2, contrast_limit=0.2, p=0.5),
        A.HueSaturationValue(hue_shift_limit=10, sat_shift_limit=20, val_shift_limit=20, p=0.5),
        A.GaussNoise(var_limit=(10, 50), p=0.3),
        A.GaussianBlur(blur_limit=3, p=0.3),
    ], bbox_params=A.BboxParams(format='coco', label_fields=['category_ids']))
    
    for _ in range(num_augmentations):
        try:
            # Albumentations expects bboxes in specific format
            result = transform(
                image=image,
                bboxes=[bbox],
                category_ids=[0]
            )
            
            aug_image = result['image']
            aug_bboxes = result['bboxes']
            
            if aug_bboxes:
                augmented.append((aug_image, list(aug_bboxes[0])))
        except Exception as e:
            logger.debug(f"Augmentation failed: {e}")
            continue
    
    return augmented


def generate_defect_crops(
    coco_json_path: Path,
    image_dir: Path,
    output_dir: Path,
    config: CropConfig = None,
    split: str = "train"
) -> CropStats:
    """
    Generate defect crops from COCO annotations.
    
    Args:
        coco_json_path: Path to COCO JSON annotations
        image_dir: Directory containing source images
        output_dir: Output directory for crops
        config: Crop configuration
        split: Dataset split name
        
    Returns:
        CropStats with generation statistics
    """
    try:
        import cv2
    except ImportError:
        raise ImportError("opencv-python required. Install with: poetry install --extras training")
    
    config = config or CropConfig()
    stats = CropStats()
    
    logger.info("="*80)
    logger.info("DEFECT CROP GENERATION")
    logger.info("="*80)
    logger.info(f"Source: {coco_json_path}")
    logger.info(f"Images: {image_dir}")
    logger.info(f"Output: {output_dir}")
    logger.info(f"Padding factor: {config.padding_factor}x")
    
    # Load annotations
    images, categories, annotations = load_coco_annotations(coco_json_path)
    logger.info(f"Loaded {len(images)} images, {len(annotations)} annotations")
    
    # Group annotations by image
    anns_by_image = defaultdict(list)
    for ann in annotations:
        anns_by_image[ann['image_id']].append(ann)
    
    # Create output directories
    crop_images_dir = output_dir / split / "images"
    crop_labels_dir = output_dir / split / "labels"
    crop_images_dir.mkdir(parents=True, exist_ok=True)
    crop_labels_dir.mkdir(parents=True, exist_ok=True)
    
    # Track class counts for balancing
    class_counts = defaultdict(int)
    
    # COCO output for crops
    crop_coco = {
        'images': [],
        'annotations': [],
        'categories': [{'id': i+1, 'name': name} for i, name in enumerate(sorted(set(categories.values())))]
    }
    
    # Map category names to new IDs
    name_to_new_id = {cat['name']: cat['id'] for cat in crop_coco['categories']}
    
    crop_id = 0
    ann_id = 0
    
    try:
        from tqdm import tqdm
        image_iter = tqdm(images.items(), desc="Processing images")
    except ImportError:
        image_iter = images.items()
    
    for img_id, img_meta in image_iter:
        img_path = image_dir / img_meta['file_name']
        if not img_path.exists():
            logger.warning(f"Image not found: {img_path}")
            continue
        
        # Load image
        img = cv2.imread(str(img_path))
        if img is None:
            logger.warning(f"Failed to load: {img_path}")
            continue
        
        img_height, img_width = img.shape[:2]
        image_anns = anns_by_image.get(img_id, [])
        
        # Get all bboxes for negative sampling
        all_bboxes = [ann['bbox'] for ann in image_anns]
        
        # Process each defect
        for ann in image_anns:
            bbox = ann['bbox']
            category_name = categories[ann['category_id']]
            
            # Skip small defects if configured
            defect_area = bbox[2] * bbox[3]
            if config.skip_small_defects and defect_area < config.min_defect_area:
                stats.skipped_small += 1
                continue
            
            # Class balancing
            if config.balance_classes and config.max_per_class:
                if class_counts[category_name] >= config.max_per_class:
                    continue
            
            # Calculate crop region
            crop_region = calculate_crop_region(bbox, img_width, img_height, config)
            if crop_region is None:
                stats.skipped_oob += 1
                continue
            
            x1, y1, x2, y2 = crop_region
            
            # Extract crop
            crop = img[y1:y2, x1:x2].copy()
            
            # Resize if configured
            if config.output_size:
                crop = cv2.resize(crop, (config.output_size, config.output_size))
                crop_h, crop_w = config.output_size, config.output_size
            else:
                crop_h, crop_w = crop.shape[:2]
            
            # Transform bbox to crop coordinates
            transformed_bbox = transform_bbox_to_crop(bbox, crop_region, config.output_size)
            
            # Save crop
            crop_filename = f"{Path(img_meta['file_name']).stem}_crop{crop_id:06d}.jpg"
            crop_path = crop_images_dir / crop_filename
            cv2.imwrite(str(crop_path), crop)
            
            # Create YOLO label (class_id cx cy w h - normalized)
            new_category_id = name_to_new_id[category_name]
            cx = (transformed_bbox[0] + transformed_bbox[2] / 2) / crop_w
            cy = (transformed_bbox[1] + transformed_bbox[3] / 2) / crop_h
            nw = transformed_bbox[2] / crop_w
            nh = transformed_bbox[3] / crop_h
            
            # Clamp values to valid range
            cx = max(0, min(1, cx))
            cy = max(0, min(1, cy))
            nw = max(0, min(1, nw))
            nh = max(0, min(1, nh))
            
            label_path = crop_labels_dir / f"{Path(crop_filename).stem}.txt"
            with open(label_path, 'w') as f:
                f.write(f"{new_category_id - 1} {cx:.6f} {cy:.6f} {nw:.6f} {nh:.6f}\n")
            
            # Add to COCO output
            crop_coco['images'].append({
                'id': crop_id,
                'file_name': crop_filename,
                'width': crop_w,
                'height': crop_h,
                'source_image': img_meta['file_name']
            })
            
            crop_coco['annotations'].append({
                'id': ann_id,
                'image_id': crop_id,
                'category_id': new_category_id,
                'bbox': transformed_bbox,
                'area': transformed_bbox[2] * transformed_bbox[3],
                'iscrowd': 0
            })
            
            stats.positive_crops += 1
            stats.total_crops += 1
            class_counts[category_name] += 1
            crop_id += 1
            ann_id += 1
            
            # Generate augmented versions
            if config.augment:
                augmented = apply_augmentations(crop, transformed_bbox, config.augment_multiplier)
                
                for aug_img, aug_bbox in augmented:
                    aug_filename = f"{Path(img_meta['file_name']).stem}_crop{crop_id:06d}_aug.jpg"
                    aug_path = crop_images_dir / aug_filename
                    cv2.imwrite(str(aug_path), aug_img)
                    
                    # YOLO label for augmented
                    cx = (aug_bbox[0] + aug_bbox[2] / 2) / crop_w
                    cy = (aug_bbox[1] + aug_bbox[3] / 2) / crop_h
                    nw = aug_bbox[2] / crop_w
                    nh = aug_bbox[3] / crop_h
                    
                    aug_label_path = crop_labels_dir / f"{Path(aug_filename).stem}.txt"
                    with open(aug_label_path, 'w') as f:
                        f.write(f"{new_category_id - 1} {cx:.6f} {cy:.6f} {nw:.6f} {nh:.6f}\n")
                    
                    stats.augmented_crops += 1
                    stats.total_crops += 1
                    crop_id += 1
        
        # Generate negative samples
        if config.generate_negatives and all_bboxes:
            num_negatives = int(len(image_anns) * config.negative_ratio)
            
            for _ in range(num_negatives):
                neg_region = generate_negative_crop(img_width, img_height, all_bboxes, config)
                
                if neg_region:
                    x1, y1, x2, y2 = neg_region
                    neg_crop = img[y1:y2, x1:x2].copy()
                    
                    if config.output_size:
                        neg_crop = cv2.resize(neg_crop, (config.output_size, config.output_size))
                    
                    # Save negative crop
                    neg_filename = f"{Path(img_meta['file_name']).stem}_neg{crop_id:06d}.jpg"
                    neg_path = crop_images_dir / neg_filename
                    cv2.imwrite(str(neg_path), neg_crop)
                    
                    # Empty label file for negative
                    neg_label_path = crop_labels_dir / f"{Path(neg_filename).stem}.txt"
                    neg_label_path.touch()
                    
                    stats.negative_crops += 1
                    stats.total_crops += 1
                    crop_id += 1
    
    stats.crops_per_class = dict(class_counts)
    
    # Save COCO annotations for crops
    coco_output_path = output_dir / f"{split}_crops.json"
    with open(coco_output_path, 'w') as f:
        json.dump(crop_coco, f, indent=2)
    
    # Create dataset YAML
    yaml_content = f"""# Defect Crops Dataset
# Generated: {datetime.now().isoformat()}
# Source: {coco_json_path.name}

path: {output_dir.absolute()}
train: {split}/images
val: {split}/images

nc: {len(crop_coco['categories'])}
names: {[cat['name'] for cat in crop_coco['categories']]}
"""
    
    yaml_path = output_dir / "defect_crops.yaml"
    with open(yaml_path, 'w') as f:
        f.write(yaml_content)
    
    # Print summary
    print("\n" + "="*80)
    print("CROP GENERATION COMPLETE")
    print("="*80)
    print(f"\nTotal crops generated: {stats.total_crops}")
    print(f"  Positive crops: {stats.positive_crops}")
    print(f"  Negative crops: {stats.negative_crops}")
    print(f"  Augmented crops: {stats.augmented_crops}")
    print(f"  Skipped (small): {stats.skipped_small}")
    print(f"  Skipped (out of bounds): {stats.skipped_oob}")
    
    print("\nCrops per class:")
    for cls, count in sorted(stats.crops_per_class.items(), key=lambda x: -x[1]):
        print(f"  {cls}: {count}")
    
    print(f"\nOutput directory: {output_dir}")
    print(f"Dataset YAML: {yaml_path}")
    print(f"COCO annotations: {coco_output_path}")
    
    return stats


def create_combined_dataset(
    full_image_dir: Path,
    full_image_yaml: Path,
    crops_dir: Path,
    crops_yaml: Path,
    output_dir: Path,
    crop_weight: float = 0.5
) -> Path:
    """
    Combine full image dataset with defect crops dataset.
    
    Args:
        full_image_dir: Directory with full image YOLO dataset
        full_image_yaml: YAML config for full images
        crops_dir: Directory with crops YOLO dataset  
        crops_yaml: YAML config for crops
        output_dir: Output directory for combined dataset
        crop_weight: Weight for crop sampling (0.5 = equal weight)
        
    Returns:
        Path to combined dataset YAML
    """
    import yaml
    
    output_dir.mkdir(parents=True, exist_ok=True)
    
    # Load both YAML configs
    with open(full_image_yaml, 'r') as f:
        full_config = yaml.safe_load(f)
    
    with open(crops_yaml, 'r') as f:
        crops_config = yaml.safe_load(f)
    
    # Verify class compatibility
    full_classes = set(full_config.get('names', []))
    crop_classes = set(crops_config.get('names', []))
    
    if full_classes != crop_classes:
        logger.warning(f"Class mismatch: full={full_classes}, crops={crop_classes}")
        # Use union of classes
        all_classes = sorted(full_classes | crop_classes)
    else:
        all_classes = full_config['names']
    
    # Create symlinks to both datasets
    combined_train = output_dir / "train" / "images"
    combined_labels = output_dir / "train" / "labels"
    combined_train.mkdir(parents=True, exist_ok=True)
    combined_labels.mkdir(parents=True, exist_ok=True)
    
    # Link full images
    full_images = Path(full_config['path']) / full_config['train']
    full_labels = Path(full_config['path']) / full_config['train'].replace('images', 'labels')
    
    for img in full_images.glob('*'):
        if img.is_file():
            dest = combined_train / f"full_{img.name}"
            if not dest.exists():
                shutil.copy2(img, dest)
    
    for lbl in full_labels.glob('*.txt'):
        dest = combined_labels / f"full_{lbl.name}"
        if not dest.exists():
            shutil.copy2(lbl, dest)
    
    # Link crop images
    crop_images = Path(crops_config['path']) / crops_config['train']
    crop_labels = Path(crops_config['path']) / crops_config['train'].replace('images', 'labels')
    
    for img in crop_images.glob('*'):
        if img.is_file():
            dest = combined_train / f"crop_{img.name}"
            if not dest.exists():
                shutil.copy2(img, dest)
    
    for lbl in crop_labels.glob('*.txt'):
        dest = combined_labels / f"crop_{lbl.name}"
        if not dest.exists():
            shutil.copy2(lbl, dest)
    
    # Create combined YAML
    combined_yaml = {
        'path': str(output_dir.absolute()),
        'train': 'train/images',
        'val': str(Path(full_config['path']) / full_config.get('val', 'val/images')),
        'nc': len(all_classes),
        'names': all_classes
    }
    
    yaml_path = output_dir / "combined.yaml"
    with open(yaml_path, 'w') as f:
        yaml.dump(combined_yaml, f, default_flow_style=False)
    
    logger.info(f"Combined dataset created at: {output_dir}")
    logger.info(f"Dataset YAML: {yaml_path}")
    
    return yaml_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate defect crops for training")
    
    parser.add_argument("--coco-json", type=Path, required=True, help="COCO JSON annotations")
    parser.add_argument("--images", type=Path, required=True, help="Source image directory")
    parser.add_argument("--output", type=Path, default=PROJECT_ROOT / "data/defect_crops", help="Output directory")
    parser.add_argument("--split", type=str, default="train", help="Split name")
    
    # Crop settings
    parser.add_argument("--padding", type=float, default=2.5, help="Padding factor (2-4x recommended)")
    parser.add_argument("--output-size", type=int, default=256, help="Output crop size (0 for original)")
    parser.add_argument("--min-crop", type=int, default=64, help="Minimum crop size")
    parser.add_argument("--max-crop", type=int, default=640, help="Maximum crop size")
    
    # Negative samples
    parser.add_argument("--negatives", action="store_true", help="Generate negative samples")
    parser.add_argument("--negative-ratio", type=float, default=0.3, help="Negative sample ratio")
    
    # Augmentation
    parser.add_argument("--augment", action="store_true", help="Apply augmentation")
    parser.add_argument("--aug-multiplier", type=int, default=4, help="Augmentation multiplier")
    
    # Filtering
    parser.add_argument("--min-area", type=int, default=16, help="Minimum defect area")
    parser.add_argument("--max-per-class", type=int, default=None, help="Maximum crops per class")
    
    args = parser.parse_args()
    
    config = CropConfig(
        padding_factor=args.padding,
        output_size=args.output_size if args.output_size > 0 else None,
        min_crop_size=args.min_crop,
        max_crop_size=args.max_crop,
        generate_negatives=args.negatives,
        negative_ratio=args.negative_ratio,
        augment=args.augment,
        augment_multiplier=args.aug_multiplier,
        min_defect_area=args.min_area,
        balance_classes=args.max_per_class is not None,
        max_per_class=args.max_per_class
    )
    
    generate_defect_crops(
        coco_json_path=args.coco_json,
        image_dir=args.images,
        output_dir=args.output,
        config=config,
        split=args.split
    )
