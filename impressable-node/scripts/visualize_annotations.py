"""
Visualize VLM annotations by drawing bounding boxes on images.
Helps assess annotation quality visually.
"""

import json
from pathlib import Path
import cv2
import numpy as np


# Color map for different defect types
DEFECT_COLORS = {
    'spine_tick': (255, 107, 107),        # Red
    'corner_blunt': (78, 205, 196),       # Cyan
    'corner_crease': (69, 183, 209),      # Blue
    'edge_wear': (255, 160, 122),         # Light orange
    'surface_crease': (152, 216, 200),    # Mint
    'color_break': (255, 107, 107),       # Red
    'tear': (245, 101, 101),              # Dark red
    'missing_piece': (197, 48, 48),       # Darker red
    'stain': (237, 137, 54),              # Orange
    'foxing': (245, 176, 65),             # Yellow-orange
    'soiling': (168, 162, 158),           # Gray
    'spine_roll': (72, 52, 212),          # Purple
    'spine_split': (99, 110, 250),        # Light purple
    'unknown': (136, 136, 136),           # Gray
}


def visualize_annotation(image_path: Path, annotation_path: Path, output_path: Path):
    """
    Draw bounding boxes on image based on annotations.
    """
    # Load image
    image = cv2.imread(str(image_path))
    if image is None:
        print(f"ERROR: Could not load image: {image_path}")
        return

    # Load annotations
    with open(annotation_path, 'r') as f:
        data = json.load(f)

    # Draw each annotation
    for ann in data['annotations']:
        # Get bbox (COCO format: [x, y, width, height])
        x, y, w, h = ann['bbox']
        x1, y1 = int(x), int(y)
        x2, y2 = int(x + w), int(y + h)

        # Get color for defect type
        defect_type = ann['category_name']
        color = DEFECT_COLORS.get(defect_type, (255, 255, 255))

        # Draw bounding box
        thickness = 3
        cv2.rectangle(image, (x1, y1), (x2, y2), color, thickness)

        # Draw label background
        label = f"{defect_type} ({ann['confidence']:.2f})"
        font = cv2.FONT_HERSHEY_SIMPLEX
        font_scale = 0.6
        font_thickness = 2

        (text_w, text_h), baseline = cv2.getTextSize(label, font, font_scale, font_thickness)

        # Label background rectangle
        cv2.rectangle(
            image,
            (x1, y1 - text_h - 10),
            (x1 + text_w + 10, y1),
            color,
            -1  # Filled
        )

        # Label text
        cv2.putText(
            image,
            label,
            (x1 + 5, y1 - 5),
            font,
            font_scale,
            (255, 255, 255),  # White text
            font_thickness
        )

    # Add summary text
    summary = f"Defects: {len(data['annotations'])} | Grade: {data['grade']['current']} (potential: {data['grade']['potential']})"
    cv2.putText(
        image,
        summary,
        (10, 30),
        cv2.FONT_HERSHEY_SIMPLEX,
        1.0,
        (0, 255, 0),
        2
    )

    # Save annotated image
    cv2.imwrite(str(output_path), image)
    print(f"✓ Saved visualization: {output_path}")


def visualize_all(results_dir: Path, output_dir: Path):
    """
    Visualize all annotation results.
    """
    output_dir.mkdir(parents=True, exist_ok=True)

    # Find all annotation JSON files
    annotation_files = list(results_dir.glob("*_vlm_annotations.json"))

    if not annotation_files:
        print(f"No annotation files found in {results_dir}")
        return

    print(f"\nVisualizing {len(annotation_files)} annotations...")

    for ann_path in annotation_files:
        # Load annotation to get original image filename
        with open(ann_path, 'r') as f:
            data = json.load(f)

        image_filename = data['image']['file_name']

        # Find original image (check test_images directory)
        image_dir = Path("data/test_images")
        image_path = image_dir / image_filename

        if not image_path.exists():
            print(f"WARNING: Original image not found: {image_path}")
            continue

        # Output path
        output_path = output_dir / f"{ann_path.stem}_visualized.jpg"

        # Visualize
        visualize_annotation(image_path, ann_path, output_path)

    print(f"\n✓ All visualizations saved to: {output_dir}")
    print(f"\nOpen these images to assess VLM annotation quality:")
    for img_path in sorted(output_dir.glob("*_visualized.jpg")):
        print(f"  - {img_path}")


if __name__ == '__main__':
    RESULTS_DIR = Path("data/vlm_test_results")
    OUTPUT_DIR = Path("data/vlm_visualizations")

    visualize_all(RESULTS_DIR, OUTPUT_DIR)
