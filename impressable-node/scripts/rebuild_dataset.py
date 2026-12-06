"""
Rebuild the dataset with a clean train/test split to fix class mismatch issues.

The problem: YOLO uses sorted folder names to assign class indices independently
for train and test. If there's ANY difference, we get label mismatches.

Solution: Merge all data, then split properly ensuring identical class sets.
"""
import shutil
import random
from pathlib import Path
from collections import defaultdict


def rebuild_dataset(data_dir: Path, train_ratio: float = 0.8, seed: int = 42):
    """Rebuild train/test split to ensure identical class distribution."""
    
    train_dir = data_dir / "train"
    test_dir = data_dir / "test"
    backup_dir = data_dir / "backup_before_rebuild"
    
    # Get all classes from both directories
    train_classes = set(d.name for d in train_dir.iterdir() if d.is_dir()) if train_dir.exists() else set()
    test_classes = set(d.name for d in test_dir.iterdir() if d.is_dir()) if test_dir.exists() else set()
    all_classes = sorted(train_classes | test_classes)
    
    print(f"Found {len(all_classes)} unique classes")
    print(f"  Train-only classes: {train_classes - test_classes}")
    print(f"  Test-only classes: {test_classes - train_classes}")
    
    # Collect all images by class
    all_images = defaultdict(list)
    
    for cls in all_classes:
        # From train
        if (train_dir / cls).exists():
            for img in (train_dir / cls).iterdir():
                if img.is_file() and img.suffix.lower() in ['.jpg', '.jpeg', '.png', '.gif', '.bmp']:
                    all_images[cls].append(('train', img))
        
        # From test
        if (test_dir / cls).exists():
            for img in (test_dir / cls).iterdir():
                if img.is_file() and img.suffix.lower() in ['.jpg', '.jpeg', '.png', '.gif', '.bmp']:
                    all_images[cls].append(('test', img))
    
    total_images = sum(len(imgs) for imgs in all_images.values())
    print(f"Total images collected: {total_images}")
    
    # Create backup
    print(f"\nBacking up current data to {backup_dir}...")
    if backup_dir.exists():
        shutil.rmtree(backup_dir)
    backup_dir.mkdir()
    
    for split in ['train', 'test']:
        src = data_dir / split
        if src.exists():
            shutil.move(str(src), str(backup_dir / split))
    
    # Create fresh train/test directories
    train_dir.mkdir(exist_ok=True)
    test_dir.mkdir(exist_ok=True)
    
    # Split and copy images
    random.seed(seed)
    train_count = 0
    test_count = 0
    
    for cls in sorted(all_classes):  # Sorted order is critical!
        images = all_images[cls]
        random.shuffle(images)
        
        n_train = max(1, int(len(images) * train_ratio))  # At least 1 train image
        
        # Create class directories
        (train_dir / cls).mkdir(exist_ok=True)
        (test_dir / cls).mkdir(exist_ok=True)
        
        # Split
        train_imgs = images[:n_train]
        test_imgs = images[n_train:]
        
        for _, src_path in train_imgs:
            dst = train_dir / cls / src_path.name
            # Handle potential name conflicts
            if dst.exists():
                stem = src_path.stem
                suffix = src_path.suffix
                counter = 1
                while dst.exists():
                    dst = train_dir / cls / f"{stem}_{counter}{suffix}"
                    counter += 1
            shutil.copy2(str(src_path), str(dst))
            train_count += 1
            
        for _, src_path in test_imgs:
            dst = test_dir / cls / src_path.name
            if dst.exists():
                stem = src_path.stem
                suffix = src_path.suffix
                counter = 1
                while dst.exists():
                    dst = test_dir / cls / f"{stem}_{counter}{suffix}"
                    counter += 1
            shutil.copy2(str(src_path), str(dst))
            test_count += 1
    
    print(f"\nNew dataset created:")
    print(f"  Train: {train_count} images in {len(all_classes)} classes")
    print(f"  Test: {test_count} images in {len(all_classes)} classes")
    
    # Verify
    new_train_classes = sorted(d.name for d in train_dir.iterdir() if d.is_dir())
    new_test_classes = sorted(d.name for d in test_dir.iterdir() if d.is_dir())
    
    print(f"\nVerification:")
    print(f"  Train classes: {len(new_train_classes)}")
    print(f"  Test classes: {len(new_test_classes)}")
    print(f"  Classes match: {new_train_classes == new_test_classes}")
    
    # Delete cache files
    for cache in data_dir.glob("*.cache"):
        cache.unlink()
        print(f"  Deleted cache: {cache.name}")
    
    return train_count, test_count


if __name__ == "__main__":
    data_dir = Path("data/kaggle_covers")
    rebuild_dataset(data_dir)
