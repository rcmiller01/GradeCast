import json
import sys
from pathlib import Path
from collections import defaultdict

def verify_integrity(manifest_dir: str):
    print(f"Verifying split integrity in {manifest_dir}...")
    manifest_path = Path(manifest_dir)
    
    splits = ["train", "val", "test"]
    image_to_split = {}
    parent_to_split = defaultdict(set)
    
    errors = []
    
    for split in splits:
        jsonl_path = manifest_path / f"{split}.jsonl"
        if not jsonl_path.exists():
            print(f"Warning: {jsonl_path} not found.")
            continue
            
        print(f"Loading {split}...")
        with open(jsonl_path, "r") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                    img_path = entry.get("image_path")
                    meta = entry.get("metadata", {})
                    
                    # Check 1: Duplicate images across splits
                    if img_path in image_to_split:
                        errors.append(f"Duplicate Image: {img_path} found in {image_to_split[img_path]} and {split}")
                    image_to_split[img_path] = split
                    
                    # Check 2: Leakage via parent image (augmentations/tiles)
                    # Assuming metadata contains 'parent_id' or we derive it from filename
                    # If 'parent_filename' or 'comic_id' + 'view' is the key.
                    # Let's use comic_id + view as the grouping key for now, 
                    # as augmentations usually come from the same source view.
                    comic_id = meta.get("comic_id")
                    view = meta.get("view")
                    if comic_id and view:
                        key = f"{comic_id}_{view}"
                        parent_to_split[key].add(split)
                        
                except json.JSONDecodeError:
                    pass

    # Analyze Parent Leakage
    for key, splits_present in parent_to_split.items():
        if len(splits_present) > 1:
            # It is generally bad if augmentations of the same image end up in train AND val/test.
            # However, different VIEWS of the same comic (front vs back) can be in different splits 
            # ONLY IF we are treating them as independent samples. 
            # But usually we split by Comic ID to be safe.
            # If the key is just comic_id, then we are checking comic-level split.
            # If the key is comic_id + view, we are checking view-level split.
            # Strongest check: Split by Comic ID.
            pass

    # Let's re-scan strictly by Comic ID to ensure no comic leaks across splits
    comic_to_split = defaultdict(set)
    for split in splits:
        jsonl_path = manifest_path / f"{split}.jsonl"
        if not jsonl_path.exists(): continue
        with open(jsonl_path, "r") as f:
            for line in f:
                entry = json.loads(line)
                cid = entry.get("metadata", {}).get("comic_id")
                if cid:
                    comic_to_split[cid].add(split)

    for cid, splits_set in comic_to_split.items():
        if len(splits_set) > 1:
             errors.append(f"Data Leakage: Comic {cid} is present in multiple splits: {splits_set}")

    if errors:
        print("\nFAILED: Integrity violations found:")
        for e in errors:
            print(f"  - {e}")
        sys.exit(1)
    else:
        print("\nSUCCESS: No data leakage detected.")

if __name__ == "__main__":
    # Default to the phase 2 manifest dir
    target_dir = "dataset_manifests/v0.1_phase2"
    if len(sys.argv) > 1:
        target_dir = sys.argv[1]
    verify_integrity(target_dir)
