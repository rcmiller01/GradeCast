"""
Fix dataset structure for YOLOv8 pretraining.

Problem: test/test/ contains nested class directories that YOLO counts as extra classes.
Solution: Merge images from test/test/<class>/ into test/<class>/, delete test/test/, clear cache.
"""
import shutil
from pathlib import Path


def fix_dataset_structure(data_dir: Path):
    """Fix the dataset structure by merging nested test/test/ into test/."""
    test_dir = data_dir / "test"
    nested_test = test_dir / "test"
    
    if not nested_test.exists():
        print("No nested test/test/ directory found - nothing to fix")
        return
    
    print(f"Found nested directory: {nested_test}")
    
    # Count images to move
    images_moved = 0
    classes_processed = 0
    
    for class_dir in nested_test.iterdir():
        if not class_dir.is_dir():
            continue
            
        target_class_dir = test_dir / class_dir.name
        target_class_dir.mkdir(exist_ok=True)
        
        # Move all images from nested class to target class
        for image_file in class_dir.iterdir():
            if image_file.is_file():
                # Check for naming conflicts
                target_path = target_class_dir / image_file.name
                if target_path.exists():
                    # Rename with suffix
                    stem = image_file.stem
                    suffix = image_file.suffix
                    counter = 1
                    while target_path.exists():
                        target_path = target_class_dir / f"{stem}_merged{counter}{suffix}"
                        counter += 1
                
                shutil.move(str(image_file), str(target_path))
                images_moved += 1
        
        classes_processed += 1
        print(f"  Merged: {class_dir.name}")
    
    # Remove the now-empty nested test directory
    if nested_test.exists():
        shutil.rmtree(str(nested_test))
        print(f"Removed empty nested directory: {nested_test}")
    
    # Check for and remove 'orj' directory if empty or not needed
    orj_dir = test_dir / "orj"
    if orj_dir.exists():
        orj_in_train = (data_dir / "train" / "orj").exists()
        if not orj_in_train:
            # orj exists in test but not train - need to handle this
            file_count = len(list(orj_dir.glob("*")))
            print(f"Found 'orj' folder in test (not in train): {file_count} files")
    
    print(f"\nSummary:")
    print(f"  Classes processed: {classes_processed}")
    print(f"  Images moved: {images_moved}")
    
    # Delete cache files
    for cache_file in data_dir.glob("*.cache"):
        cache_file.unlink()
        print(f"Deleted cache: {cache_file.name}")


def verify_structure(data_dir: Path):
    """Verify train and test have the same classes."""
    train_dir = data_dir / "train"
    test_dir = data_dir / "test"
    
    train_classes = set(d.name for d in train_dir.iterdir() if d.is_dir())
    test_classes = set(d.name for d in test_dir.iterdir() if d.is_dir())
    
    print(f"\n=== VERIFICATION ===")
    print(f"Train classes: {len(train_classes)}")
    print(f"Test classes: {len(test_classes)}")
    
    only_in_train = train_classes - test_classes
    only_in_test = test_classes - train_classes
    
    if only_in_train:
        print(f"\nOnly in train: {only_in_train}")
    if only_in_test:
        print(f"\nOnly in test: {only_in_test}")
    
    if train_classes == test_classes:
        print("\n✓ Classes match perfectly!")
        return True
    else:
        print("\n✗ Class mismatch detected!")
        return False


if __name__ == "__main__":
    data_dir = Path("data/kaggle_covers")
    
    print("=== DATASET STRUCTURE FIX ===\n")
    
    # Show before state
    print("BEFORE:")
    verify_structure(data_dir)
    
    print("\n" + "="*50)
    print("FIXING STRUCTURE...")
    print("="*50 + "\n")
    
    fix_dataset_structure(data_dir)
    
    print("\n" + "="*50)
    print("AFTER:")
    verify_structure(data_dir)
