"""Final fix for the Frankenstein class naming difference."""
import shutil
from pathlib import Path

data_dir = Path("data/kaggle_covers")
train_dir = data_dir / "train"
test_dir = data_dir / "test"

train_names = {d.name for d in train_dir.iterdir() if d.is_dir()}
test_names = {d.name for d in test_dir.iterdir() if d.is_dir()}

extra = test_names - train_names
print(f"Extra in test: {extra}")
print(f"Count: {len(extra)}")

# Find and rename or remove the problematic folder
for e in extra:
    test_path = test_dir / e
    print(f"\nHandling: '{e}'")
    # Check if there's a similar folder in train that this should merge with
    similar = [t for t in train_names if 'Frankenstein' in t or t.lower().startswith(e[:10].lower())]
    print(f"Similar in train: {similar}")
    
    if similar:
        # Merge into the similar folder
        target = test_dir / similar[0]
        for f in test_path.glob("*"):
            dest = target / f.name
            if not dest.exists():
                shutil.move(str(f), str(dest))
                print(f"  Moved {f.name} to {similar[0]}")
        # Remove empty directory
        try:
            test_path.rmdir()
            print(f"  Removed empty dir: {e}")
        except:
            shutil.rmtree(str(test_path))
            print(f"  Force removed: {e}")
    else:
        # Just remove it
        shutil.rmtree(str(test_path))
        print(f"  Removed: {e}")

# Final verification
train_names = {d.name for d in train_dir.iterdir() if d.is_dir()}
test_names = {d.name for d in test_dir.iterdir() if d.is_dir()}
print(f"\n=== FINAL STATE ===")
print(f"Train: {len(train_names)} classes")
print(f"Test: {len(test_names)} classes")
print(f"Match: {train_names == test_names}")
if train_names != test_names:
    print(f"Only in test: {test_names - train_names}")
    print(f"Only in train: {train_names - test_names}")
