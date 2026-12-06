"""
Create a clean copy of the dataset using only Python-visible directories.
This should avoid any Windows filesystem quirks.
"""
import shutil
from pathlib import Path

data_dir = Path("data/kaggle_covers")
train_src = data_dir / "train"
test_src = data_dir / "test"

clean_dir = data_dir / "clean"

# Create clean directories
clean_train = clean_dir / "train"
clean_test = clean_dir / "test"

if clean_dir.exists():
    shutil.rmtree(clean_dir)
    
clean_train.mkdir(parents=True)
clean_test.mkdir(parents=True)

# Get classes that Python can see as directories in BOTH train and test
train_classes = set(d.name for d in train_src.iterdir() if d.is_dir())
test_classes = set(d.name for d in test_src.iterdir() if d.is_dir())

common_classes = sorted(train_classes & test_classes)
print(f"Common classes (python-visible): {len(common_classes)}")

# Copy each class
for cls in common_classes:
    # Copy from train
    src = train_src / cls
    dst = clean_train / cls
    shutil.copytree(src, dst)
    
    # Copy from test
    src = test_src / cls
    dst = clean_test / cls
    shutil.copytree(src, dst)
    
    train_count = len(list((clean_train / cls).glob("*")))
    test_count = len(list((clean_test / cls).glob("*")))
    #print(f"{cls}: train={train_count}, test={test_count}")

# Verify
final_train = sorted(d.name for d in clean_train.iterdir() if d.is_dir())
final_test = sorted(d.name for d in clean_test.iterdir() if d.is_dir())
print(f"\nClean train classes: {len(final_train)}")
print(f"Clean test classes: {len(final_test)}")
print(f"Classes match: {final_train == final_test}")

train_imgs = sum(len(list((clean_train / c).glob("*"))) for c in final_train)
test_imgs = sum(len(list((clean_test / c).glob("*"))) for c in final_test)
print(f"Train images: {train_imgs}")
print(f"Test images: {test_imgs}")

print(f"\nClean dataset created at: {clean_dir.absolute()}")
