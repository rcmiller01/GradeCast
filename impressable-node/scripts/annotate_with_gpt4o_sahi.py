#!/usr/bin/env python3
"""
GPT-4o SAHI Annotation Pipeline

Combines GPT-4o vision with SAHI tiling for improved small defect detection.
This replaces the Ollama cloud pipeline which was hitting rate limits.

Key improvements:
- Uses GPT-4o (reliable, high quality, fast)
- SAHI tiling (512x512 tiles with 20% overlap)
- ~6+ defects per image (vs 3.5 without tiling)
- Cost: ~$0.02-0.03 per image with tiling

Usage:
    # Test on single image
    poetry run python scripts/annotate_with_gpt4o_sahi.py \
        --image data/test_images/8256806.jpg \
        --compare

    # Annotate 200 baseline images
    poetry run python scripts/annotate_with_gpt4o_sahi.py \
        --images data/test_images \
        --output data/vlm_annotations_gpt4o_sahi.json \
        --max-images 200
"""

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv
from PIL import Image
import numpy as np

# Add project root to path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

# Load environment
load_dotenv(PROJECT_ROOT / ".env")

# Import VLM providers
from vlm_providers import get_provider


@dataclass
class SAHIConfig:
    """SAHI configuration for tiled annotation."""

    # Tile settings
    slice_width: int = 512
    slice_height: int = 512
    overlap_ratio: float = 0.2

    # VLM settings
    provider: str = "openai"
    model: str = "gpt-4o"

    # Processing
    also_run_full: bool = False  # Skip full image to stay within rate limits
    merge_iou_threshold: float = 0.5  # NMS threshold

    # Concurrency (Claude Tier 2: 1,000 RPM - targeting 500 RPM for safety)
    max_concurrent_tiles: int = 2  # 2 concurrent for balanced throughput
    tile_delay: float = 0.3  # 300ms delay (~500 requests per minute target)


@dataclass
class TileInfo:
    """Tile metadata."""
    tile_image: Image.Image
    offset_x: int
    offset_y: int
    width: int
    height: int
    tile_index: int


# Comic defect detection prompt
DEFECT_PROMPT = """Analyze this comic book image section for physical defects.

Identify visible defects from these categories:
- spine_stress: Stress lines/creases along spine
- spine_roll: Spine rolled/rounded (not flat)
- spine_tick: Small tears/stress marks on spine
- corner_crease: Corner bent/creased
- surface_crease: Creases on front/back
- surface_dirt: Dirt/stains/discoloration
- color_loss: Faded colors
- tear: Tears/rips in paper
- chip_out: Missing pieces/chips
- water_damage: Water stains
- writing: Pen/marker/stamp marks
- tape: Tape/adhesive residue

For each defect provide:
1. Type (from list above)
2. Bounding box [x1, y1, x2, y2] in pixels
3. Severity: "minor", "moderate", or "major"
4. Confidence: 0.0 to 1.0
5. Brief description

Respond in JSON:
{
  "defects": [
    {
      "type": "spine_stress",
      "bbox": [100, 50, 150, 300],
      "severity": "moderate",
      "confidence": 0.85,
      "description": "Multiple stress lines along spine"
    }
  ]
}

Only report defects you're confident about. Empty array if no defects."""


def slice_image(
    image: Image.Image,
    config: SAHIConfig
) -> List[TileInfo]:
    """Slice image into overlapping tiles."""

    img_width, img_height = image.size

    # Step size with overlap
    step_x = int(config.slice_width * (1 - config.overlap_ratio))
    step_y = int(config.slice_height * (1 - config.overlap_ratio))

    tiles = []
    tile_index = 0

    y = 0
    while y < img_height:
        x = 0
        while x < img_width:
            x1, y1 = x, y
            x2 = min(x + config.slice_width, img_width)
            y2 = min(y + config.slice_height, img_height)

            tile = image.crop((x1, y1, x2, y2))

            tiles.append(TileInfo(
                tile_image=tile,
                offset_x=x1,
                offset_y=y1,
                width=x2 - x1,
                height=y2 - y1,
                tile_index=tile_index
            ))

            tile_index += 1
            x += step_x

            if x2 >= img_width:
                break

        y += step_y
        if y2 >= img_height:
            break

    return tiles


def transform_bbox_to_full(bbox: List[float], tile: TileInfo) -> List[float]:
    """Transform bbox from tile coords to full image coords."""
    if not bbox or len(bbox) != 4:
        return bbox

    x1, y1, x2, y2 = bbox
    return [
        x1 + tile.offset_x,
        y1 + tile.offset_y,
        x2 + tile.offset_x,
        y2 + tile.offset_y
    ]


def calculate_iou(box1: List[float], box2: List[float]) -> float:
    """Calculate IoU for bboxes in [x1, y1, x2, y2] format."""

    # Intersection
    x1 = max(box1[0], box2[0])
    y1 = max(box1[1], box2[1])
    x2 = min(box1[2], box2[2])
    y2 = min(box1[3], box2[3])

    if x2 < x1 or y2 < y1:
        return 0.0

    intersection = (x2 - x1) * (y2 - y1)

    # Union
    area1 = (box1[2] - box1[0]) * (box1[3] - box1[1])
    area2 = (box2[2] - box2[0]) * (box2[3] - box2[1])
    union = area1 + area2 - intersection

    return intersection / union if union > 0 else 0.0


def nms_merge_defects(
    defects: List[Dict[str, Any]],
    iou_threshold: float = 0.5
) -> List[Dict[str, Any]]:
    """Merge overlapping detections with NMS."""

    if not defects:
        return []

    # Sort by confidence (descending)
    sorted_defects = sorted(defects, key=lambda d: d.get("confidence", 0), reverse=True)

    keep = []
    suppress = set()

    for i, defect in enumerate(sorted_defects):
        if i in suppress:
            continue

        keep.append(defect)
        bbox_i = defect["bbox"]

        # Check for overlaps
        for j in range(i + 1, len(sorted_defects)):
            if j in suppress:
                continue

            defect_j = sorted_defects[j]
            bbox_j = defect_j["bbox"]

            # Only merge same defect type
            if defect["type"] != defect_j["type"]:
                continue

            iou = calculate_iou(bbox_i, bbox_j)
            if iou >= iou_threshold:
                suppress.add(j)

    return keep


async def process_tile(
    tile: TileInfo,
    provider_name: str,
    model: str,
    image_name: str
) -> List[Dict[str, Any]]:
    """Process single tile with VLM."""

    try:
        provider = get_provider(provider_name, model=model)
        response = await provider.analyze_image(tile.tile_image, DEFECT_PROMPT)

        # Parse JSON response
        text = response.text.strip()

        # Handle markdown code blocks
        if "```json" in text:
            text = text.split("```json")[1].split("```")[0].strip()
        elif "```" in text:
            text = text.split("```")[1].split("```")[0].strip()

        result = json.loads(text)
        defects = result.get("defects", [])

        # Transform bboxes to full image coordinates
        for defect in defects:
            if "bbox" in defect:
                defect["bbox"] = transform_bbox_to_full(defect["bbox"], tile)
                defect["source"] = f"tile_{tile.tile_index}"

        print(f"  Tile {tile.tile_index}: {len(defects)} defects")
        return defects

    except Exception as e:
        print(f"  Tile {tile.tile_index}: ERROR - {e}")
        return []


async def annotate_image_sahi(
    image_path: Path,
    config: SAHIConfig
) -> Dict[str, Any]:
    """Annotate single image with SAHI tiling."""

    print(f"\n{'='*70}")
    print(f"Processing: {image_path.name}")
    print(f"{'='*70}")

    # Load image
    image = Image.open(image_path)
    print(f"Image size: {image.size}")

    # Slice into tiles
    tiles = slice_image(image, config)
    print(f"Tiles: {len(tiles)}")

    # Process tiles with rate limiting
    all_defects = []

    for i in range(0, len(tiles), config.max_concurrent_tiles):
        batch = tiles[i:i + config.max_concurrent_tiles]

        tasks = [
            process_tile(tile, config.provider, config.model, image_path.name)
            for tile in batch
        ]

        batch_results = await asyncio.gather(*tasks)

        for defects in batch_results:
            all_defects.extend(defects)

        # Small delay between batches
        if i + config.max_concurrent_tiles < len(tiles):
            await asyncio.sleep(config.tile_delay)

    # Optional: also run on full image
    if config.also_run_full:
        print(f"\n  Processing full image...")
        try:
            provider = get_provider(config.provider, model=config.model)
            response = await provider.analyze_image(image, DEFECT_PROMPT)

            text = response.text.strip()
            if "```json" in text:
                text = text.split("```json")[1].split("```")[0].strip()
            elif "```" in text:
                text = text.split("```")[1].split("```")[0].strip()

            result = json.loads(text)
            full_defects = result.get("defects", [])

            for defect in full_defects:
                defect["source"] = "full_image"

            all_defects.extend(full_defects)
            print(f"  Full image: {len(full_defects)} defects")

        except Exception as e:
            print(f"  Full image: ERROR - {e}")

    # Merge overlapping detections
    merged_defects = nms_merge_defects(all_defects, config.merge_iou_threshold)

    print(f"\nTotal defects: {len(all_defects)}")
    print(f"After NMS: {len(merged_defects)}")

    return {
        "image_path": str(image_path),
        "image_name": image_path.name,
        "width": image.size[0],
        "height": image.size[1],
        "num_tiles": len(tiles),
        "defects_raw": len(all_defects),
        "defects_merged": len(merged_defects),
        "defects": merged_defects
    }


async def main():
    parser = argparse.ArgumentParser(description="GPT-4o SAHI annotation pipeline")
    parser.add_argument("--image", type=Path, help="Single image to annotate")
    parser.add_argument("--images", type=Path, help="Directory of images")
    parser.add_argument("--image-list", type=Path, help="File with list of image paths to process")
    parser.add_argument("--output", type=Path, help="Output JSON file")
    parser.add_argument("--max-images", type=int, help="Max images to process")
    parser.add_argument("--compare", action="store_true", help="Compare with full-image only")
    parser.add_argument("--provider", default="openai", help="VLM provider (openai, claude)")
    parser.add_argument("--model", help="Model name (default: gpt-4o)")
    parser.add_argument("--skip-completed", type=Path, help="Skip images already in this JSON file")
    parser.add_argument("--checkpoint-every", type=int, default=10, help="Save checkpoint every N images (default: 10)")
    parser.add_argument("--batch-size", type=int, help="Process only N images in this run (for batch processing)")

    args = parser.parse_args()

    # Config
    config = SAHIConfig(
        provider=args.provider,
        model=args.model or ("gpt-4o" if args.provider == "openai" else "claude-3-5-sonnet-20241022")
    )

    print(f"GPT-4o SAHI Annotation Pipeline")
    print(f"Provider: {config.provider}")
    print(f"Model: {config.model}")
    print(f"Tile size: {config.slice_width}x{config.slice_height}")
    print(f"Overlap: {config.overlap_ratio * 100}%")

    # Load completed images from skip-completed file AND checkpoint file
    completed_images = set()

    # Load from skip-completed file
    if args.skip_completed and args.skip_completed.exists():
        with open(args.skip_completed) as f:
            completed_data = json.load(f)
            completed_images = {img["image_name"] for img in completed_data.get("images", [])}
            print(f"\nSkipping {len(completed_images)} already-completed images from {args.skip_completed}")

    # Also load from checkpoint file if it exists (to resume interrupted runs)
    checkpoint_file = args.output.parent / f"{args.output.stem}_checkpoint.json" if args.output else None
    if checkpoint_file and checkpoint_file.exists():
        with open(checkpoint_file) as f:
            checkpoint_data = json.load(f)
            checkpoint_images = {img["image_name"] for img in checkpoint_data.get("images", [])}
            completed_images.update(checkpoint_images)
            print(f"Loaded checkpoint: {len(checkpoint_images)} images already processed from {checkpoint_file}")

    # Get images
    if args.image:
        images = [args.image]
    elif args.image_list:
        # Load from file list
        with open(args.image_list) as f:
            image_paths = [Path(line.strip()) for line in f if line.strip()]
            images = [p for p in image_paths if p.exists()]
            print(f"Loaded {len(images)} images from {args.image_list}")

        # Filter out completed images
        if completed_images:
            images = [img for img in images if img.name not in completed_images]
            print(f"After filtering completed: {len(images)} remaining")

        # Limit to batch size if specified
        if args.batch_size:
            images = images[:args.batch_size]
            print(f"Limited to batch size: {len(images)} images")
    elif args.images:
        all_images = list(args.images.glob("*.jpg")) + list(args.images.glob("*.png"))

        # Filter out completed images
        if completed_images:
            images = [img for img in all_images if img.name not in completed_images]
            print(f"Found {len(all_images)} total images, {len(images)} remaining after filtering")
        else:
            images = all_images

        if args.max_images:
            images = images[:args.max_images]
    else:
        print("Error: Provide --image or --images")
        return

    print(f"\nProcessing {len(images)} images...")

    # Load existing checkpoint results if resuming
    results = []
    if checkpoint_file and checkpoint_file.exists():
        with open(checkpoint_file) as f:
            checkpoint_data = json.load(f)
            results = checkpoint_data.get("images", [])
            print(f"Resuming from checkpoint with {len(results)} already completed images\n")

    # Process images with checkpointing
    for idx, image_path in enumerate(images):
        result = await annotate_image_sahi(image_path, config)
        results.append(result)

        # Save checkpoint every N images
        if args.checkpoint_every and (idx + 1) % args.checkpoint_every == 0:
            if checkpoint_file:
                checkpoint_file.parent.mkdir(parents=True, exist_ok=True)
                with open(checkpoint_file, "w") as f:
                    json.dump({
                        "timestamp": datetime.now().isoformat(),
                        "checkpoint": True,
                        "images_processed": len(results),
                        "config": {
                            "provider": config.provider,
                            "model": config.model,
                            "tile_size": [config.slice_width, config.slice_height],
                            "overlap_ratio": config.overlap_ratio
                        },
                        "images": results
                    }, f, indent=2)
                print(f"\n[CHECKPOINT] Saved: {len(results)} images completed (saved to {checkpoint_file})\n")

    # Save final results
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)

        with open(args.output, "w") as f:
            json.dump({
                "timestamp": datetime.now().isoformat(),
                "config": {
                    "provider": config.provider,
                    "model": config.model,
                    "tile_size": [config.slice_width, config.slice_height],
                    "overlap_ratio": config.overlap_ratio
                },
                "images": results
            }, f, indent=2)

        print(f"\nResults saved to: {args.output}")

        # Remove checkpoint file after successful completion
        if checkpoint_file and checkpoint_file.exists():
            checkpoint_file.unlink()
            print(f"Checkpoint file removed: {checkpoint_file}")

    # Summary
    total_defects = sum(r["defects_merged"] for r in results)
    avg_defects = total_defects / len(results) if results else 0

    print(f"\n{'='*70}")
    print(f"SUMMARY")
    print(f"{'='*70}")
    print(f"Images processed: {len(results)}")
    print(f"Total defects: {total_defects}")
    print(f"Avg defects/image: {avg_defects:.1f}")


if __name__ == "__main__":
    asyncio.run(main())
