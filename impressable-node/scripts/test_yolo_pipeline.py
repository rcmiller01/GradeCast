"""
End-to-End Test: YOLO-First Pipeline with VLM Fallback

Tests:
1. Known defects -> YOLO should catch
2. Subtle/unusual defects -> VLM fallback should trigger
3. Log pipeline decisions and results
"""

import asyncio
import logging
import time
from pathlib import Path
from typing import List

# Setup logging to see pipeline decisions
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(name)s] %(message)s',
    datefmt='%H:%M:%S'
)

# Add project to path
import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from app.config import Settings
from app.services.vision_ensemble import VisionEnsemble


async def test_single_image(ensemble: VisionEnsemble, image_path: Path, description: str):
    """Test a single image and print results."""
    print(f"\n{'='*70}")
    print(f"TEST: {description}")
    print(f"Image: {image_path.name}")
    print('='*70)
    
    if not image_path.exists():
        print(f"  [SKIP] Image not found: {image_path}")
        return None
    
    start_time = time.time()
    
    try:
        result = await ensemble.run(str(image_path), role="full_analysis")
        elapsed = time.time() - start_time
        
        print(f"\n  Mode: {result.mode}")
        print(f"  Time: {elapsed:.2f}s")
        print(f"  Defects found: {len(result.defects)}")
        
        if result.defects:
            print("\n  Defects:")
            for i, d in enumerate(result.defects):
                source = getattr(d, 'source', 'unknown')
                print(f"    {i+1}. [{source.upper()}] {d.type} (conf={d.confidence:.2f})")
                if d.description:
                    desc_short = d.description[:60] + "..." if len(d.description) > 60 else d.description
                    print(f"        {desc_short}")
        
        return {
            "image": image_path.name,
            "description": description,
            "mode": result.mode,
            "elapsed": elapsed,
            "defect_count": len(result.defects),
            "defects": [(d.type, d.confidence, getattr(d, 'source', 'unknown')) for d in result.defects]
        }
        
    except Exception as e:
        print(f"  [ERROR] {e}")
        return None


async def run_pipeline_tests():
    """Run E2E tests on the YOLO-first pipeline."""
    print("\n" + "="*70)
    print("YOLO-FIRST PIPELINE END-TO-END TESTS")
    print("="*70)
    
    # Initialize ensemble
    settings = Settings()
    ensemble = VisionEnsemble(settings)
    
    # Report backends loaded
    print("\nBackends loaded:")
    for backend in ensemble.backends:
        print(f"  - {backend.name()}")
    
    # Test images directory
    test_images_dir = Path("data/test_images")
    
    # Select test cases
    test_cases = [
        # Known defects - YOLO should catch these
        ("7193876.jpg", "CGC 9.4 slab - should find official_grade only"),
        ("batman47_good.jpg", "Good condition comic - few defects expected"),
        ("8211385.jpg", "Slabbed comic - test YOLO on common defects"),
        
        # Try to find images with more/fewer defects based on VLM annotations
    ]
    
    # Add some random images from the dataset
    all_images = list(test_images_dir.glob("*.jpg"))[:5]
    for img in all_images:
        if img.name not in [tc[0] for tc in test_cases]:
            test_cases.append((img.name, f"Random sample: {img.name}"))
    
    results = []
    
    for filename, description in test_cases:
        image_path = test_images_dir / filename
        result = await test_single_image(ensemble, image_path, description)
        if result:
            results.append(result)
    
    # Summary
    print("\n" + "="*70)
    print("TEST SUMMARY")
    print("="*70)
    
    yolo_only = sum(1 for r in results if "yolo" in r["mode"] and "vlm" not in r["mode"])
    vlm_fallback = sum(1 for r in results if "vlm" in r["mode"])
    
    print(f"\nTotal tests: {len(results)}")
    print(f"YOLO-only paths: {yolo_only}")
    print(f"VLM fallback paths: {vlm_fallback}")
    
    avg_time = sum(r["elapsed"] for r in results) / len(results) if results else 0
    print(f"Average time: {avg_time:.2f}s")
    
    print("\nPer-image results:")
    for r in results:
        path_type = "YOLO" if "yolo" in r["mode"] and "vlm" not in r["mode"] else "VLM"
        print(f"  {r['image']}: {r['defect_count']} defects ({path_type}, {r['elapsed']:.2f}s)")
    
    return results


if __name__ == "__main__":
    results = asyncio.run(run_pipeline_tests())
