#!/usr/bin/env python3
"""
Train YOLO models on comic defect dataset.

Trains YOLOv26s (quick pipeline) and YOLOv26m (premium pipeline)
on the VLM tile-scan annotated dataset.

Features:
- Trains both model architectures
- Hyperparameter tuning
- Early stopping
- Model comparison
- ONNX export for production

Usage:
    # Train both models
    python scripts/train_yolo.py \
        --data data/yolo_vlm_dataset/data.yaml \
        --output models/yolo_vlm

    # Train specific model
    python scripts/train_yolo.py \
        --data data/yolo_vlm_dataset/data.yaml \
        --model yolo11s \
        --output models/yolo_v11s_only
"""

import argparse
from pathlib import Path
import yaml
from datetime import datetime

try:
    from ultralytics import YOLO
    import torch
except ImportError:
    print("Error: ultralytics not installed")
    print("Install with: poetry add ultralytics")
    exit(1)


MODELS = {
    "yolov26s": {
        "weights": "yolo26s.pt",
        "name": "YOLOv26s (Small)",
        "description": "YOLOv26 small - quick grading pipeline",
    },
    "yolov26m": {
        "weights": "yolo26m.pt",
        "name": "YOLOv26m (Medium)",
        "description": "YOLOv26 medium - premium grading pipeline",
    },
}


def train_yolo_model(
    model_key: str,
    data_yaml: Path,
    output_dir: Path,
    epochs: int = 100,
    imgsz: int = 640,
    batch: int = 16,
    patience: int = 20,
    device: str = None
):
    """Train a YOLO model."""

    model_info = MODELS[model_key]
    print(f"\n{'='*70}")
    print(f"Training {model_info['name']}")
    print(f"{model_info['description']}")
    print(f"{'='*70}\n")

    # Create output directory
    output_dir = Path(output_dir) / model_key
    output_dir.mkdir(parents=True, exist_ok=True)

    # Load pre-trained weights
    print(f"Loading weights: {model_info['weights']}")
    model = YOLO(model_info['weights'])

    # Auto-detect device
    if device is None:
        device = 'cuda' if torch.cuda.is_available() else 'cpu'

    print(f"Device: {device}")
    print(f"Image size: {imgsz}")
    print(f"Batch size: {batch}")
    print(f"Epochs: {epochs}")
    print(f"Patience: {patience} (early stopping)")

    # Training arguments
    train_args = {
        'data': str(data_yaml),
        'epochs': epochs,
        'imgsz': imgsz,
        'batch': batch,
        'device': device,
        'project': str(output_dir / 'runs'),
        'name': f'train_{datetime.now().strftime("%Y%m%d_%H%M%S")}',
        'patience': patience,
        'save': True,
        'save_period': 10,  # Save checkpoint every 10 epochs
        'plots': True,
        'verbose': True,

        # Optimization
        'optimizer': 'AdamW',
        'lr0': 0.001,
        'lrf': 0.01,
        'momentum': 0.937,
        'weight_decay': 0.0005,

        # Augmentation
        'hsv_h': 0.015,
        'hsv_s': 0.7,
        'hsv_v': 0.4,
        'degrees': 0.0,  # No rotation for comics
        'translate': 0.1,
        'scale': 0.5,
        'shear': 0.0,
        'perspective': 0.0,
        'flipud': 0.0,  # Don't flip comics upside down
        'fliplr': 0.5,  # Mirror flip OK
        'mosaic': 1.0,
        'mixup': 0.0,
        'copy_paste': 0.0,
    }

    # Train
    print(f"\nStarting training...")
    results = model.train(**train_args)

    # Validation
    print(f"\nValidating best model...")
    metrics = model.val()

    # Print results
    print(f"\n{'='*70}")
    print(f"Training Complete: {model_info['name']}")
    print(f"{'='*70}")
    print(f"Best weights: {model.trainer.best}")
    print(f"mAP50: {metrics.box.map50:.4f}")
    print(f"mAP50-95: {metrics.box.map:.4f}")
    print(f"Precision: {metrics.box.mp:.4f}")
    print(f"Recall: {metrics.box.mr:.4f}")

    # Export to ONNX
    print(f"\nExporting to ONNX...")
    onnx_path = output_dir / f"best.onnx"

    try:
        # Load best weights
        best_model = YOLO(model.trainer.best)

        # Export
        best_model.export(
            format='onnx',
            imgsz=imgsz,
            optimize=True,
            simplify=True
        )

        print(f"ONNX export successful: {onnx_path}")
    except Exception as e:
        print(f"ONNX export failed: {e}")

    return {
        'model': model_key,
        'name': model_info['name'],
        'best_weights': str(model.trainer.best),
        'map50': float(metrics.box.map50),
        'map50_95': float(metrics.box.map),
        'precision': float(metrics.box.mp),
        'recall': float(metrics.box.mr),
    }


def compare_models(results: list):
    """Print comparison of trained models."""

    print(f"\n{'='*70}")
    print("Model Comparison")
    print(f"{'='*70}\n")

    # Sort by mAP50
    results_sorted = sorted(results, key=lambda x: x['map50'], reverse=True)

    print(f"{'Model':<20} {'mAP50':<10} {'mAP50-95':<10} {'Precision':<10} {'Recall':<10}")
    print("-" * 70)

    for result in results_sorted:
        print(f"{result['name']:<20} "
              f"{result['map50']:<10.4f} "
              f"{result['map50_95']:<10.4f} "
              f"{result['precision']:<10.4f} "
              f"{result['recall']:<10.4f}")

    best = results_sorted[0]
    print(f"\nBest model: {best['name']} (mAP50: {best['map50']:.4f})")
    print(f"Weights: {best['best_weights']}")


def main():
    parser = argparse.ArgumentParser(description="Train YOLO models on comic defect dataset")
    parser.add_argument("--data", type=Path, required=True, help="Path to data.yaml")
    parser.add_argument("--output", type=Path, default=Path("models/yolo_baseline"), help="Output directory")
    parser.add_argument("--model", choices=list(MODELS.keys()) + ["all"], default="all", help="Model to train")
    parser.add_argument("--epochs", type=int, default=200, help="Training epochs")
    parser.add_argument("--imgsz", type=int, default=640, help="Image size")
    parser.add_argument("--batch", type=int, default=16, help="Batch size")
    parser.add_argument("--patience", type=int, default=20, help="Early stopping patience")
    parser.add_argument("--device", help="Device (cuda/cpu, auto-detect if not specified)")

    args = parser.parse_args()

    # Verify data.yaml exists
    if not args.data.exists():
        print(f"Error: Data config not found: {args.data}")
        print("Run convert_to_yolo.py first to create the dataset")
        return

    # Load data.yaml to show dataset info
    with open(args.data) as f:
        data_config = yaml.safe_load(f)

    print(f"Comic Defect Detection - YOLO Training")
    print(f"{'='*70}")
    print(f"\nDataset: {args.data}")
    print(f"Classes: {data_config.get('nc', 'unknown')}")
    print(f"Output: {args.output}")

    # Determine which models to train
    if args.model == "all":
        models_to_train = list(MODELS.keys())
    else:
        models_to_train = [args.model]

    print(f"\nModels to train: {', '.join([MODELS[m]['name'] for m in models_to_train])}")

    # Train each model
    results = []
    for model_key in models_to_train:
        try:
            result = train_yolo_model(
                model_key=model_key,
                data_yaml=args.data,
                output_dir=args.output,
                epochs=args.epochs,
                imgsz=args.imgsz,
                batch=args.batch,
                patience=args.patience,
                device=args.device
            )
            results.append(result)
        except Exception as e:
            print(f"\nError training {model_key}: {e}")
            import traceback
            traceback.print_exc()

    # Compare results if multiple models trained
    if len(results) > 1:
        compare_models(results)

    print(f"\n{'='*70}")
    print("Training complete!")
    print(f"{'='*70}")


if __name__ == "__main__":
    main()
