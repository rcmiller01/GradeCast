"""
Visualize VLM test results by drawing bounding boxes on images.
Shows defect type, severity, and description for quality assessment.
"""

import json
from pathlib import Path
import cv2
import numpy as np


# Color map for different defect types (BGR format for OpenCV)
DEFECT_COLORS = {
    'corner_crease': (0, 140, 255),      # Orange
    'edge_crease': (0, 165, 255),        # Light Orange
    'surface_crease': (0, 215, 255),     # Gold
    'corner_chip': (0, 0, 255),          # Red
    'edge_chip': (0, 69, 255),           # Dark Orange
    'surface_chip': (0, 100, 255),       # Orange Red
    'spine_stress': (255, 0, 0),         # Blue
    'spine_split': (255, 0, 128),        # Purple
    'spine_roll': (255, 128, 0),         # Sky Blue
    'color_fade': (128, 128, 128),       # Gray
    'sun_damage': (0, 255, 255),         # Yellow
    'water_damage': (255, 200, 100),     # Light Blue
    'stain': (50, 100, 200),             # Brown
    'dirt': (60, 80, 100),               # Dark Brown
    'writing': (255, 0, 255),            # Magenta
    'tear': (0, 0, 200),                 # Dark Red
    'hole': (0, 0, 128),                 # Maroon
    'missing_piece': (0, 0, 100),        # Very Dark Red
    'restoration': (0, 255, 0),          # Green
}


def visualize_vlm_result(image_path: Path, result_path: Path, output_path: Path):
    """
    Draw bounding boxes on image based on VLM results.

    Args:
        image_path: Path to original image
        result_path: Path to VLM result JSON file
        output_path: Path to save visualization
    """
    # Load image
    image = cv2.imread(str(image_path))
    if image is None:
        print(f"ERROR: Could not load image: {image_path}")
        return

    img_height, img_width = image.shape[:2]

    # Load VLM results
    with open(result_path, 'r') as f:
        data = json.load(f)

    defects = data.get('defects', [])

    if len(defects) == 0:
        # Draw "NO DEFECTS DETECTED" message
        cv2.putText(
            image,
            "NO DEFECTS DETECTED",
            (img_width // 4, img_height // 2),
            cv2.FONT_HERSHEY_SIMPLEX,
            2.0,
            (0, 255, 0),  # Green
            4
        )
    else:
        # Draw each defect
        for i, defect in enumerate(defects, 1):
            # Get bbox [x, y, width, height]
            bbox = defect.get('bbox', [0, 0, 0, 0])
            x, y, w, h = bbox
            x1, y1 = int(x), int(y)
            x2, y2 = int(x + w), int(y + h)

            # Clip to image bounds
            x1 = max(0, min(x1, img_width))
            y1 = max(0, min(y1, img_height))
            x2 = max(0, min(x2, img_width))
            y2 = max(0, min(y2, img_height))

            # Get defect info
            defect_type = defect.get('defect_type', 'unknown')
            severity = defect.get('severity', 0)
            description = defect.get('description', 'No description')

            # Get color for defect type
            color = DEFECT_COLORS.get(defect_type, (255, 255, 255))

            # Draw bounding box
            thickness = 3
            cv2.rectangle(image, (x1, y1), (x2, y2), color, thickness)

            # Draw defect number at top-left of bbox
            number_label = f"#{i}"
            cv2.circle(image, (x1, y1), 20, color, -1)
            cv2.putText(
                image,
                number_label,
                (x1 - 15, y1 + 8),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.6,
                (255, 255, 255),
                2
            )

    # Add legend at bottom with defect details
    if defects:
        legend_y = img_height - 20 - (len(defects) * 25)
        legend_x = 10

        # Dark semi-transparent background for legend
        overlay = image.copy()
        cv2.rectangle(
            overlay,
            (0, legend_y - 40),
            (img_width, img_height),
            (0, 0, 0),
            -1
        )
        cv2.addWeighted(overlay, 0.7, image, 0.3, 0, image)

        # Legend header
        cv2.putText(
            image,
            f"DEFECTS DETECTED: {len(defects)}",
            (legend_x, legend_y - 10),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.8,
            (0, 255, 255),
            2
        )

        # List each defect
        for i, defect in enumerate(defects, 1):
            defect_type = defect.get('defect_type', 'unknown')
            severity = defect.get('severity', 0)
            description = defect.get('description', '')

            # Truncate description if too long
            if len(description) > 60:
                description = description[:57] + "..."

            color = DEFECT_COLORS.get(defect_type, (255, 255, 255))

            text = f"#{i} [{severity}/10] {defect_type}: {description}"
            y_pos = legend_y + 20 + (i * 25)

            cv2.putText(
                image,
                text,
                (legend_x, y_pos),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                color,
                1
            )

    # Save annotated image
    cv2.imwrite(str(output_path), image)
    print(f"[OK] Saved visualization: {output_path.name}")


def visualize_all_vlm_results(
    results_dir: Path = Path("data/vlm_test_results"),
    images_dir: Path = Path("data/test_images"),
    output_dir: Path = Path("data/vlm_visualizations")
):
    """
    Visualize all VLM test results.
    """
    output_dir.mkdir(parents=True, exist_ok=True)

    # Find all VLM result JSON files (exclude summary.json)
    result_files = [f for f in results_dir.glob("*_vlm.json") if f.name != "summary.json"]

    if not result_files:
        print(f"No VLM result files found in {results_dir}")
        return

    print(f"\nVisualizing {len(result_files)} VLM results...")
    print("="*70)

    for result_path in sorted(result_files):
        # Load result to get original image filename
        with open(result_path, 'r') as f:
            data = json.load(f)

        image_filename = data.get('image', '')

        # Find original image
        image_path = images_dir / image_filename

        if not image_path.exists():
            print(f"[WARNING] Original image not found: {image_path}")
            continue

        # Output path
        output_path = output_dir / f"{result_path.stem}_visualized.jpg"

        # Visualize
        visualize_vlm_result(image_path, result_path, output_path)

    print("="*70)
    print(f"\n[OK] All visualizations saved to: {output_dir}")
    print("\nGenerated visualizations:")
    for img_path in sorted(output_dir.glob("*_visualized.jpg")):
        print(f"  - {img_path.name}")


if __name__ == '__main__':
    visualize_all_vlm_results()
