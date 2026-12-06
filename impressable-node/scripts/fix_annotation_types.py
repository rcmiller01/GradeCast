"""Fix VLM annotations to use integer image IDs as required by detection training."""
import json
from pathlib import Path

def fix_annotation_types(input_path: Path):
    """Convert string image_ids to integers."""
    with open(input_path) as f:
        data = json.load(f)
    
    # Create mapping from string ID to integer ID
    id_mapping = {}
    for i, img in enumerate(data["images"]):
        old_id = img["id"]
        new_id = i + 1  # 1-indexed integers
        id_mapping[old_id] = new_id
        img["id"] = new_id
    
    # Update annotations to use new integer IDs
    for ann in data["annotations"]:
        old_id = ann["image_id"]
        if old_id in id_mapping:
            ann["image_id"] = id_mapping[old_id]
    
    # Save back to same file
    with open(input_path, "w") as f:
        json.dump(data, f, indent=2)
    
    print(f"Fixed {len(id_mapping)} image IDs in {input_path}")
    return input_path

if __name__ == "__main__":
    for json_file in [
        "data/vlm_annotations_train_filtered.json",
        "data/vlm_annotations_val_filtered.json"
    ]:
        fix_annotation_types(Path(json_file))
