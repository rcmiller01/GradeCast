#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SAHI Evaluation Script - Phase 2 Implementation.

Evaluates SAHI tiled inference against standard inference to establish
performance baselines and measure improvements for small object detection.

Usage:
    # Basic evaluation
    poetry run python scripts/evaluate_sahi.py --model artifacts/detection/best.pt
    
    # Full benchmark with comparison report
    poetry run python scripts/evaluate_sahi.py --model artifacts/detection/best.pt --benchmark --output reports/sahi_eval.json

    # Custom slice sizes
    poetry run python scripts/evaluate_sahi.py --model artifacts/detection/best.pt --slice-size 384 --overlap 0.3
"""

import argparse
import json
import logging
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

# Add project root to path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


@dataclass
class EvaluationMetrics:
    """Metrics for a single evaluation run."""
    
    # Detection counts
    total_detections: int = 0
    small_object_detections: int = 0  # Objects < 1% of image area
    
    # Per-class breakdown
    detections_per_class: Dict[str, int] = field(default_factory=dict)
    
    # Confidence distribution
    mean_confidence: float = 0.0
    confidence_std: float = 0.0
    
    # Timing
    total_inference_time_ms: float = 0.0
    mean_inference_time_ms: float = 0.0
    
    # COCO-style metrics (if ground truth available)
    precision: Optional[float] = None
    recall: Optional[float] = None
    map50: Optional[float] = None
    map50_95: Optional[float] = None
    
    # Small object specific
    small_object_recall: Optional[float] = None
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            "total_detections": self.total_detections,
            "small_object_detections": self.small_object_detections,
            "detections_per_class": self.detections_per_class,
            "mean_confidence": self.mean_confidence,
            "confidence_std": self.confidence_std,
            "total_inference_time_ms": self.total_inference_time_ms,
            "mean_inference_time_ms": self.mean_inference_time_ms,
            "precision": self.precision,
            "recall": self.recall,
            "map50": self.map50,
            "map50_95": self.map50_95,
            "small_object_recall": self.small_object_recall
        }


@dataclass
class ComparisonResult:
    """Result comparing SAHI vs standard inference."""
    
    sahi_metrics: EvaluationMetrics
    standard_metrics: EvaluationMetrics
    
    # Per-image comparisons
    per_image_results: List[Dict[str, Any]] = field(default_factory=list)
    
    # Summary
    images_evaluated: int = 0
    evaluation_timestamp: str = ""
    model_path: str = ""
    sahi_config: Dict[str, Any] = field(default_factory=dict)
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            "sahi_metrics": self.sahi_metrics.to_dict(),
            "standard_metrics": self.standard_metrics.to_dict(),
            "per_image_results": self.per_image_results,
            "images_evaluated": self.images_evaluated,
            "evaluation_timestamp": self.evaluation_timestamp,
            "model_path": self.model_path,
            "sahi_config": self.sahi_config,
            "summary": self.get_summary()
        }
    
    def get_summary(self) -> Dict[str, Any]:
        """Generate summary comparison."""
        sahi = self.sahi_metrics
        std = self.standard_metrics
        
        return {
            "detection_improvement": {
                "total": sahi.total_detections - std.total_detections,
                "percentage": ((sahi.total_detections / std.total_detections - 1) * 100) if std.total_detections > 0 else 0
            },
            "small_object_improvement": {
                "total": sahi.small_object_detections - std.small_object_detections,
                "percentage": ((sahi.small_object_detections / std.small_object_detections - 1) * 100) if std.small_object_detections > 0 else 0
            },
            "time_overhead_ms": sahi.mean_inference_time_ms - std.mean_inference_time_ms,
            "time_overhead_percentage": ((sahi.mean_inference_time_ms / std.mean_inference_time_ms - 1) * 100) if std.mean_inference_time_ms > 0 else 0
        }


def load_ground_truth_coco(coco_json_path: Path) -> Dict[str, List[Dict]]:
    """
    Load ground truth annotations from COCO format JSON.
    
    Returns:
        Dictionary mapping image filename to list of annotations
    """
    with open(coco_json_path, 'r') as f:
        coco_data = json.load(f)
    
    # Build image ID to filename mapping
    id_to_filename = {img['id']: img['file_name'] for img in coco_data['images']}
    
    # Build category ID to name mapping
    id_to_category = {cat['id']: cat['name'] for cat in coco_data['categories']}
    
    # Group annotations by image
    gt_by_image = defaultdict(list)
    for ann in coco_data['annotations']:
        img_id = ann['image_id']
        filename = id_to_filename.get(img_id)
        if filename:
            gt_by_image[filename].append({
                'bbox': ann['bbox'],  # [x, y, w, h] COCO format
                'category_id': ann['category_id'],
                'category_name': id_to_category.get(ann['category_id'], 'unknown'),
                'area': ann.get('area', ann['bbox'][2] * ann['bbox'][3])
            })
    
    return dict(gt_by_image)


def calculate_iou(box1: List[float], box2: List[float]) -> float:
    """
    Calculate Intersection over Union between two boxes.
    
    Args:
        box1, box2: Boxes in [x1, y1, x2, y2] format
        
    Returns:
        IoU score (0-1)
    """
    x1 = max(box1[0], box2[0])
    y1 = max(box1[1], box2[1])
    x2 = min(box1[2], box2[2])
    y2 = min(box1[3], box2[3])
    
    intersection = max(0, x2 - x1) * max(0, y2 - y1)
    
    area1 = (box1[2] - box1[0]) * (box1[3] - box1[1])
    area2 = (box2[2] - box2[0]) * (box2[3] - box2[1])
    
    union = area1 + area2 - intersection
    
    return intersection / union if union > 0 else 0


def coco_to_xyxy(bbox: List[float]) -> List[float]:
    """Convert COCO [x, y, w, h] to [x1, y1, x2, y2] format."""
    x, y, w, h = bbox
    return [x, y, x + w, y + h]


def evaluate_against_ground_truth(
    predictions: List[Dict],
    ground_truth: List[Dict],
    iou_threshold: float = 0.5,
    image_area: Optional[float] = None
) -> Dict[str, Any]:
    """
    Calculate precision, recall, and small object metrics.
    
    Args:
        predictions: List of predicted detections
        ground_truth: List of ground truth annotations
        iou_threshold: IoU threshold for matching
        image_area: Total image area for small object calculation
        
    Returns:
        Dictionary with evaluation metrics
    """
    if not ground_truth:
        return {
            'precision': 1.0 if not predictions else 0.0,
            'recall': 1.0,
            'true_positives': 0,
            'false_positives': len(predictions),
            'false_negatives': 0,
            'small_object_recall': 1.0
        }
    
    # Track matched ground truths
    matched_gt = set()
    true_positives = 0
    
    # Sort predictions by confidence (descending)
    sorted_preds = sorted(predictions, key=lambda x: x.get('confidence', 0), reverse=True)
    
    for pred in sorted_preds:
        pred_bbox = pred['bbox']  # Already in [x1, y1, x2, y2]
        
        best_iou = 0
        best_gt_idx = -1
        
        for gt_idx, gt in enumerate(ground_truth):
            if gt_idx in matched_gt:
                continue
            
            gt_bbox = coco_to_xyxy(gt['bbox'])
            iou = calculate_iou(pred_bbox, gt_bbox)
            
            if iou > best_iou:
                best_iou = iou
                best_gt_idx = gt_idx
        
        if best_iou >= iou_threshold and best_gt_idx >= 0:
            true_positives += 1
            matched_gt.add(best_gt_idx)
    
    false_positives = len(predictions) - true_positives
    false_negatives = len(ground_truth) - len(matched_gt)
    
    precision = true_positives / len(predictions) if predictions else 0
    recall = true_positives / len(ground_truth) if ground_truth else 0
    
    # Calculate small object recall (objects < 1% of image area)
    small_object_recall = None
    if image_area:
        small_object_threshold = image_area * 0.01
        small_gts = [gt for gt in ground_truth if gt['area'] < small_object_threshold]
        
        if small_gts:
            small_matched = sum(1 for idx, gt in enumerate(ground_truth) 
                              if idx in matched_gt and gt['area'] < small_object_threshold)
            small_object_recall = small_matched / len(small_gts)
    
    return {
        'precision': precision,
        'recall': recall,
        'true_positives': true_positives,
        'false_positives': false_positives,
        'false_negatives': false_negatives,
        'small_object_recall': small_object_recall
    }


def run_evaluation(
    model_path: Path,
    image_dir: Path,
    ground_truth_path: Optional[Path] = None,
    slice_size: int = 512,
    overlap_ratio: float = 0.2,
    confidence_threshold: float = 0.25,
    output_path: Optional[Path] = None,
    max_images: Optional[int] = None,
    device: str = "auto"
) -> ComparisonResult:
    """
    Run full SAHI vs standard evaluation.
    
    Args:
        model_path: Path to YOLO model
        image_dir: Directory containing test images
        ground_truth_path: Optional path to COCO JSON with ground truth
        slice_size: SAHI slice size
        overlap_ratio: SAHI overlap ratio
        confidence_threshold: Detection confidence threshold
        output_path: Optional path to save results JSON
        max_images: Maximum images to evaluate (None for all)
        device: Inference device
        
    Returns:
        ComparisonResult with all metrics
    """
    from app.services.sahi_inference import SAHIDetector, SAHIConfig
    
    logger.info("="*80)
    logger.info("SAHI EVALUATION")
    logger.info("="*80)
    logger.info(f"Model: {model_path}")
    logger.info(f"Image directory: {image_dir}")
    logger.info(f"Slice size: {slice_size}x{slice_size}")
    logger.info(f"Overlap ratio: {overlap_ratio:.1%}")
    logger.info(f"Confidence threshold: {confidence_threshold}")
    
    # Load ground truth if available
    ground_truth = {}
    if ground_truth_path and ground_truth_path.exists():
        logger.info(f"Loading ground truth from: {ground_truth_path}")
        ground_truth = load_ground_truth_coco(ground_truth_path)
        logger.info(f"Loaded GT for {len(ground_truth)} images")
    
    # Find images
    image_extensions = {'.jpg', '.jpeg', '.png', '.bmp', '.webp'}
    images = [p for p in image_dir.iterdir() 
              if p.is_file() and p.suffix.lower() in image_extensions]
    
    if max_images:
        images = images[:max_images]
    
    logger.info(f"Found {len(images)} images to evaluate")
    
    # Initialize detector
    config = SAHIConfig(
        slice_width=slice_size,
        slice_height=slice_size,
        overlap_width_ratio=overlap_ratio,
        overlap_height_ratio=overlap_ratio,
        confidence_threshold=confidence_threshold,
        perform_standard_pred=True,
        verbose=0
    )
    
    detector = SAHIDetector(
        model_path=model_path,
        config=config,
        device=device
    )
    
    # Run evaluation
    sahi_detections = []
    standard_detections = []
    sahi_confidences = []
    standard_confidences = []
    sahi_times = []
    standard_times = []
    per_image_results = []
    
    sahi_class_counts = defaultdict(int)
    standard_class_counts = defaultdict(int)
    
    sahi_small_count = 0
    standard_small_count = 0
    
    # Aggregated GT evaluation
    all_sahi_eval = {'precision': [], 'recall': [], 'small_object_recall': []}
    all_standard_eval = {'precision': [], 'recall': [], 'small_object_recall': []}
    
    try:
        from tqdm import tqdm
        image_iter = tqdm(images, desc="Evaluating")
    except ImportError:
        image_iter = images
    
    for img_path in image_iter:
        try:
            # SAHI inference
            sahi_result = detector.predict(img_path)
            
            # Standard inference
            standard_result = detector.predict_standard(img_path)
            
            image_area = sahi_result.image_width * sahi_result.image_height
            small_threshold = image_area * 0.01
            
            # Count detections
            sahi_detections.append(sahi_result.num_detections)
            standard_detections.append(standard_result.num_detections)
            
            # Timing
            sahi_times.append(sahi_result.inference_time_ms)
            standard_times.append(standard_result.inference_time_ms)
            
            # Confidences
            for det in sahi_result.detections:
                sahi_confidences.append(det.confidence)
                sahi_class_counts[det.class_name] += 1
                if det.area < small_threshold:
                    sahi_small_count += 1
            
            for det in standard_result.detections:
                standard_confidences.append(det.confidence)
                standard_class_counts[det.class_name] += 1
                if det.area < small_threshold:
                    standard_small_count += 1
            
            # Per-image comparison
            per_image = {
                'image': img_path.name,
                'sahi_detections': sahi_result.num_detections,
                'standard_detections': standard_result.num_detections,
                'sahi_time_ms': sahi_result.inference_time_ms,
                'standard_time_ms': standard_result.inference_time_ms,
                'sahi_small_objects': len(sahi_result.get_small_object_detections()),
                'standard_small_objects': len(standard_result.get_small_object_detections())
            }
            
            # Evaluate against ground truth if available
            gt_for_image = ground_truth.get(img_path.name, [])
            if gt_for_image:
                sahi_preds = [{'bbox': d.bbox, 'confidence': d.confidence, 'class_name': d.class_name} 
                             for d in sahi_result.detections]
                standard_preds = [{'bbox': d.bbox, 'confidence': d.confidence, 'class_name': d.class_name}
                                 for d in standard_result.detections]
                
                sahi_eval = evaluate_against_ground_truth(sahi_preds, gt_for_image, image_area=image_area)
                standard_eval = evaluate_against_ground_truth(standard_preds, gt_for_image, image_area=image_area)
                
                per_image['sahi_precision'] = sahi_eval['precision']
                per_image['sahi_recall'] = sahi_eval['recall']
                per_image['standard_precision'] = standard_eval['precision']
                per_image['standard_recall'] = standard_eval['recall']
                
                all_sahi_eval['precision'].append(sahi_eval['precision'])
                all_sahi_eval['recall'].append(sahi_eval['recall'])
                if sahi_eval['small_object_recall'] is not None:
                    all_sahi_eval['small_object_recall'].append(sahi_eval['small_object_recall'])
                
                all_standard_eval['precision'].append(standard_eval['precision'])
                all_standard_eval['recall'].append(standard_eval['recall'])
                if standard_eval['small_object_recall'] is not None:
                    all_standard_eval['small_object_recall'].append(standard_eval['small_object_recall'])
            
            per_image_results.append(per_image)
            
        except Exception as e:
            logger.warning(f"Error processing {img_path.name}: {e}")
            continue
    
    # Aggregate metrics
    sahi_metrics = EvaluationMetrics(
        total_detections=sum(sahi_detections),
        small_object_detections=sahi_small_count,
        detections_per_class=dict(sahi_class_counts),
        mean_confidence=np.mean(sahi_confidences) if sahi_confidences else 0,
        confidence_std=np.std(sahi_confidences) if sahi_confidences else 0,
        total_inference_time_ms=sum(sahi_times),
        mean_inference_time_ms=np.mean(sahi_times) if sahi_times else 0
    )
    
    standard_metrics = EvaluationMetrics(
        total_detections=sum(standard_detections),
        small_object_detections=standard_small_count,
        detections_per_class=dict(standard_class_counts),
        mean_confidence=np.mean(standard_confidences) if standard_confidences else 0,
        confidence_std=np.std(standard_confidences) if standard_confidences else 0,
        total_inference_time_ms=sum(standard_times),
        mean_inference_time_ms=np.mean(standard_times) if standard_times else 0
    )
    
    # Add GT-based metrics if available
    if all_sahi_eval['precision']:
        sahi_metrics.precision = np.mean(all_sahi_eval['precision'])
        sahi_metrics.recall = np.mean(all_sahi_eval['recall'])
        if all_sahi_eval['small_object_recall']:
            sahi_metrics.small_object_recall = np.mean(all_sahi_eval['small_object_recall'])
        
        standard_metrics.precision = np.mean(all_standard_eval['precision'])
        standard_metrics.recall = np.mean(all_standard_eval['recall'])
        if all_standard_eval['small_object_recall']:
            standard_metrics.small_object_recall = np.mean(all_standard_eval['small_object_recall'])
    
    result = ComparisonResult(
        sahi_metrics=sahi_metrics,
        standard_metrics=standard_metrics,
        per_image_results=per_image_results,
        images_evaluated=len(per_image_results),
        evaluation_timestamp=datetime.now().isoformat(),
        model_path=str(model_path),
        sahi_config={
            'slice_size': slice_size,
            'overlap_ratio': overlap_ratio,
            'confidence_threshold': confidence_threshold
        }
    )
    
    # Print summary
    print_evaluation_summary(result)
    
    # Save results
    if output_path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, 'w') as f:
            json.dump(result.to_dict(), f, indent=2)
        logger.info(f"Results saved to: {output_path}")
    
    return result


def print_evaluation_summary(result: ComparisonResult):
    """Print formatted evaluation summary."""
    print("\n" + "="*80)
    print("EVALUATION SUMMARY")
    print("="*80)
    
    sahi = result.sahi_metrics
    std = result.standard_metrics
    summary = result.get_summary()
    
    print(f"\nImages evaluated: {result.images_evaluated}")
    print(f"Model: {result.model_path}")
    
    print("\n--- Detection Counts ---")
    print(f"{'Metric':<30} {'SAHI':>12} {'Standard':>12} {'Diff':>12}")
    print("-"*66)
    print(f"{'Total Detections':<30} {sahi.total_detections:>12} {std.total_detections:>12} {summary['detection_improvement']['total']:>+12}")
    print(f"{'Small Object Detections':<30} {sahi.small_object_detections:>12} {std.small_object_detections:>12} {summary['small_object_improvement']['total']:>+12}")
    
    print("\n--- Confidence ---")
    print(f"{'Mean Confidence':<30} {sahi.mean_confidence:>12.3f} {std.mean_confidence:>12.3f}")
    print(f"{'Confidence Std':<30} {sahi.confidence_std:>12.3f} {std.confidence_std:>12.3f}")
    
    print("\n--- Timing ---")
    print(f"{'Mean Inference Time (ms)':<30} {sahi.mean_inference_time_ms:>12.1f} {std.mean_inference_time_ms:>12.1f} {summary['time_overhead_ms']:>+12.1f}")
    print(f"{'Total Inference Time (s)':<30} {sahi.total_inference_time_ms/1000:>12.1f} {std.total_inference_time_ms/1000:>12.1f}")
    
    if sahi.precision is not None:
        print("\n--- GT-Based Metrics ---")
        print(f"{'Precision':<30} {sahi.precision:>12.3f} {std.precision:>12.3f} {sahi.precision - std.precision:>+12.3f}")
        print(f"{'Recall':<30} {sahi.recall:>12.3f} {std.recall:>12.3f} {sahi.recall - std.recall:>+12.3f}")
        if sahi.small_object_recall is not None:
            print(f"{'Small Object Recall':<30} {sahi.small_object_recall:>12.3f} {std.small_object_recall:>12.3f} {sahi.small_object_recall - std.small_object_recall:>+12.3f}")
    
    print("\n--- Per-Class Detections (SAHI) ---")
    for cls, count in sorted(sahi.detections_per_class.items(), key=lambda x: -x[1]):
        std_count = std.detections_per_class.get(cls, 0)
        diff = count - std_count
        print(f"  {cls:<28} {count:>8} (std: {std_count:>6}, diff: {diff:>+6})")
    
    print("\n" + "="*80)
    
    # Recommendations
    print("\n--- Recommendations ---")
    if summary['small_object_improvement']['total'] > 0:
        print(f"✓ SAHI detected {summary['small_object_improvement']['total']} more small objects")
    else:
        print("! SAHI did not improve small object detection - consider smaller slice size")
    
    if summary['time_overhead_percentage'] > 300:
        print(f"! Significant time overhead ({summary['time_overhead_percentage']:.0f}%) - consider larger slice size for faster inference")
    
    if sahi.recall is not None and sahi.recall > std.recall:
        improvement = (sahi.recall - std.recall) * 100
        print(f"✓ Recall improved by {improvement:.1f} percentage points with SAHI")


def run_slice_size_benchmark(
    model_path: Path,
    image_dir: Path,
    ground_truth_path: Optional[Path] = None,
    slice_sizes: List[int] = [256, 384, 512, 640, 768],
    overlap_ratios: List[float] = [0.15, 0.2, 0.3],
    output_path: Optional[Path] = None,
    max_images: int = 20,
    device: str = "auto"
) -> Dict[str, Any]:
    """
    Benchmark different SAHI configurations to find optimal settings.
    
    Args:
        model_path: Path to YOLO model
        image_dir: Directory containing test images
        ground_truth_path: Optional path to COCO JSON with ground truth
        slice_sizes: List of slice sizes to test
        overlap_ratios: List of overlap ratios to test
        output_path: Optional path to save benchmark results
        max_images: Maximum images per configuration
        device: Inference device
        
    Returns:
        Dictionary with benchmark results
    """
    logger.info("="*80)
    logger.info("SAHI CONFIGURATION BENCHMARK")
    logger.info("="*80)
    logger.info(f"Testing {len(slice_sizes)} slice sizes × {len(overlap_ratios)} overlap ratios")
    
    results = {
        'model_path': str(model_path),
        'image_dir': str(image_dir),
        'benchmark_timestamp': datetime.now().isoformat(),
        'configurations': [],
        'best_config': None
    }
    
    best_recall = 0
    best_config = None
    
    for slice_size in slice_sizes:
        for overlap in overlap_ratios:
            logger.info(f"\nTesting: slice={slice_size}, overlap={overlap:.1%}")
            
            try:
                eval_result = run_evaluation(
                    model_path=model_path,
                    image_dir=image_dir,
                    ground_truth_path=ground_truth_path,
                    slice_size=slice_size,
                    overlap_ratio=overlap,
                    max_images=max_images,
                    device=device
                )
                
                config_result = {
                    'slice_size': slice_size,
                    'overlap_ratio': overlap,
                    'sahi_detections': eval_result.sahi_metrics.total_detections,
                    'sahi_small_objects': eval_result.sahi_metrics.small_object_detections,
                    'sahi_time_ms': eval_result.sahi_metrics.mean_inference_time_ms,
                    'sahi_recall': eval_result.sahi_metrics.recall,
                    'sahi_precision': eval_result.sahi_metrics.precision,
                    'sahi_small_object_recall': eval_result.sahi_metrics.small_object_recall
                }
                
                results['configurations'].append(config_result)
                
                # Track best config based on recall
                if eval_result.sahi_metrics.recall and eval_result.sahi_metrics.recall > best_recall:
                    best_recall = eval_result.sahi_metrics.recall
                    best_config = config_result
                    
            except Exception as e:
                logger.error(f"Error with config slice={slice_size}, overlap={overlap}: {e}")
    
    results['best_config'] = best_config
    
    # Print benchmark summary
    print("\n" + "="*80)
    print("BENCHMARK SUMMARY")
    print("="*80)
    print(f"\n{'Slice':<8} {'Overlap':<10} {'Detections':<12} {'Small Obj':<12} {'Time (ms)':<12} {'Recall':<10}")
    print("-"*64)
    
    for cfg in results['configurations']:
        recall_str = f"{cfg['sahi_recall']:.3f}" if cfg['sahi_recall'] else "N/A"
        print(f"{cfg['slice_size']:<8} {cfg['overlap_ratio']:<10.2f} {cfg['sahi_detections']:<12} {cfg['sahi_small_objects']:<12} {cfg['sahi_time_ms']:<12.1f} {recall_str:<10}")
    
    if best_config:
        print(f"\nBest configuration: slice={best_config['slice_size']}, overlap={best_config['overlap_ratio']}")
    
    # Save results
    if output_path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, 'w') as f:
            json.dump(results, f, indent=2)
        logger.info(f"Benchmark results saved to: {output_path}")
    
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Evaluate SAHI tiled inference for defect detection")
    
    parser.add_argument("--model", type=Path, required=True, help="Path to YOLO model")
    parser.add_argument("--images", type=Path, default=PROJECT_ROOT / "data/test_images", help="Image directory")
    parser.add_argument("--ground-truth", type=Path, default=None, help="COCO JSON with ground truth")
    parser.add_argument("--slice-size", type=int, default=512, help="SAHI slice size")
    parser.add_argument("--overlap", type=float, default=0.2, help="SAHI overlap ratio")
    parser.add_argument("--confidence", type=float, default=0.25, help="Confidence threshold")
    parser.add_argument("--output", type=Path, default=None, help="Output JSON path")
    parser.add_argument("--max-images", type=int, default=None, help="Maximum images to evaluate")
    parser.add_argument("--device", type=str, default="auto", help="Inference device")
    parser.add_argument("--benchmark", action="store_true", help="Run benchmark with multiple configurations")
    
    args = parser.parse_args()
    
    if args.benchmark:
        run_slice_size_benchmark(
            model_path=args.model,
            image_dir=args.images,
            ground_truth_path=args.ground_truth,
            output_path=args.output or PROJECT_ROOT / "reports/sahi_benchmark.json",
            max_images=args.max_images or 20,
            device=args.device
        )
    else:
        run_evaluation(
            model_path=args.model,
            image_dir=args.images,
            ground_truth_path=args.ground_truth,
            slice_size=args.slice_size,
            overlap_ratio=args.overlap,
            confidence_threshold=args.confidence,
            output_path=args.output,
            max_images=args.max_images,
            device=args.device
        )
