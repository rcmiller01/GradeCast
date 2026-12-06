"""
Simple VLM test - uses the existing /analyze API endpoint.
Much simpler than trying to import internal classes.
"""

import asyncio
import httpx
import json
from pathlib import Path
from PIL import Image

async def test_image(image_path: Path, backend_url: str = "http://localhost:5031"):
    """Test a single image via the API."""

    print(f"\n{'='*60}")
    print(f"Testing: {image_path.name}")
    print(f"{'='*60}")

    # Get image dimensions
    img = Image.open(image_path)
    width, height = img.size
    print(f"Image size: {width}x{height}")

    # Call API
    print("\nCalling /analyze endpoint...")

    async with httpx.AsyncClient(timeout=300.0) as client:
        with open(image_path, 'rb') as f:
            files = {'file': (image_path.name, f, 'image/jpeg')}
            data = {'role': 'front_cover'}

            response = await client.post(
                f"{backend_url}/analyze",
                files=files,
                data=data
            )

    if response.status_code != 200:
        print(f"ERROR: API returned {response.status_code}")
        print(response.text)
        return None

    result = response.json()

    # Extract defects
    defects = result.get('defects', [])
    print(f"\nDetected {len(defects)} defects:")

    # Save to JSON
    output_dir = Path("data/vlm_test_results")
    output_dir.mkdir(parents=True, exist_ok=True)

    output_file = output_dir / f"{image_path.stem}_vlm_annotations.json"

    # Convert to COCO format
    coco_annotations = []
    for i, defect in enumerate(defects, 1):
        # Convert 0-1000 virtual canvas to pixel coordinates
        x1 = defect['bbox'][0] / 1000 * width
        y1 = defect['bbox'][1] / 1000 * height
        x2 = defect['bbox'][2] / 1000 * width
        y2 = defect['bbox'][3] / 1000 * height

        bbox_width = x2 - x1
        bbox_height = y2 - y1
        area = bbox_width * bbox_height

        print(f"  {i}. {defect['type']:20s} | conf={defect.get('confidence', 0):.2f} | "
              f"bbox=[{x1:4.0f},{y1:4.0f},{bbox_width:4.0f},{bbox_height:4.0f}] | "
              f"severity={defect.get('severity', 'unknown')}")

        coco_annotations.append({
            "bbox": [x1, y1, bbox_width, bbox_height],
            "area": area,
            "category_name": defect['type'],
            "confidence": defect.get('confidence', 0.0),
            "severity": defect.get('severity', 'unknown'),
            "iscrowd": 0,
            "segmentation": []
        })

    # Save
    output_data = {
        "image": {
            "file_name": image_path.name,
            "width": width,
            "height": height
        },
        "annotations": coco_annotations,
        "defect_count": len(coco_annotations),
        "grade": {
            "current": result.get('current_grade', 'unknown'),
            "potential": result.get('potential_grade', 'unknown')
        }
    }

    with open(output_file, 'w') as f:
        json.dump(output_data, f, indent=2)

    print(f"\n[OK] Saved annotations to: {output_file}")
    print(f"  Grade: {result.get('current_grade')} (potential: {result.get('potential_grade')})")

    return output_data

async def main():
    # Find test images
    image_dir = Path("data/test_images")
    image_patterns = ['*.png', '*.jpg', '*.jpeg', '*.PNG', '*.JPG', '*.JPEG']
    image_files = []

    for pattern in image_patterns:
        image_files.extend(image_dir.glob(pattern))

    # Exclude README
    image_files = [f for f in image_files if f.suffix.lower() in ['.png', '.jpg', '.jpeg']]

    if not image_files:
        print(f"ERROR: No images found in {image_dir}")
        return

    image_files = sorted(image_files)
    print(f"\nFound {len(image_files)} images to test")
    print(f"Output directory: data/vlm_test_results")

    # Check if backend is running
    backend_url = "http://localhost:5031"
    print(f"\nChecking if backend is running at {backend_url}...")

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(f"{backend_url}/health")
            print(f"[OK] Backend is running (status: {response.status_code})")
    except Exception as e:
        print(f"\n[WARNING] WARNING: Could not verify backend status: {e}")
        print(f"Attempting to continue anyway...")
        # Don't return - try to proceed anyway

    # Test each image
    results = []
    for image_path in image_files:
        try:
            result = await test_image(image_path, backend_url)
            if result:
                results.append(result)
            await asyncio.sleep(1)  # Small delay between requests
        except Exception as e:
            print(f"\nERROR testing {image_path.name}: {e}")
            import traceback
            traceback.print_exc()

    # Summary
    if results:
        print(f"\n{'='*60}")
        print("SUMMARY REPORT")
        print(f"{'='*60}")

        total_defects = sum(r['defect_count'] for r in results)
        avg_defects = total_defects / len(results) if results else 0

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

        # Grades
        print(f"\nGrades assigned:")
        for i, result in enumerate(results, 1):
            print(f"  {i}. {result['image']['file_name']:30s}: {result['grade']['current']}")

        print(f"\n[OK] Test complete! Results saved to data/vlm_test_results/")
        print(f"\nNext step: Run visualization")
        print(f"  poetry run python scripts/visualize_annotations.py")

if __name__ == '__main__':
    asyncio.run(main())
