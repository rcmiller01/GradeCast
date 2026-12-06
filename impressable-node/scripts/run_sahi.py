#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SAHI Runner - Command-line interface for SAHI inference.

Simple script to run SAHI tiled inference on comic cover images.

Usage:
    # Single image
    poetry run python scripts/run_sahi.py --model artifacts/detection/best.pt --image path/to/comic.jpg

    # Directory of images
    poetry run python scripts/run_sahi.py --model artifacts/detection/best.pt --images data/test_images --output results/

    # With custom slice size
    poetry run python scripts/run_sahi.py --model artifacts/detection/best.pt --image path/to/comic.jpg --slice-size 384 --overlap 0.3
"""

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Optional

# Add project root to path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


def run_sahi_inference(
    model_path: Path,
    image_path: Optional[Path] = None,
    images_dir: Optional[Path] = None,
    output_dir: Optional[Path] = None,
    slice_size: int = 512,
    overlap_ratio: float = 0.2,
    confidence: float = 0.25,
    device: str = "auto",
    visualize: bool = False,
    compare: bool = False
):
    """
    Run SAHI inference on images.
    
    Args:
        model_path: Path to YOLO model
        image_path: Single image path
        images_dir: Directory of images
        output_dir: Output directory for results
        slice_size: SAHI slice size
        overlap_ratio: SAHI overlap ratio
        confidence: Confidence threshold
        device: Inference device
        visualize: Generate visualization images
        compare: Compare SAHI vs standard inference
    """
    from app.services.sahi_inference import SAHIDetector, SAHIConfig
    
    logger.info("="*60)
    logger.info("SAHI INFERENCE")
    logger.info("="*60)
    logger.info(f"Model: {model_path}")
    logger.info(f"Slice size: {slice_size}x{slice_size}")
    logger.info(f"Overlap: {overlap_ratio:.1%}")
    logger.info(f"Confidence: {confidence}")
    
    # Initialize detector
    config = SAHIConfig(
        slice_width=slice_size,
        slice_height=slice_size,
        overlap_width_ratio=overlap_ratio,
        overlap_height_ratio=overlap_ratio,
        confidence_threshold=confidence,
        perform_standard_pred=True
    )
    
    detector = SAHIDetector(
        model_path=model_path,
        config=config,
        device=device
    )
    
    # Collect images
    images = []
    if image_path:
        images.append(image_path)
    elif images_dir:
        # Case-insensitive extension matching (Issue #4 fix)
        extensions = {'.jpg', '.jpeg', '.png', '.bmp', '.webp', '.tiff', '.tif'}
        images = [p for p in images_dir.iterdir() 
                  if p.is_file() and p.suffix.lower() in extensions]
    
    if not images:
        logger.error("No images found!")
        return
    
    logger.info(f"Processing {len(images)} image(s)...")
    
    # Setup output
    if output_dir:
        output_dir.mkdir(parents=True, exist_ok=True)
    
    all_results = []
    
    for img in images:
        logger.info(f"\nProcessing: {img.name}")
        
        try:
            # Run SAHI inference
            sahi_result = detector.predict(img)
            
            print(f"  SAHI Detections: {sahi_result.num_detections}")
            print(f"  Inference time: {sahi_result.inference_time_ms:.1f}ms")
            print(f"  Slices processed: {sahi_result.num_slices}")
            
            # Group by class
            class_counts = {}
            for det in sahi_result.detections:
                class_counts[det.class_name] = class_counts.get(det.class_name, 0) + 1
            
            if class_counts:
                print("  Detections by class:")
                for cls, count in sorted(class_counts.items()):
                    print(f"    {cls}: {count}")
            
            # Compare with standard inference
            if compare:
                std_result = detector.predict_standard(img)
                print(f"\n  Standard Detections: {std_result.num_detections}")
                print(f"  Standard time: {std_result.inference_time_ms:.1f}ms")
                
                diff = sahi_result.num_detections - std_result.num_detections
                print(f"  SAHI found {diff:+d} additional detections")
            
            # Save results
            result_dict = sahi_result.to_dict()
            if compare:
                result_dict['standard_comparison'] = {
                    'detections': std_result.num_detections,
                    'inference_time_ms': std_result.inference_time_ms,
                    'difference': sahi_result.num_detections - std_result.num_detections
                }
            all_results.append(result_dict)
            
            # Visualize
            if visualize and output_dir:
                visualize_detections(img, sahi_result, output_dir)
                
        except Exception as e:
            logger.error(f"Error processing {img.name}: {e}")
            continue
    
    # Save all results
    if output_dir and all_results:
        results_path = output_dir / "sahi_results.json"
        with open(results_path, 'w') as f:
            json.dump(all_results, f, indent=2)
        logger.info(f"\nResults saved to: {results_path}")
    
    # Print summary
    if len(all_results) > 1:
        total_dets = sum(r['detections'].__len__() if isinstance(r['detections'], list) else 0 for r in all_results)
        avg_time = sum(r['inference_time_ms'] for r in all_results) / len(all_results)
        
        print("\n" + "="*60)
        print("SUMMARY")
        print("="*60)
        print(f"Images processed: {len(all_results)}")
        print(f"Total detections: {total_dets}")
        print(f"Average inference time: {avg_time:.1f}ms")


def visualize_detections(image_path: Path, result, output_dir: Path):
    """Generate visualization of detections."""
    try:
        import cv2
    except ImportError:
        logger.warning("opencv-python not installed, skipping visualization")
        return
    
    img = cv2.imread(str(image_path))
    if img is None:
        return
    
    # Draw detections
    colors = {}
    for det in result.detections:
        # Get color for class
        if det.class_name not in colors:
            # Generate consistent color from class name
            hash_val = hash(det.class_name)
            colors[det.class_name] = (
                (hash_val & 0xFF),
                ((hash_val >> 8) & 0xFF),
                ((hash_val >> 16) & 0xFF)
            )
        
        color = colors[det.class_name]
        x1, y1, x2, y2 = [int(v) for v in det.bbox]
        
        # Draw box
        cv2.rectangle(img, (x1, y1), (x2, y2), color, 2)
        
        # Draw label
        label = f"{det.class_name}: {det.confidence:.2f}"
        label_size, _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
        cv2.rectangle(img, (x1, y1 - label_size[1] - 5), (x1 + label_size[0], y1), color, -1)
        cv2.putText(img, label, (x1, y1 - 5), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
    
    # Save
    output_path = output_dir / f"{image_path.stem}_sahi_detections.jpg"
    cv2.imwrite(str(output_path), img)
    logger.info(f"  Visualization saved: {output_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run SAHI tiled inference")
    
    parser.add_argument("--model", type=Path, required=True, help="Path to YOLO model")
    
    # Input (one required)
    input_group = parser.add_mutually_exclusive_group(required=True)
    input_group.add_argument("--image", type=Path, help="Single image path")
    input_group.add_argument("--images", type=Path, help="Directory of images")
    
    # Output
    parser.add_argument("--output", type=Path, default=None, help="Output directory")
    
    # SAHI settings
    parser.add_argument("--slice-size", type=int, default=512, help="SAHI slice size")
    parser.add_argument("--overlap", type=float, default=0.2, help="SAHI overlap ratio")
    parser.add_argument("--confidence", type=float, default=0.25, help="Confidence threshold")
    
    # Options
    parser.add_argument("--device", type=str, default="auto", help="Inference device")
    parser.add_argument("--visualize", action="store_true", help="Generate visualization images")
    parser.add_argument("--compare", action="store_true", help="Compare with standard inference")
    
    args = parser.parse_args()
    
    run_sahi_inference(
        model_path=args.model,
        image_path=args.image,
        images_dir=args.images,
        output_dir=args.output,
        slice_size=args.slice_size,
        overlap_ratio=args.overlap,
        confidence=args.confidence,
        device=args.device,
        visualize=args.visualize,
        compare=args.compare
    )
