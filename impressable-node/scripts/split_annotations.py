"""Split VLM annotations into train/val sets for defect detection training."""
import json
import random
from pathlib import Path

def split_coco_annotations(input_path: Path, train_ratio: float = 0.8, seed: int = 42):
    """Split COCO annotations into train and val sets."""
    random.seed(seed)
    
    with open(input_path) as f:
        data = json.load(f)
    
    # Get all image IDs
    image_ids = [img["id"] for img in data["images"]]
    random.shuffle(image_ids)
    
    # Split
    n_train = int(len(image_ids) * train_ratio)
    train_ids = set(image_ids[:n_train])
    val_ids = set(image_ids[n_train:])
    
    # Create train dataset
    train_data = {
        "info": data["info"],
        "licenses": data["licenses"],
        "categories": data["categories"],
        "images": [img for img in data["images"] if img["id"] in train_ids],
        "annotations": [ann for ann in data["annotations"] if ann["image_id"] in train_ids]
    }
    
    # Create val dataset  
    val_data = {
        "info": data["info"],
        "licenses": data["licenses"],
        "categories": data["categories"],
        "images": [img for img in data["images"] if img["id"] in val_ids],
        "annotations": [ann for ann in data["annotations"] if ann["image_id"] in val_ids]
    }
    
    # Save
    train_path = input_path.parent / "vlm_annotations_train.json"
    val_path = input_path.parent / "vlm_annotations_val.json"
    
    with open(train_path, "w") as f:
        json.dump(train_data, f, indent=2)
    
    with open(val_path, "w") as f:
        json.dump(val_data, f, indent=2)
    
    print(f"Train: {len(train_data['images'])} images, {len(train_data['annotations'])} annotations")
    print(f"Val: {len(val_data['images'])} images, {len(val_data['annotations'])} annotations")
    print(f"Saved to: {train_path} and {val_path}")
    
    return train_path, val_path

if __name__ == "__main__":
    split_coco_annotations(Path("data/vlm_annotations_v1.json"))
