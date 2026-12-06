#!/usr/bin/env python3
"""
Select 50 unannotated images from remaining images for unseen test set.
"""
import json
from pathlib import Path


def main():
    # Load the 411 annotated images
    annotation_file = Path('data/vlm_annotations_final_411.json')
    print(f'Loading annotations from: {annotation_file}')

    with open(annotation_file) as f:
        annotated_data = json.load(f)

    annotated_names = {img['image_name'] for img in annotated_data['images']}
    print(f'Loaded {len(annotated_names)} annotated image names')

    # Get all images
    images_dir = Path('data/test_images')
    all_images = list(images_dir.glob('*.jpg'))
    print(f'Found {len(all_images)} total images')

    # Filter to unannotated
    remaining_images = [img for img in all_images if img.name not in annotated_names]
    print(f'Found {len(remaining_images)} unannotated images')

    # Select first 50 (sorted for reproducibility)
    unseen_test = sorted(remaining_images)[:50]
    print(f'\nSelected {len(unseen_test)} images for unseen test set')

    # Save to file
    output_file = Path('data/unseen_test_50.txt')
    with open(output_file, 'w') as f:
        for img in unseen_test:
            f.write(f'{img}\n')

    print(f'Saved to: {output_file}')
    print(f'\nFirst 5 images:')
    for img in unseen_test[:5]:
        print(f'  {img.name}')


if __name__ == '__main__':
    main()
