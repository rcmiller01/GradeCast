#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
VLM-SAHI: Tiled VLM Annotation for Improved Small Defect Detection.

Uses SAHI-style image tiling with VLM inference to improve detection
of small defects that are missed in full-image VLM analysis.

Key features:
- Slices images into overlapping tiles (like SAHI)
- Runs VLM on each tile for focused defect detection
- Transforms tile-local bboxes to full image coordinates
- Merges overlapping detections with NMS

Usage:
    # Single image test
    poetry run python scripts/annotate_with_vlm_sahi.py \
        --image data/test_images/8256806.jpg \
        --compare

    # Batch annotation
    poetry run python scripts/annotate_with_vlm_sahi.py \
        --images data/test_images \
        --output data/vlm_sahi_annotations.json
"""

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image
import numpy as np

# Add project root to path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

# Import VLM test function
from test_vlm_direct import (
    call_ollama_vision,
    parse_vlm_response,
    scale_bbox_to_original,
    DEFECT_TYPES
)


@dataclass
class VLMSAHIConfig:
    """Configuration for VLM-SAHI tiled annotation."""
    
    # Tile settings
    slice_width: int = 512
    slice_height: int = 512
    overlap_ratio: float = 0.2
    
    # VLM settings
    ollama_url: str = "http://localhost:11434"
    model: str = "qwen3-vl:235b-cloud"
    
    # Processing options
    also_run_full: bool = True  # Also run VLM on full image
    merge_iou_threshold: float = 0.5  # For NMS deduplication
    
    # Timeouts
    tile_timeout: float = 120.0  # Timeout per tile (seconds)
    
    # Concurrency settings for performance (very conservative to avoid API throttling)
    max_concurrent_tiles: int = 2  # Process N tiles in parallel per image
    max_concurrent_images: int = 1  # Process N images in parallel during batch
    tile_delay: float = 0.5  # Small delay between tile requests to avoid rate limiting
    

@dataclass
class TileInfo:
    """Information about a single tile."""
    
    tile_image: Image.Image
    offset_x: int
    offset_y: int
    width: int
    height: int
    tile_index: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "offset_x": self.offset_x,
            "offset_y": self.offset_y,
            "width": self.width,
            "height": self.height,
            "tile_index": self.tile_index
        }


def slice_image(
    image: Image.Image,
    slice_width: int = 512,
    slice_height: int = 512,
    overlap_ratio: float = 0.2
) -> List[TileInfo]:
    """
    Slice an image into overlapping tiles.
    
    Args:
        image: PIL Image to slice
        slice_width: Width of each tile
        slice_height: Height of each tile
        overlap_ratio: Overlap between tiles (0-1)
        
    Returns:
        List of TileInfo objects
    """
    img_width, img_height = image.size
    
    # Calculate step size (accounting for overlap)
    step_x = int(slice_width * (1 - overlap_ratio))
    step_y = int(slice_height * (1 - overlap_ratio))
    
    tiles = []
    tile_index = 0
    
    y = 0
    while y < img_height:
        x = 0
        while x < img_width:
            # Calculate tile bounds
            x1 = x
            y1 = y
            x2 = min(x + slice_width, img_width)
            y2 = min(y + slice_height, img_height)
            
            # Crop tile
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
            
            # Break if we've reached the edge
            if x2 >= img_width:
                break
        
        y += step_y
        if y2 >= img_height:
            break
    
    return tiles


def transform_bbox_to_full(
    bbox: List[float],
    tile_info: TileInfo
) -> List[float]:
    """
    Transform bbox from tile coordinates to full image coordinates.
    
    Args:
        bbox: [x, y, width, height] in tile coordinates
        tile_info: Information about the tile
        
    Returns:
        [x, y, width, height] in full image coordinates
    """
    if not bbox or len(bbox) != 4:
        return bbox
    
    x, y, w, h = bbox
    
    return [
        x + tile_info.offset_x,
        y + tile_info.offset_y,
        w,
        h
    ]


def calculate_iou(box1: List[float], box2: List[float]) -> float:
    """
    Calculate Intersection over Union for two bboxes in [x, y, w, h] format.
    """
    # Convert to [x1, y1, x2, y2]
    b1_x1, b1_y1 = box1[0], box1[1]
    b1_x2, b1_y2 = box1[0] + box1[2], box1[1] + box1[3]
    
    b2_x1, b2_y1 = box2[0], box2[1]
    b2_x2, b2_y2 = box2[0] + box2[2], box2[1] + box2[3]
    
    # Calculate intersection
    inter_x1 = max(b1_x1, b2_x1)
    inter_y1 = max(b1_y1, b2_y1)
    inter_x2 = min(b1_x2, b2_x2)
    inter_y2 = min(b1_y2, b2_y2)
    
    inter_area = max(0, inter_x2 - inter_x1) * max(0, inter_y2 - inter_y1)
    
    # Calculate union
    b1_area = (b1_x2 - b1_x1) * (b1_y2 - b1_y1)
    b2_area = (b2_x2 - b2_x1) * (b2_y2 - b2_y1)
    union_area = b1_area + b2_area - inter_area
    
    return inter_area / union_area if union_area > 0 else 0


def merge_detections(
    detections: List[Dict[str, Any]],
    iou_threshold: float = 0.5
) -> List[Dict[str, Any]]:
    """
    Merge overlapping detections using NMS.
    
    Keeps detections with higher severity on overlap.
    """
    if not detections:
        return []
    
    # Sort by severity (descending)
    sorted_dets = sorted(detections, key=lambda d: d.get('severity', 0), reverse=True)
    
    kept = []
    suppressed = set()
    
    for i, det in enumerate(sorted_dets):
        if i in suppressed:
            continue
        
        kept.append(det)
        bbox_i = det.get('bbox', [])
        
        if not bbox_i:
            continue
        
        # Check overlap with remaining detections
        for j in range(i + 1, len(sorted_dets)):
            if j in suppressed:
                continue
            
            det_j = sorted_dets[j]
            bbox_j = det_j.get('bbox', [])
            
            if not bbox_j:
                continue
            
            # Only merge same defect type
            if det.get('defect_type') != det_j.get('defect_type'):
                continue
            
            iou = calculate_iou(bbox_i, bbox_j)
            if iou >= iou_threshold:
                suppressed.add(j)
    
    return kept


async def annotate_tile(
    tile_info: TileInfo,
    ollama_url: str,
    model: str,
    timeout: float = 120.0
) -> List[Dict[str, Any]]:
    """
    Run VLM annotation on a single tile.
    
    Returns list of defects with transformed coordinates.
    """
    import io
    import tempfile
    
    # Save tile to temp file (Ollama API needs file path)
    with tempfile.NamedTemporaryFile(suffix='.jpg', delete=False) as tmp:
        tile_info.tile_image.save(tmp.name, 'JPEG', quality=95)
        tmp_path = Path(tmp.name)
    
    try:
        # Call VLM on tile
        response = await asyncio.wait_for(
            call_ollama_vision(tmp_path, ollama_url, model),
            timeout=timeout
        )
        
        scale_factor = response.get('scale_factor', 1.0)
        response_text = response.get('response', '')
        
        defects = parse_vlm_response(response_text)
        
        # Scale bboxes from normalized to tile coordinates
        for defect in defects:
            if 'bbox' in defect:
                scaled_bbox = scale_bbox_to_original(defect['bbox'], scale_factor)
                # Transform to full image coordinates
                full_bbox = transform_bbox_to_full(scaled_bbox, tile_info)
                defect['bbox'] = full_bbox
                defect['source_tile'] = tile_info.tile_index
        
        return defects
        
    except asyncio.TimeoutError:
        print(f"    [TIMEOUT] Tile {tile_info.tile_index} timed out")
        return []
    except Exception as e:
        print(f"    [ERROR] Tile {tile_info.tile_index}: {e}")
        return []
    finally:
        # Cleanup temp file
        tmp_path.unlink(missing_ok=True)


async def annotate_with_vlm_sahi(
    image_path: Path,
    config: VLMSAHIConfig = None
) -> Dict[str, Any]:
    """
    Run VLM-SAHI tiled annotation on an image.
    
    Args:
        image_path: Path to image
        config: VLM-SAHI configuration
        
    Returns:
        Dictionary with detections and metadata
    """
    config = config or VLMSAHIConfig()
    
    print(f"\n{'='*70}")
    print(f"VLM-SAHI ANNOTATION: {image_path.name}")
    print(f"{'='*70}")
    
    # Load image
    img = Image.open(image_path)
    img_width, img_height = img.size
    print(f"Image size: {img_width}x{img_height}")
    
    # Slice into tiles
    tiles = slice_image(
        img, 
        config.slice_width, 
        config.slice_height, 
        config.overlap_ratio
    )
    print(f"Generated {len(tiles)} tiles ({config.slice_width}x{config.slice_height}, {config.overlap_ratio:.0%} overlap)")
    print(f"Processing with {config.max_concurrent_tiles} concurrent tiles...")
    
    # Create semaphore for concurrent tile processing
    tile_semaphore = asyncio.Semaphore(config.max_concurrent_tiles)
    
    async def process_tile_with_semaphore(tile: TileInfo) -> Tuple[int, List[Dict[str, Any]]]:
        """Process a single tile with semaphore-limited concurrency."""
        async with tile_semaphore:
            try:
                defects = await annotate_tile(
                    tile,
                    config.ollama_url,
                    config.model,
                    config.tile_timeout
                )
                # Small delay to avoid rate limiting
                if config.tile_delay > 0:
                    await asyncio.sleep(config.tile_delay)
                return tile.tile_index, defects
            finally:
                # Close tile image to free memory
                tile.tile_image.close()
    
    # Launch all tile tasks in parallel (semaphore limits actual concurrency)
    tasks = [process_tile_with_semaphore(tile) for tile in tiles]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    
    # Collect results
    all_detections = []
    for result in results:
        if isinstance(result, Exception):
            print(f"  [ERROR] Tile failed: {result}")
            continue
        tile_idx, defects = result
        if defects:
            print(f"  Tile {tile_idx + 1}/{len(tiles)}: {len(defects)} defects")
            all_detections.extend(defects)
    
    # Close main image
    img.close()
    
    print(f"\nTotal tile detections: {len(all_detections)}")
    
    # Optionally run on full image too
    full_detections = []
    if config.also_run_full:
        print(f"\nRunning full-image VLM for comparison...")
        try:
            from test_vlm_direct import test_image
            full_defects = await test_image(image_path, config.ollama_url)
            if full_defects:
                for d in full_defects:
                    d['source_tile'] = -1  # Full image
                full_detections = full_defects
                print(f"Full-image detections: {len(full_detections)}")
        except Exception as e:
            print(f"Full-image VLM failed: {e}")
    
    # Merge all detections
    combined = all_detections + full_detections
    merged = merge_detections(combined, config.merge_iou_threshold)
    
    print(f"\nAfter NMS merge: {len(merged)} unique defects")
    
    # Print summary
    print(f"\n--- Detection Summary ---")
    for defect in merged:
        dtype = defect.get('defect_type', 'unknown')
        bbox = defect.get('bbox', [])
        severity = defect.get('severity', 0)
        source = defect.get('source_tile', -1)
        source_label = "full" if source == -1 else f"tile_{source}"
        print(f"  {dtype}: bbox={bbox}, severity={severity}, source={source_label}")
    
    return {
        'image_path': str(image_path),
        'image_width': img_width,
        'image_height': img_height,
        'config': {
            'slice_width': config.slice_width,
            'slice_height': config.slice_height,
            'overlap_ratio': config.overlap_ratio,
            'also_run_full': config.also_run_full
        },
        'num_tiles': len(tiles),
        'tile_detections': len(all_detections),
        'full_detections': len(full_detections),
        'merged_detections': len(merged),
        'defects': merged
    }


async def compare_vlm_methods(
    image_path: Path,
    config: VLMSAHIConfig = None
) -> Dict[str, Any]:
    """
    Compare tiled VLM vs full-image VLM.
    """
    config = config or VLMSAHIConfig()
    config.also_run_full = True
    
    result = await annotate_with_vlm_sahi(image_path, config)
    
    print(f"\n{'='*70}")
    print("COMPARISON SUMMARY")
    print(f"{'='*70}")
    print(f"Tile detections:  {result['tile_detections']}")
    print(f"Full detections:  {result['full_detections']}")
    print(f"Merged (unique):  {result['merged_detections']}")
    
    if result['tile_detections'] > result['full_detections']:
        improvement = result['tile_detections'] - result['full_detections']
        print(f"\n✓ VLM-SAHI found {improvement} MORE defects than full-image VLM")
    elif result['tile_detections'] < result['full_detections']:
        diff = result['full_detections'] - result['tile_detections']
        print(f"\n! Full-image VLM found {diff} more defects (tiles may have missed context)")
    else:
        print(f"\n= Both methods found same number of defects")
    
    return result


async def batch_annotate(
    images_dir: Path,
    output_file: Path,
    config: VLMSAHIConfig = None,
    max_images: int = None
):
    """
    Batch annotate multiple images with VLM-SAHI.
    
    Features:
    - Parallel image processing (controlled by config.max_concurrent_images)
    - Checkpoint/resume capability (saves after each batch)
    - Skips already-processed images on restart
    """
    import time
    
    config = config or VLMSAHIConfig()
    
    # Find images (use set to avoid duplicates on case-insensitive filesystems like Windows)
    image_files = set()
    for ext in ['*.jpg', '*.jpeg', '*.png']:
        image_files.update(images_dir.glob(ext))
    
    image_files = sorted(image_files)[:max_images] if max_images else sorted(image_files)
    
    print(f"Found {len(image_files)} images to annotate")
    print(f"Processing with {config.max_concurrent_images} concurrent images, {config.max_concurrent_tiles} concurrent tiles each")
    
    # Load existing checkpoint if available
    checkpoint_file = output_file.with_suffix('.checkpoint.json')
    processed_images = set()
    coco_dataset = None
    
    if checkpoint_file.exists():
        try:
            with open(checkpoint_file, 'r') as f:
                checkpoint = json.load(f)
            coco_dataset = checkpoint.get('dataset')
            processed_images = set(checkpoint.get('processed_images', []))
            print(f"Resuming from checkpoint: {len(processed_images)} images already processed")
        except Exception as e:
            print(f"Could not load checkpoint: {e}")
    
    # Initialize COCO format output if not loaded from checkpoint
    if coco_dataset is None:
        coco_dataset = {
            'info': {
                'description': 'VLM-SAHI Tiled Annotations',
                'version': '1.0',
                'date_created': datetime.now().isoformat(),
                'contributor': 'VLM-SAHI Pipeline'
            },
            'images': [],
            'annotations': [],
            'categories': [
                {'id': i+1, 'name': name}
                for i, name in enumerate(DEFECT_TYPES[:-1])  # Exclude official_grade
            ]
        }
    
    # Filter out already processed images
    remaining_images = [img for img in image_files if img.stem not in processed_images]
    print(f"Remaining images to process: {len(remaining_images)}")
    
    if not remaining_images:
        print("All images already processed!")
        return
    
    # Create semaphore for concurrent image processing
    image_semaphore = asyncio.Semaphore(config.max_concurrent_images)
    start_time = time.time()
    
    async def process_image_with_semaphore(image_path: Path, idx: int, total: int) -> Tuple[Path, Optional[Dict]]:
        """Process a single image with semaphore-limited concurrency."""
        async with image_semaphore:
            print(f"\n[{idx}/{total}] Processing: {image_path.name}")
            try:
                result = await annotate_with_vlm_sahi(image_path, config)
                return image_path, result
            except Exception as e:
                print(f"  [ERROR] {image_path.name} failed: {e}")
                return image_path, None
    
    # Process images in parallel batches and save checkpoints
    batch_size = config.max_concurrent_images * 2  # Process in reasonable batches for checkpointing
    total_remaining = len(remaining_images)
    
    for batch_start in range(0, len(remaining_images), batch_size):
        batch = remaining_images[batch_start:batch_start + batch_size]
        
        # Create tasks for this batch
        tasks = [
            process_image_with_semaphore(
                img, 
                len(processed_images) + batch_start + i + 1, 
                len(processed_images) + total_remaining
            )
            for i, img in enumerate(batch)
        ]
        
        # Process batch
        results = await asyncio.gather(*tasks)
        
        # Collect results
        annotation_id = len(coco_dataset['annotations']) + 1
        for image_path, result in results:
            if result is None:
                continue
            
            processed_images.add(image_path.stem)
            
            # Add image
            coco_dataset['images'].append({
                'id': image_path.stem,
                'file_name': image_path.name,
                'width': result['image_width'],
                'height': result['image_height']
            })
            
            # Add annotations
            for defect in result['defects']:
                cat = next(
                    (c for c in coco_dataset['categories'] if c['name'] == defect.get('defect_type')),
                    None
                )
                if not cat:
                    continue
                
                bbox = defect.get('bbox', [0, 0, 10, 10])
                coco_dataset['annotations'].append({
                    'id': annotation_id,
                    'image_id': image_path.stem,
                    'category_id': cat['id'],
                    'bbox': bbox,
                    'area': bbox[2] * bbox[3] if len(bbox) == 4 else 0,
                    'iscrowd': 0,
                    'attributes': {
                        'severity': defect.get('severity', 5),
                        'description': defect.get('description', ''),
                        'source': 'vlm-sahi',
                        'source_tile': defect.get('source_tile', -1)
                    }
                })
                annotation_id += 1
        
        # Save checkpoint after each batch
        checkpoint_file.parent.mkdir(parents=True, exist_ok=True)
        with open(checkpoint_file, 'w') as f:
            json.dump({
                'dataset': coco_dataset,
                'processed_images': list(processed_images)
            }, f)
        
        elapsed = time.time() - start_time
        images_done = len(processed_images)
        images_per_sec = images_done / elapsed if elapsed > 0 else 0
        remaining_est = (total_remaining - (batch_start + len(batch))) / images_per_sec if images_per_sec > 0 else 0
        
        print(f"\n--- Checkpoint saved: {images_done} images, ~{remaining_est/60:.1f} min remaining ---")
    
    # Save final output
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with open(output_file, 'w') as f:
        json.dump(coco_dataset, f, indent=2)
    
    # Clean up checkpoint
    if checkpoint_file.exists():
        checkpoint_file.unlink()
    
    elapsed_total = time.time() - start_time
    print(f"\n{'='*70}")
    print("BATCH ANNOTATION COMPLETE")
    print(f"{'='*70}")
    print(f"Images: {len(coco_dataset['images'])}")
    print(f"Annotations: {len(coco_dataset['annotations'])}")
    print(f"Total time: {elapsed_total/60:.1f} minutes")
    print(f"Output: {output_file}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="VLM-SAHI Tiled Annotation")
    
    # Input options (mutually exclusive)
    input_group = parser.add_mutually_exclusive_group(required=True)
    input_group.add_argument("--image", type=Path, help="Single image to annotate")
    input_group.add_argument("--images", type=Path, help="Directory of images")
    
    # Output
    parser.add_argument("--output", type=Path, default=Path("data/vlm_sahi_annotations.json"),
                        help="Output COCO JSON file")
    
    # Tile settings
    parser.add_argument("--slice-size", type=int, default=512, help="Tile size")
    parser.add_argument("--overlap", type=float, default=0.2, help="Tile overlap ratio")
    
    # VLM settings
    parser.add_argument("--ollama-url", type=str, default="http://localhost:11434",
                        help="Ollama API URL")
    parser.add_argument("--model", type=str, default="qwen3-vl:235b-cloud",
                        help="VLM model name")
    
    # Options
    parser.add_argument("--compare", action="store_true",
                        help="Compare tiled vs full-image VLM")
    parser.add_argument("--no-full", action="store_true",
                        help="Skip full-image VLM (tiles only)")
    parser.add_argument("--max-images", type=int, default=None,
                        help="Maximum images to process")
    
    # Concurrency settings (key for performance!)
    parser.add_argument("--concurrent-tiles", type=int, default=2,
                        help="Number of tiles to process in parallel per image (default: 2)")
    parser.add_argument("--concurrent-images", type=int, default=1,
                        help="Number of images to process in parallel (default: 1)")
    
    args = parser.parse_args()
    
    config = VLMSAHIConfig(
        slice_width=args.slice_size,
        slice_height=args.slice_size,
        overlap_ratio=args.overlap,
        ollama_url=args.ollama_url,
        model=args.model,
        also_run_full=not args.no_full,
        max_concurrent_tiles=args.concurrent_tiles,
        max_concurrent_images=args.concurrent_images
    )
    
    if args.image:
        if args.compare:
            asyncio.run(compare_vlm_methods(args.image, config))
        else:
            result = asyncio.run(annotate_with_vlm_sahi(args.image, config))
            
            # Save result
            output_file = args.output.parent / f"{args.image.stem}_vlm_sahi.json"
            output_file.parent.mkdir(parents=True, exist_ok=True)
            with open(output_file, 'w') as f:
                json.dump(result, f, indent=2)
            print(f"\nSaved to: {output_file}")
    else:
        asyncio.run(batch_annotate(
            args.images,
            args.output,
            config,
            args.max_images
        ))
