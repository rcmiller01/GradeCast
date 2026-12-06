"""
Test improved VLM prompt on a subset of images to compare quality.
"""

import asyncio
import sys
from pathlib import Path
from test_vlm_direct import test_image

async def test_subset(ollama_url: str = "http://localhost:11434"):
    """Test improved prompt on representative images."""

    test_images = [
        "batman47_good.jpg",          # Had false positives (dirt, color_fade)
        "IMG_0262.jpg",                 # Clean copy (should still be 0)
        "PXL_20251217_222146689.jpg",  # Heavy damage (should detect more)
        "PXL_20251217_222232922.jpg",  # Edge false positives (table border)
    ]

    images_dir = Path("data/test_images")

    print("="*70)
    print("TESTING IMPROVED VLM PROMPT")
    print("="*70)
    print("\nChanges:")
    print("1. Explicit instruction to ignore background/table edges")
    print("2. Strict bbox format enforcement [x, y, width, height]")
    print("3. Better rules for color_fade (localized only)")
    print("4. Examples of correct bbox format")
    print("5. Clearer defect definitions")
    print("\n" + "="*70)

    for image_name in test_images:
        image_path = images_dir / image_name
        if image_path.exists():
            await test_image(image_path, ollama_url)
        else:
            print(f"\n[WARNING] Image not found: {image_path}")

    print("\n" + "="*70)
    print("COMPARISON INSTRUCTIONS")
    print("="*70)
    print("\nCompare new results in data/vlm_test_results/ with:")
    print("1. Previous detections (before prompt improvement)")
    print("2. Check if table edge false positives are gone")
    print("3. Verify bbox format is consistent [x, y, width, height]")
    print("4. Look for improved detection of missed defects")
    print("\nTo visualize: poetry run python scripts/visualize_vlm_results.py")

if __name__ == "__main__":
    ollama_url = "http://localhost:11434"
    if len(sys.argv) > 1:
        ollama_url = sys.argv[1]

    asyncio.run(test_subset(ollama_url))
