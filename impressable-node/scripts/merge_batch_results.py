#!/usr/bin/env python3
"""
Merge batch annotation results into a cumulative file.
"""
import json
import sys
from pathlib import Path
from datetime import datetime

def merge_results(skip_file, new_batch_file, output_file):
    """Merge new batch results into the skip file."""

    # Load existing results
    if Path(skip_file).exists():
        with open(skip_file) as f:
            existing = json.load(f)
            existing_images = existing.get('images', [])
    else:
        existing_images = []

    # Load new batch
    if Path(new_batch_file).exists():
        with open(new_batch_file) as f:
            new_batch = json.load(f)
            new_images = new_batch.get('images', [])
    else:
        print(f"No new batch file found: {new_batch_file}")
        return

    # Get existing image names for deduplication
    existing_names = {img['image_name'] for img in existing_images}

    # Add only new images
    added = 0
    for img in new_images:
        if img['image_name'] not in existing_names:
            existing_images.append(img)
            existing_names.add(img['image_name'])
            added += 1

    # Save merged results
    merged = {
        "timestamp": datetime.now().isoformat(),
        "total": len(existing_images),
        "images": existing_images
    }

    with open(output_file, 'w') as f:
        json.dump(merged, f, indent=2)

    print(f"Merged {added} new images into {output_file}")
    print(f"Total images: {len(existing_images)}")

if __name__ == "__main__":
    if len(sys.argv) != 4:
        print("Usage: merge_batch_results.py <skip_file> <new_batch_file> <output_file>")
        sys.exit(1)

    merge_results(sys.argv[1], sys.argv[2], sys.argv[3])
