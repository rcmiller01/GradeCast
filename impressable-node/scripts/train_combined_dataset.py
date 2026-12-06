#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Combined Dataset Training - Phase 5 Implementation.

Trains a YOLO model using both full comic covers and isolated defect crops
to improve detection of small objects. Includes optimizations for small
object detection: larger input resolution, adjusted augmentation, and 
optional anchor tuning.

Usage:
    # Basic training with combined dataset
    poetry run python scripts/train_combined_dataset.py \
        --full-data data/yolo_defects/comic_defects.yaml \
        --crop-data data/defect_crops/defect_crops.yaml \
        --epochs 100

    # With small object optimizations
    poetry run python scripts/train_combined_dataset.py \
        --full-data data/yolo_defects/comic_defects.yaml \
        --crop-data data/defect_crops/defect_crops.yaml \
        --imgsz 1024 \
        --small-object-mode \
        --epochs 150
"""

import argparse
import json
import logging
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml
import numpy as np

# Add project root to path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


def merge_datasets(
    full_data_yaml: Path,
    crop_data_yaml: Path,
    output_dir: Path,
    crop_ratio: float = 0.5,
    include_val_crops: bool = False
) -> Tuple[Path, Dict[str, Any]]:
    """
    Merge full image and crop datasets into a unified training set.
    
    Args:
        full_data_yaml: Path to full image dataset YAML
        crop_data_yaml: Path to crop dataset YAML
        output_dir: Output directory for merged dataset
        crop_ratio: Target ratio of crops in training (0.5 = 50%)
        include_val_crops: Whether to include crops in validation
        
    Returns:
        Tuple of (merged_yaml_path, merge_stats)
    """
    logger.info("Merging datasets...")
    
    # Load configs
    with open(full_data_yaml, 'r') as f:
        full_config = yaml.safe_load(f)
    
    with open(crop_data_yaml, 'r') as f:
        crop_config = yaml.safe_load(f)
    
    # Resolve paths
    full_root = Path(full_config['path'])
    crop_root = Path(crop_config['path'])
    
    full_train = full_root / full_config['train']
    full_val = full_root / full_config.get('val', 'val/images')
    crop_train = crop_root / crop_config['train']
    
    # Create output structure
    merged_train_images = output_dir / "train" / "images"
    merged_train_labels = output_dir / "train" / "labels"
    merged_val_images = output_dir / "val" / "images"
    merged_val_labels = output_dir / "val" / "labels"
    
    for d in [merged_train_images, merged_train_labels, merged_val_images, merged_val_labels]:
        d.mkdir(parents=True, exist_ok=True)
    
    # Get class mapping
    # Ensure both datasets use same class names/IDs
    full_classes = full_config.get('names', [])
    crop_classes = crop_config.get('names', [])
    
    # Build unified class list
    all_classes = list(dict.fromkeys(full_classes + crop_classes))
    
    # Create class ID remapping for crops
    crop_to_unified = {}
    for i, name in enumerate(crop_classes):
        unified_idx = all_classes.index(name)
        crop_to_unified[i] = unified_idx
    
    stats = {
        'full_train_images': 0,
        'crop_train_images': 0,
        'val_images': 0,
        'total_train_images': 0,
        'classes': all_classes
    }
    
    # Copy full training images
    logger.info("Copying full training images...")
    full_train_labels = full_train.parent / "labels"
    
    for img_path in full_train.glob('*'):
        if img_path.is_file() and img_path.suffix.lower() in ['.jpg', '.jpeg', '.png', '.bmp']:
            dest = merged_train_images / f"full_{img_path.name}"
            shutil.copy2(img_path, dest)
            
            # Copy label
            label_path = full_train_labels / f"{img_path.stem}.txt"
            if label_path.exists():
                shutil.copy2(label_path, merged_train_labels / f"full_{img_path.stem}.txt")
            else:
                # Create empty label
                (merged_train_labels / f"full_{img_path.stem}.txt").touch()
            
            stats['full_train_images'] += 1
    
    # Copy crop training images with class ID remapping
    logger.info("Copying crop training images...")
    crop_train_labels = crop_train.parent / "labels"
    
    for img_path in crop_train.glob('*'):
        if img_path.is_file() and img_path.suffix.lower() in ['.jpg', '.jpeg', '.png', '.bmp']:
            dest = merged_train_images / f"crop_{img_path.name}"
            shutil.copy2(img_path, dest)
            
            # Copy and remap label
            label_path = crop_train_labels / f"{img_path.stem}.txt"
            new_label_path = merged_train_labels / f"crop_{img_path.stem}.txt"
            
            if label_path.exists():
                with open(label_path, 'r') as f:
                    lines = f.readlines()
                
                remapped_lines = []
                for line in lines:
                    parts = line.strip().split()
                    if parts:
                        old_class = int(parts[0])
                        new_class = crop_to_unified.get(old_class, old_class)
                        remapped_lines.append(f"{new_class} {' '.join(parts[1:])}\n")
                
                with open(new_label_path, 'w') as f:
                    f.writelines(remapped_lines)
            else:
                new_label_path.touch()
            
            stats['crop_train_images'] += 1
    
    # Copy validation images (from full dataset only by default)
    logger.info("Copying validation images...")
    if full_val.exists():
        full_val_labels = full_val.parent / "labels"
        
        for img_path in full_val.glob('*'):
            if img_path.is_file() and img_path.suffix.lower() in ['.jpg', '.jpeg', '.png', '.bmp']:
                dest = merged_val_images / img_path.name
                shutil.copy2(img_path, dest)
                
                label_path = full_val_labels / f"{img_path.stem}.txt"
                if label_path.exists():
                    shutil.copy2(label_path, merged_val_labels / f"{img_path.stem}.txt")
                else:
                    (merged_val_labels / f"{img_path.stem}.txt").touch()
                
                stats['val_images'] += 1
    
    stats['total_train_images'] = stats['full_train_images'] + stats['crop_train_images']
    
    # Create merged YAML
    merged_config = {
        'path': str(output_dir.absolute()),
        'train': 'train/images',
        'val': 'val/images',
        'nc': len(all_classes),
        'names': all_classes
    }
    
    merged_yaml_path = output_dir / "merged_dataset.yaml"
    with open(merged_yaml_path, 'w') as f:
        yaml.dump(merged_config, f, default_flow_style=False)
    
    logger.info(f"Merged dataset created: {merged_yaml_path}")
    logger.info(f"  Full images: {stats['full_train_images']}")
    logger.info(f"  Crop images: {stats['crop_train_images']}")
    logger.info(f"  Val images: {stats['val_images']}")
    
    return merged_yaml_path, stats


def calculate_anchor_boxes(
    label_dir: Path,
    num_anchors: int = 9,
    img_size: int = 640
) -> List[List[int]]:
    """
    Calculate optimal anchor boxes using k-means on bounding box dimensions.
    
    Args:
        label_dir: Directory containing YOLO format labels
        num_anchors: Number of anchors to generate
        img_size: Target image size
        
    Returns:
        List of anchor boxes [[w1, h1], [w2, h2], ...]
    """
    from sklearn.cluster import KMeans
    
    logger.info("Calculating optimal anchor boxes...")
    
    # Collect all bounding box dimensions
    dimensions = []
    
    for label_path in label_dir.glob('*.txt'):
        with open(label_path, 'r') as f:
            for line in f:
                parts = line.strip().split()
                if len(parts) >= 5:
                    # YOLO format: class cx cy w h (normalized)
                    w = float(parts[3]) * img_size
                    h = float(parts[4]) * img_size
                    if w > 0 and h > 0:
                        dimensions.append([w, h])
    
    if not dimensions:
        logger.warning("No bounding boxes found, using default anchors")
        return [[10, 13], [16, 30], [33, 23], [30, 61], [62, 45], 
                [59, 119], [116, 90], [156, 198], [373, 326]]
    
    dimensions = np.array(dimensions)
    logger.info(f"Found {len(dimensions)} bounding boxes")
    
    # K-means clustering
    kmeans = KMeans(n_clusters=num_anchors, random_state=42, n_init=10)
    kmeans.fit(dimensions)
    
    # Sort anchors by area
    anchors = kmeans.cluster_centers_
    anchors = anchors[np.argsort(anchors[:, 0] * anchors[:, 1])]
    
    # Convert to integers
    anchors = [[int(w), int(h)] for w, h in anchors]
    
    logger.info(f"Calculated anchors: {anchors}")
    
    return anchors


def train_combined_model(
    dataset_yaml: Path,
    output_dir: Path,
    model_size: str = "n",
    epochs: int = 100,
    imgsz: int = 640,
    batch: int = 16,
    device: str = "cuda:0",
    patience: int = 50,
    small_object_mode: bool = False,
    backbone_path: Optional[Path] = None,
    resume: Optional[Path] = None,
    custom_anchors: Optional[List[List[int]]] = None
) -> Dict[str, Any]:
    """
    Train YOLO model on combined dataset with optional small object optimizations.
    
    Args:
        dataset_yaml: Path to merged dataset YAML
        output_dir: Output directory for training results
        model_size: YOLO model size (n, s, m, l, x)
        epochs: Number of training epochs
        imgsz: Input image size (larger = better for small objects)
        batch: Batch size
        device: Training device
        patience: Early stopping patience
        small_object_mode: Enable small object detection optimizations
        backbone_path: Optional pretrained backbone weights
        resume: Optional path to resume training
        custom_anchors: Optional custom anchor boxes
        
    Returns:
        Dictionary with training results
    """
    try:
        from ultralytics import YOLO
        import torch
    except ImportError:
        raise ImportError("ultralytics and torch required. Install with: poetry install --extras training")
    
    logger.info("="*80)
    logger.info("COMBINED DATASET TRAINING")
    logger.info("="*80)
    logger.info(f"Dataset: {dataset_yaml}")
    logger.info(f"Model size: yolov8{model_size}")
    logger.info(f"Image size: {imgsz}")
    logger.info(f"Epochs: {epochs}")
    logger.info(f"Small object mode: {small_object_mode}")
    
    # Load dataset info
    with open(dataset_yaml, 'r') as f:
        dataset_config = yaml.safe_load(f)
    
    num_classes = dataset_config['nc']
    class_names = dataset_config['names']
    
    logger.info(f"Classes ({num_classes}): {class_names}")
    
    # Initialize model
    if resume:
        logger.info(f"Resuming from: {resume}")
        model = YOLO(str(resume))
    else:
        model_name = f"yolov8{model_size}.pt"
        logger.info(f"Initializing model: {model_name}")
        model = YOLO(model_name)
    
    # Check GPU
    if device.startswith("cuda") and not torch.cuda.is_available():
        logger.warning("CUDA not available, using CPU")
        device = "cpu"
    elif device.startswith("cuda"):
        logger.info(f"Using GPU: {torch.cuda.get_device_name(0)}")
    
    # Training hyperparameters
    train_kwargs = {
        'data': str(dataset_yaml),
        'epochs': epochs,
        'imgsz': imgsz,
        'batch': batch,
        'device': device,
        'project': str(output_dir),
        'name': 'combined_train',
        'patience': patience,
        'save': True,
        'save_period': 10,
        'plots': True,
        'val': True,
        'workers': 0,  # Fix multiprocessing issues
        'amp': device.startswith("cuda"),
        
        # Optimizer settings
        'optimizer': 'AdamW',
        'lr0': 0.001,
        'lrf': 0.01,
        'momentum': 0.937,
        'weight_decay': 0.0005,
        'warmup_epochs': 3,
        
        # Regularization
        'dropout': 0.1,
    }
    
    # Standard augmentation settings
    augmentation_kwargs = {
        'mosaic': 1.0,
        'mixup': 0.15,
        'copy_paste': 0.3,
        'degrees': 15,
        'translate': 0.2,
        'scale': 0.5,
        'fliplr': 0.5,
        'flipud': 0.0,
        'hsv_h': 0.015,
        'hsv_s': 0.7,
        'hsv_v': 0.4,
    }
    
    # Small object optimizations
    if small_object_mode:
        logger.info("Applying small object detection optimizations...")
        
        # Reduce mosaic and use smaller scale augmentation
        augmentation_kwargs.update({
            'mosaic': 0.5,  # Less mosaic to preserve small objects
            'scale': 0.3,   # Less aggressive scaling
            'copy_paste': 0.5,  # More copy-paste for small object variety
        })
        
        # Adjust training for small objects
        train_kwargs.update({
            'lr0': 0.0005,  # Slightly lower learning rate
            'warmup_epochs': 5,  # Longer warmup
        })
        
        # Note: Ultralytics YOLO doesn't directly support box loss weighting
        # but we can tune other parameters
        logger.info("  - Reduced mosaic augmentation")
        logger.info("  - Increased copy-paste augmentation")
        logger.info("  - Adjusted learning rate and warmup")
    
    # Merge all kwargs
    train_kwargs.update(augmentation_kwargs)
    
    # Train
    logger.info("\nStarting training...")
    start_time = time.time()
    
    results = model.train(**train_kwargs)
    
    training_time = time.time() - start_time
    
    # Collect results
    training_results = {
        'training_time_seconds': training_time,
        'model_path': str(results.save_dir / "weights" / "best.pt"),
        'config': {
            'dataset': str(dataset_yaml),
            'epochs': epochs,
            'imgsz': imgsz,
            'batch': batch,
            'model_size': model_size,
            'small_object_mode': small_object_mode
        }
    }
    
    # Add metrics if available
    if hasattr(results, 'results_dict'):
        training_results['metrics'] = {
            'mAP50': results.results_dict.get('metrics/mAP50(B)', 0),
            'mAP50_95': results.results_dict.get('metrics/mAP50-95(B)', 0),
            'precision': results.results_dict.get('metrics/precision(B)', 0),
            'recall': results.results_dict.get('metrics/recall(B)', 0)
        }
    
    # Save training config
    config_path = results.save_dir / "training_config.json"
    with open(config_path, 'w') as f:
        json.dump(training_results, f, indent=2)
    
    # Print summary
    print("\n" + "="*80)
    print("TRAINING COMPLETE")
    print("="*80)
    print(f"\nTraining time: {training_time/3600:.1f} hours")
    print(f"Best model: {training_results['model_path']}")
    
    if 'metrics' in training_results:
        print("\nFinal Metrics:")
        for k, v in training_results['metrics'].items():
            print(f"  {k}: {v:.4f}")
    
    print("\nNext steps:")
    print("1. Evaluate with SAHI:")
    print(f"   poetry run python scripts/evaluate_sahi.py --model {training_results['model_path']}")
    print("2. Run benchmark comparison:")
    print(f"   poetry run python scripts/sahi_benchmark.py --model {training_results['model_path']}")
    
    return training_results


def run_full_pipeline(
    full_data_yaml: Path,
    crop_coco_json: Path,
    crop_images_dir: Path,
    output_base_dir: Path,
    model_size: str = "n",
    epochs: int = 100,
    imgsz: int = 1024,
    batch: int = 8,
    device: str = "cuda:0",
    small_object_mode: bool = True
) -> Dict[str, Any]:
    """
    Run the full Phase 4-5 pipeline: crop generation + combined training.
    
    Args:
        full_data_yaml: Path to full image dataset YAML
        crop_coco_json: COCO JSON for generating crops
        crop_images_dir: Directory with source images for crops
        output_base_dir: Base output directory
        model_size: YOLO model size
        epochs: Training epochs
        imgsz: Input image size
        batch: Batch size
        device: Training device
        small_object_mode: Enable small object optimizations
        
    Returns:
        Dictionary with pipeline results
    """
    from scripts.generate_defect_crops import generate_defect_crops, CropConfig
    
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    
    # Step 1: Generate crops
    logger.info("\n" + "="*80)
    logger.info("STEP 1: Generating defect crops")
    logger.info("="*80)
    
    crops_dir = output_base_dir / f"crops_{timestamp}"
    crop_config = CropConfig(
        padding_factor=2.5,
        output_size=256,
        generate_negatives=True,
        negative_ratio=0.3,
        augment=True,
        augment_multiplier=3
    )
    
    crop_stats = generate_defect_crops(
        coco_json_path=crop_coco_json,
        image_dir=crop_images_dir,
        output_dir=crops_dir,
        config=crop_config,
        split="train"
    )
    
    crops_yaml = crops_dir / "defect_crops.yaml"
    
    # Step 2: Merge datasets
    logger.info("\n" + "="*80)
    logger.info("STEP 2: Merging datasets")
    logger.info("="*80)
    
    merged_dir = output_base_dir / f"merged_{timestamp}"
    merged_yaml, merge_stats = merge_datasets(
        full_data_yaml=full_data_yaml,
        crop_data_yaml=crops_yaml,
        output_dir=merged_dir
    )
    
    # Step 3: Train model
    logger.info("\n" + "="*80)
    logger.info("STEP 3: Training combined model")
    logger.info("="*80)
    
    train_output = output_base_dir / f"training_{timestamp}"
    training_results = train_combined_model(
        dataset_yaml=merged_yaml,
        output_dir=train_output,
        model_size=model_size,
        epochs=epochs,
        imgsz=imgsz,
        batch=batch,
        device=device,
        small_object_mode=small_object_mode
    )
    
    # Save pipeline summary
    pipeline_results = {
        'timestamp': timestamp,
        'crop_stats': crop_stats.to_dict(),
        'merge_stats': merge_stats,
        'training_results': training_results,
        'output_dirs': {
            'crops': str(crops_dir),
            'merged': str(merged_dir),
            'training': str(train_output)
        }
    }
    
    summary_path = output_base_dir / f"pipeline_summary_{timestamp}.json"
    with open(summary_path, 'w') as f:
        json.dump(pipeline_results, f, indent=2, default=str)
    
    logger.info(f"\nPipeline summary saved to: {summary_path}")
    
    return pipeline_results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Train YOLO on combined full images and defect crops")
    
    # Dataset paths
    parser.add_argument("--full-data", type=Path, required=True, help="Full image dataset YAML")
    parser.add_argument("--crop-data", type=Path, default=None, help="Crop dataset YAML (if already generated)")
    
    # For full pipeline (generate crops + train)
    parser.add_argument("--crop-coco-json", type=Path, default=None, help="COCO JSON for crop generation")
    parser.add_argument("--crop-images", type=Path, default=None, help="Image directory for crop generation")
    
    # Output
    parser.add_argument("--output", type=Path, default=PROJECT_ROOT / "runs/combined", help="Output directory")
    
    # Model configuration
    parser.add_argument("--model-size", type=str, default="n", choices=["n", "s", "m", "l", "x"])
    parser.add_argument("--epochs", type=int, default=100)
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--batch", type=int, default=16)
    parser.add_argument("--device", type=str, default="cuda:0")
    parser.add_argument("--patience", type=int, default=50)
    
    # Optimizations
    parser.add_argument("--small-object-mode", action="store_true", help="Enable small object optimizations")
    parser.add_argument("--backbone", type=Path, default=None, help="Pretrained backbone path")
    parser.add_argument("--resume", type=Path, default=None, help="Resume training from checkpoint")
    
    # Full pipeline mode
    parser.add_argument("--full-pipeline", action="store_true", help="Run full pipeline (crop generation + training)")
    
    args = parser.parse_args()
    
    if args.full_pipeline:
        if not args.crop_coco_json or not args.crop_images:
            parser.error("--full-pipeline requires --crop-coco-json and --crop-images")
        
        run_full_pipeline(
            full_data_yaml=args.full_data,
            crop_coco_json=args.crop_coco_json,
            crop_images_dir=args.crop_images,
            output_base_dir=args.output,
            model_size=args.model_size,
            epochs=args.epochs,
            imgsz=args.imgsz,
            batch=args.batch,
            device=args.device,
            small_object_mode=args.small_object_mode
        )
    else:
        if not args.crop_data:
            parser.error("Either --crop-data or --full-pipeline is required")
        
        # Merge datasets and train
        merged_dir = args.output / "merged"
        merged_yaml, _ = merge_datasets(
            full_data_yaml=args.full_data,
            crop_data_yaml=args.crop_data,
            output_dir=merged_dir
        )
        
        train_combined_model(
            dataset_yaml=merged_yaml,
            output_dir=args.output,
            model_size=args.model_size,
            epochs=args.epochs,
            imgsz=args.imgsz,
            batch=args.batch,
            device=args.device,
            patience=args.patience,
            small_object_mode=args.small_object_mode,
            backbone_path=args.backbone,
            resume=args.resume
        )
