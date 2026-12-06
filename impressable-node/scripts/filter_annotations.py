"""Filter VLM annotations to only include images that exist in the expected locations."""
import json
from pathlib import Path

def filter_existing_images(input_path: Path, image_root: Path, output_suffix: str = "_filtered"):
    """Remove images that don't exist from COCO annotations."""
    with open(input_path) as f:
        data = json.load(f)
    
    # Check which images exist
    valid_image_ids = set()
    missing_count = 0
    
    for img in data["images"]:
        img_path = image_root / img["file_name"]
        if img_path.exists():
            valid_image_ids.add(img["id"])
        else:
            missing_count += 1
            print(f"Missing: {img['file_name']}")
    
    if missing_count:
        print(f"\n{missing_count} images not found, filtering...")
    
    # Filter to only valid images
    filtered_data = {
        "info": data["info"],
        "licenses": data["licenses"],
        "categories": data["categories"],
        "images": [img for img in data["images"] if img["id"] in valid_image_ids],
        "annotations": [ann for ann in data["annotations"] if ann["image_id"] in valid_image_ids]
    }
    
    # Save filtered version
    output_path = input_path.parent / f"{input_path.stem}{output_suffix}.json"
    with open(output_path, "w") as f:
        json.dump(filtered_data, f, indent=2)
    
    print(f"\nOriginal: {len(data['images'])} images, {len(data['annotations'])} annotations")
    print(f"Filtered: {len(filtered_data['images'])} images, {len(filtered_data['annotations'])} annotations")
    print(f"Saved to: {output_path}")
    
    return output_path

if __name__ == "__main__":
    image_root = Path("data/test_images")
    
    # Filter both train and val
    for json_file in ["data/vlm_annotations_train.json", "data/vlm_annotations_val.json"]:
        print(f"\n{'='*60}")
        print(f"Filtering: {json_file}")
        print('='*60)
        filter_existing_images(Path(json_file), image_root)
