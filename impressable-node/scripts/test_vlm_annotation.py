"""
Test VLM auto-annotation quality on sample images.
This script runs the existing Qwen3-VL backend on test images and exports COCO-format annotations.
"""

import asyncio
import json
from pathlib import Path
from PIL import Image
import sys

# Add parent directory to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from app.services.vision_client import VisionClient
import os


async def test_vlm_annotation(image_path: Path, output_dir: Path):
    """
    Run VLM on a single image and return COCO-format annotations.
    """
    print(f"\n{'='*60}")
    print(f"Testing: {image_path.name}")
    print(f"{'='*60}")

    # Load image
    if not image_path.exists():
        print(f"ERROR: Image not found: {image_path}")
        return None

    with open(image_path, 'rb') as f:
        image_bytes = f.read()

    # Get image dimensions
    img = Image.open(image_path)
    width, height = img.size
    print(f"Image size: {width}x{height}")

    # Initialize VLM client
    # Use environment variables or defaults
    base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    model = os.getenv("OLLAMA_MODEL", "qwen2-vl:7b")

    client = VisionClient(
        base_url=base_url,
        model=model
    )

    # Set region context for debug output
    client._current_region_context = "test_full"

    # Run vision analysis
    print("\nRunning VLM analysis...")
    try:
        result = await client.analyze_image(
            image_data=image_bytes,
            role="front_cover"
        )

        print(f"\nDetected {len(result.defects)} defects:")

        # Convert to COCO format
        coco_annotations = []

        for i, defect in enumerate(result.defects, 1):
            # Convert 0-1000 virtual canvas to pixel coordinates
            x1 = defect.bbox[0] / 1000 * width
            y1 = defect.bbox[1] / 1000 * height
            x2 = defect.bbox[2] / 1000 * width
            y2 = defect.bbox[3] / 1000 * height

            bbox_width = x2 - x1
            bbox_height = y2 - y1
            area = bbox_width * bbox_height

            print(f"  {i}. {defect.type:20s} | conf={defect.confidence:.2f} | "
                  f"bbox=[{x1:4.0f},{y1:4.0f},{bbox_width:4.0f},{bbox_height:4.0f}] | "
                  f"severity={defect.severity}")

            coco_annotations.append({
                "bbox": [x1, y1, bbox_width, bbox_height],
                "area": area,
                "category_name": defect.type,
                "confidence": defect.confidence,
                "severity": defect.severity,
                "iscrowd": 0,
                "segmentation": []  # VLM doesn't provide masks
            })

        # Save annotations to JSON
        output_file = output_dir / f"{image_path.stem}_vlm_annotations.json"
        output_data = {
            "image": {
                "file_name": image_path.name,
                "width": width,
                "height": height
            },
            "annotations": coco_annotations,
            "defect_count": len(coco_annotations),
            "grade": {
                "current": result.current_grade,
                "potential": result.potential_grade
            }
        }

        with open(output_file, 'w') as f:
            json.dump(output_data, f, indent=2)

        print(f"\n✓ Saved annotations to: {output_file}")
        print(f"  Grade: {result.current_grade} (potential: {result.potential_grade})")

        return output_data

    except Exception as e:
        print(f"\nERROR: VLM analysis failed: {e}")
        import traceback
        traceback.print_exc()
        return None


async def test_multiple_images(image_dir: Path, output_dir: Path, limit: int = 5):
    """
    Test VLM on multiple images and generate summary report.
    """
    # Create output directory
    output_dir.mkdir(parents=True, exist_ok=True)

    # Find image files
    image_patterns = ['*.png', '*.jpg', '*.jpeg', '*.PNG', '*.JPG', '*.JPEG']
    image_files = []

    for pattern in image_patterns:
        image_files.extend(image_dir.glob(pattern))

    if not image_files:
        print(f"ERROR: No images found in {image_dir}")
        print("Please add some test images to this directory first.")
        return

    # Limit number of tests
    image_files = sorted(image_files)[:limit]

    print(f"\nFound {len(image_files)} images to test")
    print(f"Output directory: {output_dir}")

    # Test each image
    results = []
    for image_path in image_files:
        result = await test_vlm_annotation(image_path, output_dir)
        if result:
            results.append(result)

        # Small delay between requests
        await asyncio.sleep(1)

    # Generate summary report
    if results:
        print(f"\n{'='*60}")
        print("SUMMARY REPORT")
        print(f"{'='*60}")

        total_defects = sum(r['defect_count'] for r in results)
        avg_defects = total_defects / len(results)

        print(f"\nImages processed: {len(results)}")
        print(f"Total defects detected: {total_defects}")
        print(f"Average defects per image: {avg_defects:.1f}")

        # Defect type distribution
        defect_types = {}
        for result in results:
            for ann in result['annotations']:
                dtype = ann['category_name']
                defect_types[dtype] = defect_types.get(dtype, 0) + 1

        print(f"\nDefect type distribution:")
        for dtype, count in sorted(defect_types.items(), key=lambda x: x[1], reverse=True):
            print(f"  {dtype:25s}: {count:3d} ({100*count/total_defects:5.1f}%)")

        # Confidence distribution
        confidences = [ann['confidence'] for r in results for ann in r['annotations']]
        avg_conf = sum(confidences) / len(confidences)
        min_conf = min(confidences)
        max_conf = max(confidences)

        print(f"\nConfidence scores:")
        print(f"  Average: {avg_conf:.3f}")
        print(f"  Range:   {min_conf:.3f} - {max_conf:.3f}")

        # Low confidence detections (< 0.7)
        low_conf_count = sum(1 for c in confidences if c < 0.7)
        print(f"  Low confidence (<0.7): {low_conf_count} ({100*low_conf_count/len(confidences):.1f}%)")

        # Grade distribution
        grades = [r['grade']['current'] for r in results]
        print(f"\nGrades assigned:")
        for i, (result, grade) in enumerate(zip(results, grades), 1):
            print(f"  {i}. {result['image']['file_name']:30s}: {grade}")

        print(f"\n✓ Test complete! Check {output_dir} for detailed annotations.")
        print(f"\nNext steps:")
        print(f"  1. Review the annotations visually (open images + JSON files)")
        print(f"  2. Estimate manual correction time needed")
        print(f"  3. If quality is good (>80% accurate), proceed with annotation UI")
        print(f"  4. If quality is poor (<50% accurate), may need more manual work")


if __name__ == '__main__':
    # Configuration
    IMAGE_DIR = Path("data/test_images")  # Put 5-10 test images here
    OUTPUT_DIR = Path("data/vlm_test_results")
    NUM_IMAGES = 5

    # Create test image directory if it doesn't exist
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)

    # Run tests
    asyncio.run(test_multiple_images(IMAGE_DIR, OUTPUT_DIR, limit=NUM_IMAGES))
