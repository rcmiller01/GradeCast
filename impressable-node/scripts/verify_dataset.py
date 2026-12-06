"""Verify dataset class structure for YOLO classification - simplified."""
from pathlib import Path
import os

data_dir = Path("data/kaggle_covers")
train_dir = data_dir / "train"
test_dir = data_dir / "test"

# Get sorted class names (YOLO uses sorted order)
train_classes = sorted([d.name for d in train_dir.iterdir() if d.is_dir()])
test_classes = sorted([d.name for d in test_dir.iterdir() if d.is_dir()])

print(f"Train classes: {len(train_classes)}")
print(f"Test classes: {len(test_classes)}")
print(f"Classes match: {train_classes == test_classes}")

# Build class-to-index mapping based on TRAIN set
class_to_idx = {cls: i for i, cls in enumerate(train_classes)}
num_classes = len(train_classes)

print(f"\nMax label index should be: {num_classes - 1}")

# Check if test classes all exist in train
print("\n--- Checking test classes against train mapping ---")
bad_test_classes = []
for cls in test_classes:
    if cls not in class_to_idx:
        print(f"ERROR: Test class '{cls}' not in train!")
        bad_test_classes.append(cls)
    else:
        idx = class_to_idx[cls]
        if idx >= num_classes:
            print(f"ERROR: Class '{cls}' has index {idx} >= {num_classes}")
            bad_test_classes.append(cls)

if not bad_test_classes:
    print("All test classes have valid indices!")

# Check for low-count classes
print("\n--- Low image count classes (<10) ---")
for split_name, split_dir in [("train", train_dir), ("test", test_dir)]:
    classes = sorted([d.name for d in split_dir.iterdir() if d.is_dir()])
    for cls in classes:
        # Count all image files
        count = 0
        for ext in ["*.jpg", "*.jpeg", "*.png", "*.gif", "*.bmp"]:
            count += len(list((split_dir / cls).glob(ext)))
            count += len(list((split_dir / cls).glob(ext.upper())))
        
        idx = class_to_idx.get(cls, -1)
        if count < 10:
            print(f"{split_name}/{cls} (idx={idx}): {count} images")

# Total counts
train_count = 0
test_count = 0
for cls in train_classes:
    for ext in ["*.jpg", "*.jpeg", "*.png", "*.gif", "*.bmp"]:
        train_count += len(list((train_dir / cls).glob(ext)))
        train_count += len(list((train_dir / cls).glob(ext.upper())))
        test_count += len(list((test_dir / cls).glob(ext)))
        test_count += len(list((test_dir / cls).glob(ext.upper())))

print(f"\nTotal train images: {train_count}")
print(f"Total test images: {test_count}")

# Check for weird filenames or nested directories
print("\n--- Checking for nested directories or special files ---")
for split_name, split_dir in [("train", train_dir), ("test", test_dir)]:
    for cls in sorted([d.name for d in split_dir.iterdir() if d.is_dir()]):
        cls_dir = split_dir / cls
        for item in cls_dir.iterdir():
            if item.is_dir():
                print(f"NESTED DIR: {split_name}/{cls}/{item.name}")

print("\nDone!")
