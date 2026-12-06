"""
Pretrain YOLOv8 backbone on Kaggle comic book covers (52K images).

This creates a comic-specific feature extractor that will be used
for defect detection fine-tuning.

Usage:
    poetry run python scripts/pretrain_backbone.py --epochs 50 --device cuda:0
"""

import argparse
from pathlib import Path
from ultralytics import YOLO
import torch

def pretrain_backbone(
    data_dir: Path = Path("data/kaggle_covers"),
    epochs: int = 50,
    imgsz: int = 640,
    batch: int = 32,
    device: str = "cuda:0",
    model_size: str = "n"  # n, s, m, l, x
):
    """
    Pretrain YOLOv8 on comic book covers for classification.

    Args:
        data_dir: Path to Kaggle dataset (should have train/ and test/)
        epochs: Number of training epochs
        imgsz: Image size for training
        batch: Batch size (reduce if OOM)
        device: Device to train on (cuda:0 for RTX 5070 Ti)
        model_size: Model size (n=nano, s=small, m=medium)
    """

    print("="*70)
    print("PRETRAINING YOLOV8 BACKBONE ON COMIC COVERS")
    print("="*70)

    # Verify data directory
    train_dir = data_dir / "train"
    test_dir = data_dir / "test"

    if not train_dir.exists():
        print(f"✗ Training directory not found: {train_dir}")
        print("Run: poetry run python scripts/download_kaggle_dataset.py")
        return

    # Count images
    train_images = list(train_dir.rglob("*.jpg")) + list(train_dir.rglob("*.png"))
    test_images = list(test_dir.rglob("*.jpg")) + list(test_dir.rglob("*.png"))

    print(f"\n✓ Dataset loaded:")
    print(f"  Training: {len(train_images):,} images")
    print(f"  Validation: {len(test_images):,} images")

    # Load pretrained YOLO model for classification
    model_name = f"yolov8{model_size}-cls.pt"
    print(f"\n✓ Loading model: {model_name}")
    model = YOLO(model_name)

    # Check GPU
    if device.startswith("cuda"):
        if not torch.cuda.is_available():
            print("✗ CUDA not available. Falling back to CPU.")
            device = "cpu"
        else:
            gpu_name = torch.cuda.get_device_name(0)
            print(f"✓ Using GPU: {gpu_name}")

    # For classification mode, YOLO expects data_dir with train/ and test/ subdirectories
    # No YAML needed - just pass the directory
    print(f"\n✓ Dataset structure ready for classification training")

    # Train
    print(f"\n{'='*70}")
    print(f"STARTING TRAINING")
    print(f"{'='*70}")
    print(f"Epochs: {epochs}")
    print(f"Batch size: {batch}")
    print(f"Image size: {imgsz}")
    print(f"Device: {device}")
    print(f"\nThis will take ~8-12 hours on RTX 5070 Ti")
    print(f"Monitor with: tensorboard --logdir runs/pretrain\n")

    results = model.train(
        data=str(data_dir.absolute()),  # Back to directory path for classification
        epochs=epochs,
        imgsz=imgsz,
        batch=batch,
        device=device,
        project="runs/pretrain",
        name="comic_backbone",
        workers=0,  # Disable multiprocessing to fix Windows shared memory issue

        # Optimization
        patience=10,  # Early stopping
        save=True,
        save_period=10,  # Save every 10 epochs

        # Data augmentation (moderate for classification pretraining)
        hsv_h=0.015,
        hsv_s=0.7,
        hsv_v=0.4,
        degrees=10,
        translate=0.1,
        scale=0.5,
        flipud=0.5,
        fliplr=0.5,
    )

    print(f"\n{'='*70}")
    print(f"TRAINING COMPLETE")
    print(f"{'='*70}")

    # Save backbone weights
    artifacts_dir = Path("artifacts")
    artifacts_dir.mkdir(exist_ok=True)

    backbone_path = artifacts_dir / f"comic_backbone_epoch{epochs}.pt"

    # Save model
    model.save(str(backbone_path))

    print(f"\n✓ Saved backbone: {backbone_path}")
    print(f"\nBest model: {results.save_dir}/weights/best.pt")
    print(f"\nNext step: Run VLM auto-annotation")
    print(f"  poetry run python scripts/annotate_with_vlm.py")

    return backbone_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Pretrain YOLOv8 backbone on comic covers")
    parser.add_argument("--data_dir", type=str, default="data/kaggle_covers", help="Kaggle dataset directory")
    parser.add_argument("--epochs", type=int, default=50, help="Number of epochs")
    parser.add_argument("--imgsz", type=int, default=640, help="Image size")
    parser.add_argument("--batch", type=int, default=32, help="Batch size")
    parser.add_argument("--device", type=str, default="cuda:0", help="Device (cuda:0 or cpu)")
    parser.add_argument("--model", type=str, default="n", choices=["n", "s", "m", "l", "x"], help="Model size")

    args = parser.parse_args()

    pretrain_backbone(
        data_dir=Path(args.data_dir),
        epochs=args.epochs,
        imgsz=args.imgsz,
        batch=args.batch,
        device=args.device,
        model_size=args.model
    )
