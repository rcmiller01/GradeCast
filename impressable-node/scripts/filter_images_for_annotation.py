#!/usr/bin/env python3
"""
Filter images for annotation to stay within rate limits.
Priority: Front covers of each comic (image ending in _1.jpg)
"""
import json
from pathlib import Path

def filter_front_covers(images_dir: Path, completed_file: Path, max_images: int = 500):
    """Get list of front cover images to annotate."""

    # Load completed
    with open(completed_file) as f:
        completed = json.load(f)
        completed_names = {img['image_name'] for img in completed['images']}

    # Get all images
    all_images = sorted(list(images_dir.glob("*.jpg")))

    # Filter to front covers (ending in _1.jpg) and not completed
    front_covers = [
        img for img in all_images
        if img.name.endswith('_1.jpg') and img.name not in completed_names
    ]

    # Limit to max_images
    selected = front_covers[:max_images]

    print(f"Total images: {len(all_images)}")
    print(f"Front covers: {len(front_covers)}")
    print(f"Already completed: {len(completed_names)}")
    print(f"Selected for annotation: {len(selected)}")

    return selected

if __name__ == "__main__":
    images_dir = Path("data/test_images")
    completed_file = Path("data/vlm_annotations_gpt4o_sahi_completed_205.json")

    selected = filter_front_covers(images_dir, completed_file, max_images=500)

    # Save to file list
    with open("data/filtered_images.txt", "w") as f:
        for img in selected:
            f.write(f"{img}\n")

    print(f"\nSaved {len(selected)} image paths to data/filtered_images.txt")
