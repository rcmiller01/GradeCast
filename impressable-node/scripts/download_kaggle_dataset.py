"""
Download Kaggle comic book covers dataset for pretraining.

Requires: kaggle API configured (~/.kaggle/kaggle.json)
"""

import os
from pathlib import Path
import subprocess
import zipfile
from tqdm import tqdm

def download_kaggle_dataset(
    dataset_name: str = "cenkbircanoglu/comic-books-classification",
    output_dir: Path = Path("data/kaggle_covers")
):
    """
    Download and extract Kaggle dataset.

    Dataset: 52,156 comic book cover images (2.44 GB)
    """

    output_dir.mkdir(parents=True, exist_ok=True)

    print(f"Downloading Kaggle dataset: {dataset_name}")
    print(f"Output directory: {output_dir}")
    print("This may take 10-20 minutes depending on your connection...")

    # Download using Kaggle API
    try:
        subprocess.run([
            "kaggle", "datasets", "download",
            "-d", dataset_name,
            "-p", str(output_dir),
            "--unzip"
        ], check=True)

        print(f"\n✓ Dataset downloaded and extracted to {output_dir}")

        # Count images
        image_count = len(list(output_dir.rglob("*.jpg"))) + len(list(output_dir.rglob("*.png")))
        print(f"✓ Found {image_count:,} images")

        return output_dir

    except subprocess.CalledProcessError as e:
        print(f"✗ Error downloading dataset: {e}")
        print("\nTroubleshooting:")
        print("1. Ensure Kaggle API is configured (~/.kaggle/kaggle.json)")
        print("2. Accept dataset terms on Kaggle website")
        print("3. Check internet connection")
        return None
    except FileNotFoundError:
        print("✗ Kaggle CLI not found. Install with: pip install kaggle")
        return None


def organize_dataset(kaggle_dir: Path):
    """
    Organize downloaded dataset into train/val split.

    Kaggle dataset is already split into train/ and test/ folders.
    We'll use train/ for pretraining, test/ for validation.
    """

    train_dir = kaggle_dir / "train"
    test_dir = kaggle_dir / "test"

    if not train_dir.exists() or not test_dir.exists():
        print("✗ Expected train/ and test/ folders not found")
        print(f"Directory contents: {list(kaggle_dir.iterdir())}")
        return False

    train_images = list(train_dir.rglob("*.jpg")) + list(train_dir.rglob("*.png"))
    test_images = list(test_dir.rglob("*.jpg")) + list(test_dir.rglob("*.png"))

    print(f"\n✓ Dataset organized:")
    print(f"  Training images: {len(train_images):,}")
    print(f"  Validation images: {len(test_images):,}")
    print(f"  Total: {len(train_images) + len(test_images):,}")

    return True


if __name__ == "__main__":
    print("="*70)
    print("KAGGLE COMIC COVERS DATASET DOWNLOADER")
    print("="*70)

    # Download dataset
    kaggle_dir = download_kaggle_dataset()

    if kaggle_dir:
        # Organize dataset
        organize_dataset(kaggle_dir)

        print("\n" + "="*70)
        print("DOWNLOAD COMPLETE")
        print("="*70)
        print(f"\nDataset location: {kaggle_dir.absolute()}")
        print("\nNext steps:")
        print("1. Run: poetry run python scripts/pretrain_backbone.py")
        print("2. This will pretrain YOLOv8 on the 52K comic covers")
