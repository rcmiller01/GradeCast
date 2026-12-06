"""
Auto-annotate your graded comics using VLM (Qwen3-VL).

Focuses on 5 core defect classes with highest VLM accuracy:
1. spine_stress (100% VLM accuracy)
2. corner_crease (90% VLM accuracy)
3. edge_chip (100% VLM accuracy)
4. surface_crease (78% VLM accuracy)
5. tear (easy to detect, high severity)

Features:
- Resume capability: skips already-processed images
- Timeout handling: retries failed requests
- Frequent saves: saves progress every 10 images

Usage:
    poetry run python scripts/annotate_with_vlm.py \
        --images_dir data/training_dataset \
        --output data/vlm_annotations_v1.json
"""

import argparse
import asyncio
import json
from pathlib import Path
from datetime import datetime
import sys

# Import VLM test function
sys.path.insert(0, str(Path(__file__).parent))
from test_vlm_direct import test_image, DEFECT_TYPES

# All defect classes that can be detected
ALL_DEFECT_CLASSES = [
    # Creases
    "corner_crease", "edge_crease", "surface_crease",
    # Chips
    "corner_chip", "edge_chip", "surface_chip",
    # Spine issues
    "spine_stress", "spine_split", "spine_roll",
    # Color defects
    "color_fade", "sun_damage", "water_damage",
    # Surface defects
    "stain", "dirt", "writing",
    # Structural damage
    "tear", "hole", "missing_piece", "restoration"
]

# Configuration
SAVE_INTERVAL = 10  # Save progress every N images
MAX_RETRIES = 3     # Retry failed VLM calls
RETRY_DELAY = 5     # Seconds between retries


def load_existing_annotations(output_file: Path) -> dict:
    """Load existing annotations file if it exists."""
    if output_file.exists():
        try:
            with open(output_file, 'r') as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError) as e:
            print(f"[WARN] Could not load existing annotations: {e}")
    return None


def get_processed_images(coco_dataset: dict) -> set:
    """Get set of already-processed image filenames."""
    if coco_dataset and "images" in coco_dataset:
        return {img["file_name"] for img in coco_dataset["images"]}
    return set()


def save_progress(coco_dataset: dict, output_file: Path):
    """Save current progress to file."""
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with open(output_file, 'w', encoding='utf-8') as f:
        json.dump(coco_dataset, f, indent=2, ensure_ascii=False)


async def annotate_all_images(
    images_dir: Path,
    ollama_url: str = "http://localhost:11434",
    output_file: Path = Path("data/vlm_annotations_v1.json"),
    resume: bool = True
):
    """
    Run VLM on all images and generate COCO annotations.

    Args:
        images_dir: Directory containing your graded comics
        ollama_url: Ollama API endpoint
        output_file: Output COCO JSON file
        resume: If True, skip already-processed images
    """

    print("="*70)
    print("VLM AUTO-ANNOTATION - CORE 5 DEFECT CLASSES")
    print("="*70)
    print(f"\nOllama URL: {ollama_url}")
    print(f"Output file: {output_file}")
    print(f"Resume mode: {resume}")

    # Find all images (use set to avoid duplicates from case-insensitive matching)
    image_files = set()
    for ext in ["*.jpg", "*.jpeg", "*.png", "*.JPEG", "*.JPG", "*.PNG"]:
        image_files.update(images_dir.rglob(ext))

    # Sort for consistent ordering
    image_files = sorted(image_files, key=lambda p: p.name)

    print(f"\n[OK] Found {len(image_files)} images in {images_dir}")

    if len(image_files) == 0:
        print(f"[FAIL] No images found in {images_dir}")
        print("Check directory path and ensure images exist")
        return

    # Load existing annotations for resume
    existing_dataset = None
    processed_images = set()
    
    if resume:
        existing_dataset = load_existing_annotations(output_file)
        if existing_dataset:
            processed_images = get_processed_images(existing_dataset)
            print(f"[RESUME] Found {len(processed_images)} already-processed images")

    # Initialize or reuse COCO dataset structure
    if existing_dataset:
        coco_dataset = existing_dataset
        # Get next annotation ID
        if coco_dataset["annotations"]:
            annotation_id = max(a["id"] for a in coco_dataset["annotations"]) + 1
        else:
            annotation_id = 1
    else:
        coco_dataset = {
            "info": {
                "description": "Comic Book Defect Dataset - VLM Auto-Annotated",
                "version": "1.0",
                "year": datetime.now().year,
                "contributor": "Qwen3-VL Auto-Annotation",
                "date_created": datetime.now().isoformat()
            },
            "licenses": [],
            "images": [],
            "annotations": [],
            "categories": [
                # Creases
                {"id": 1, "name": "corner_crease", "supercategory": "crease"},
                {"id": 2, "name": "edge_crease", "supercategory": "crease"},
                {"id": 3, "name": "surface_crease", "supercategory": "crease"},
                # Chips
                {"id": 4, "name": "corner_chip", "supercategory": "chip"},
                {"id": 5, "name": "edge_chip", "supercategory": "chip"},
                {"id": 6, "name": "surface_chip", "supercategory": "chip"},
                # Spine
                {"id": 7, "name": "spine_stress", "supercategory": "spine"},
                {"id": 8, "name": "spine_split", "supercategory": "spine"},
                {"id": 9, "name": "spine_roll", "supercategory": "spine"},
                # Color
                {"id": 10, "name": "color_fade", "supercategory": "color"},
                {"id": 11, "name": "sun_damage", "supercategory": "color"},
                {"id": 12, "name": "water_damage", "supercategory": "color"},
                # Surface
                {"id": 13, "name": "stain", "supercategory": "surface"},
                {"id": 14, "name": "dirt", "supercategory": "surface"},
                {"id": 15, "name": "writing", "supercategory": "surface"},
                # Structural
                {"id": 16, "name": "tear", "supercategory": "structural"},
                {"id": 17, "name": "hole", "supercategory": "structural"},
                {"id": 18, "name": "missing_piece", "supercategory": "structural"},
                {"id": 19, "name": "restoration", "supercategory": "structural"},
            ]
        }
        annotation_id = 1

    # Filter out already-processed images
    images_to_process = [
        img for img in image_files 
        if img.name not in processed_images
    ]
    
    print(f"[OK] Images to process: {len(images_to_process)} (skipping {len(processed_images)} already done)")

    if len(images_to_process) == 0:
        print("\n[DONE] All images already processed!")
        return output_file

    # Process each image
    successful = 0
    failed = 0
    total_defects = 0
    start_time = datetime.now()

    for idx, image_path in enumerate(images_to_process, 1):
        print(f"\n[{idx}/{len(images_to_process)}] Processing: {image_path.name}")

        # Retry logic
        defects = None
        last_error = None
        
        for attempt in range(MAX_RETRIES):
            try:
                # Get image dimensions
                from PIL import Image
                img = Image.open(image_path)
                width, height = img.size
                img.close()  # Close to free memory

                # Run VLM detection with timeout
                defects = await asyncio.wait_for(
                    test_image(image_path, ollama_url),
                    timeout=180.0  # 3 minute timeout per image
                )
                
                if defects is not None:
                    break  # Success
                    
            except asyncio.TimeoutError:
                last_error = "Timeout (180s)"
                print(f"  [RETRY {attempt+1}/{MAX_RETRIES}] Timeout, retrying...")
            except Exception as e:
                last_error = str(e)
                print(f"  [RETRY {attempt+1}/{MAX_RETRIES}] Error: {e}")
            
            if attempt < MAX_RETRIES - 1:
                await asyncio.sleep(RETRY_DELAY)

        if defects is None:
            print(f"  [FAIL] VLM failed for {image_path.name}: {last_error}")
            failed += 1
            continue

        # Add image to COCO dataset
        image_id = image_path.stem
        coco_dataset["images"].append({
            "id": image_id,
            "file_name": image_path.name,
            "width": width,
            "height": height,
            "date_captured": datetime.now().isoformat()
        })

        # Filter: Keep only known defect classes
        valid_defects = [d for d in defects if d.get("defect_type") in ALL_DEFECT_CLASSES]
        
        if len(valid_defects) < len(defects):
            unknown = [d.get("defect_type") for d in defects if d.get("defect_type") not in ALL_DEFECT_CLASSES]
            print(f"  [WARN] Filtered out unknown types: {unknown}")

        print(f"  [OK] Detected {len(defects)} defects ({len(valid_defects)} valid)")

        # Add annotations
        for defect in valid_defects:
            defect_type = defect.get("defect_type")

            # Get category ID
            category = next((c for c in coco_dataset["categories"] if c["name"] == defect_type), None)
            if not category:
                continue

            bbox = defect.get("bbox", [0, 0, 10, 10])
            severity = defect.get("severity", 5)
            description = defect.get("description", "")

            # Add to COCO annotations
            coco_dataset["annotations"].append({
                "id": annotation_id,
                "image_id": image_id,
                "category_id": category["id"],
                "bbox": bbox,  # [x, y, width, height]
                "area": bbox[2] * bbox[3],
                "segmentation": [],
                "iscrowd": 0,
                "attributes": {
                    "severity": severity,
                    "description": description,
                    "confidence": 0.7,  # VLM confidence
                    "source": "vlm",
                    "annotator": "qwen3-vl",
                    "timestamp": datetime.now().isoformat()
                }
            })
            annotation_id += 1
            total_defects += 1

        successful += 1

        # Save progress periodically
        if idx % SAVE_INTERVAL == 0:
            print(f"\n  [SAVE] Saving progress ({len(coco_dataset['images'])} images, {len(coco_dataset['annotations'])} annotations)...")
            save_progress(coco_dataset, output_file)
            elapsed = (datetime.now() - start_time).total_seconds()
            rate = idx / elapsed if elapsed > 0 else 0
            remaining = (len(images_to_process) - idx) / rate if rate > 0 else 0
            print(f"  [TIME] {elapsed:.0f}s elapsed, ~{remaining:.0f}s remaining ({rate:.1f} img/s)")

    # Final save
    save_progress(coco_dataset, output_file)

    # Summary
    print("\n" + "="*70)
    print("VLM AUTO-ANNOTATION COMPLETE")
    print("="*70)
    print(f"\n[OK] Processed: {successful}/{len(images_to_process)} images")
    print(f"[OK] Failed: {failed}/{len(images_to_process)} images")
    print(f"[OK] Total defects detected (this run): {total_defects}")
    print(f"[OK] Total images in dataset: {len(coco_dataset['images'])}")
    print(f"[OK] Total annotations in dataset: {len(coco_dataset['annotations'])}")
    print(f"[OK] Avg defects per image: {len(coco_dataset['annotations'])/max(len(coco_dataset['images']),1):.1f}")
    
    elapsed = (datetime.now() - start_time).total_seconds()
    print(f"\n[TIME] Total time: {elapsed:.1f}s ({elapsed/60:.1f} min)")

    print(f"\nDefect breakdown:")

    # Count by class
    class_counts = {}
    for anno in coco_dataset["annotations"]:
        cat_id = anno["category_id"]
        cat_name = next(c["name"] for c in coco_dataset["categories"] if c["id"] == cat_id)
        class_counts[cat_name] = class_counts.get(cat_name, 0) + 1

    for defect_type, count in sorted(class_counts.items(), key=lambda x: -x[1]):
        print(f"  {defect_type:20s}: {count:3d} instances")

    print(f"\n[OK] Saved to: {output_file}")
    print(f"\nNext steps:")
    print(f"1. Review annotations (20 min)")
    print(f"   poetry run python scripts/visualize_vlm_results.py")
    print(f"2. Train YOLO detector")
    print(f"   poetry run python scripts/train_defect_detector.py")

    return output_file


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Auto-annotate comics with VLM")
    parser.add_argument("--images_dir", type=str, default="data/test_images",
                        help="Directory with your graded comics")
    parser.add_argument("--ollama_url", type=str, default="http://localhost:11434",
                        help="Ollama API URL")
    parser.add_argument("--output", type=str, default="data/vlm_annotations_v1.json",
                        help="Output COCO JSON file")
    parser.add_argument("--no-resume", action="store_true",
                        help="Start fresh, don't resume from existing annotations")

    args = parser.parse_args()

    asyncio.run(annotate_all_images(
        images_dir=Path(args.images_dir),
        ollama_url=args.ollama_url,
        output_file=Path(args.output),
        resume=not args.no_resume
    ))
