#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SAHI Benchmark & Comparison Tool - Phase 6 Implementation.

Comprehensive benchmarking tool to compare:
- Baseline (non-SAHI) model performance
- SAHI with old model
- SAHI with new (combined-trained) model

Generates detailed performance reports with visualizations.

Usage:
    # Compare baseline vs SAHI
    poetry run python scripts/sahi_benchmark.py \
        --baseline-model artifacts/detection/baseline.pt \
        --images data/test_images \
        --ground-truth data/vlm_annotations_val.json

    # Full comparison (baseline, old+SAHI, new+SAHI)
    poetry run python scripts/sahi_benchmark.py \
        --baseline-model artifacts/detection/baseline.pt \
        --sahi-model runs/combined/combined_train/weights/best.pt \
        --images data/test_images \
        --ground-truth data/vlm_annotations_val.json \
        --output reports/sahi_benchmark
"""

import argparse
import json
import logging
import sys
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
class BenchmarkConfig:
    """Configuration for benchmark runs."""
    
    # SAHI settings
    slice_sizes: List[int] = field(default_factory=lambda: [512])
    overlap_ratio: float = 0.2
    confidence_threshold: float = 0.25
    
    # Evaluation settings
    iou_thresholds: List[float] = field(default_factory=lambda: [0.5, 0.75])
    small_object_threshold: float = 0.01  # Objects < 1% of image area
    
    # Output settings
    generate_visualizations: bool = True
    save_predictions: bool = True


@dataclass
class ModelBenchmarkResult:
    """Results from benchmarking a single model configuration."""
    
    model_name: str
    model_path: str
    use_sahi: bool
    sahi_config: Optional[Dict[str, Any]] = None
    
    # Detection counts
    total_detections: int = 0
    per_class_detections: Dict[str, int] = field(default_factory=dict)
    
    # Timing
    mean_inference_time_ms: float = 0.0
    total_inference_time_ms: float = 0.0
    
    # COCO metrics
    precision: float = 0.0
    recall: float = 0.0
    f1_score: float = 0.0
    map50: float = 0.0
    map75: float = 0.0
    map50_95: float = 0.0
    
    # Small object metrics
    small_object_recall: float = 0.0
    small_object_precision: float = 0.0
    small_object_count: int = 0
    
    # Per-image results
    per_image_results: List[Dict[str, Any]] = field(default_factory=list)
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'model_name': self.model_name,
            'model_path': self.model_path,
            'use_sahi': self.use_sahi,
            'sahi_config': self.sahi_config,
            'total_detections': self.total_detections,
            'per_class_detections': self.per_class_detections,
            'mean_inference_time_ms': self.mean_inference_time_ms,
            'total_inference_time_ms': self.total_inference_time_ms,
            'precision': self.precision,
            'recall': self.recall,
            'f1_score': self.f1_score,
            'map50': self.map50,
            'map75': self.map75,
            'map50_95': self.map50_95,
            'small_object_recall': self.small_object_recall,
            'small_object_precision': self.small_object_precision,
            'small_object_count': self.small_object_count
        }


@dataclass 
class ComprehensiveBenchmarkResult:
    """Complete benchmark comparison results."""
    
    timestamp: str
    config: Dict[str, Any]
    
    baseline_result: Optional[ModelBenchmarkResult] = None
    baseline_sahi_result: Optional[ModelBenchmarkResult] = None
    new_model_result: Optional[ModelBenchmarkResult] = None
    new_model_sahi_result: Optional[ModelBenchmarkResult] = None
    
    images_evaluated: int = 0
    ground_truth_annotations: int = 0
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'timestamp': self.timestamp,
            'config': self.config,
            'images_evaluated': self.images_evaluated,
            'ground_truth_annotations': self.ground_truth_annotations,
            'results': {
                'baseline': self.baseline_result.to_dict() if self.baseline_result else None,
                'baseline_sahi': self.baseline_sahi_result.to_dict() if self.baseline_sahi_result else None,
                'new_model': self.new_model_result.to_dict() if self.new_model_result else None,
                'new_model_sahi': self.new_model_sahi_result.to_dict() if self.new_model_sahi_result else None
            },
            'summary': self.get_summary()
        }
    
    def get_summary(self) -> Dict[str, Any]:
        """Generate improvement summary."""
        summary = {}
        
        # Compare baseline vs baseline+SAHI
        if self.baseline_result and self.baseline_sahi_result:
            summary['sahi_improvement_baseline'] = {
                'recall_delta': self.baseline_sahi_result.recall - self.baseline_result.recall,
                'precision_delta': self.baseline_sahi_result.precision - self.baseline_result.precision,
                'small_object_recall_delta': self.baseline_sahi_result.small_object_recall - self.baseline_result.small_object_recall,
                'time_overhead_ms': self.baseline_sahi_result.mean_inference_time_ms - self.baseline_result.mean_inference_time_ms
            }
        
        # Compare baseline vs new model
        if self.baseline_result and self.new_model_result:
            summary['model_improvement'] = {
                'recall_delta': self.new_model_result.recall - self.baseline_result.recall,
                'precision_delta': self.new_model_result.precision - self.baseline_result.precision,
                'small_object_recall_delta': self.new_model_result.small_object_recall - self.baseline_result.small_object_recall
            }
        
        # Compare new model vs new model+SAHI
        if self.new_model_result and self.new_model_sahi_result:
            summary['sahi_improvement_new'] = {
                'recall_delta': self.new_model_sahi_result.recall - self.new_model_result.recall,
                'precision_delta': self.new_model_sahi_result.precision - self.new_model_result.precision,
                'small_object_recall_delta': self.new_model_sahi_result.small_object_recall - self.new_model_result.small_object_recall,
                'time_overhead_ms': self.new_model_sahi_result.mean_inference_time_ms - self.new_model_result.mean_inference_time_ms
            }
        
        # Overall improvement (baseline vs new+SAHI)
        if self.baseline_result and self.new_model_sahi_result:
            summary['total_improvement'] = {
                'recall_delta': self.new_model_sahi_result.recall - self.baseline_result.recall,
                'precision_delta': self.new_model_sahi_result.precision - self.baseline_result.precision,
                'small_object_recall_delta': self.new_model_sahi_result.small_object_recall - self.baseline_result.small_object_recall,
                'recall_percentage': ((self.new_model_sahi_result.recall / self.baseline_result.recall - 1) * 100) if self.baseline_result.recall > 0 else 0
            }
        
        return summary


def load_ground_truth(coco_json_path: Path) -> Tuple[Dict[str, List[Dict]], Dict[int, str]]:
    """
    Load ground truth from COCO JSON.
    
    Returns:
        Tuple of (gt_by_filename, category_mapping)
    """
    with open(coco_json_path, 'r') as f:
        coco_data = json.load(f)
    
    id_to_filename = {img['id']: img for img in coco_data['images']}
    id_to_category = {cat['id']: cat['name'] for cat in coco_data['categories']}
    
    gt_by_filename = defaultdict(list)
    for ann in coco_data['annotations']:
        img_info = id_to_filename.get(ann['image_id'])
        if img_info:
            gt_by_filename[img_info['file_name']].append({
                'bbox': ann['bbox'],  # COCO format [x, y, w, h]
                'category_name': id_to_category.get(ann['category_id'], 'unknown'),
                'area': ann.get('area', ann['bbox'][2] * ann['bbox'][3]),
                'image_width': img_info['width'],
                'image_height': img_info['height']
            })
    
    return dict(gt_by_filename), id_to_category


def calculate_iou(box1: List[float], box2: List[float]) -> float:
    """Calculate IoU between two boxes in [x1, y1, x2, y2] format."""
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
    """Convert COCO [x, y, w, h] to [x1, y1, x2, y2]."""
    return [bbox[0], bbox[1], bbox[0] + bbox[2], bbox[1] + bbox[3]]


def evaluate_predictions(
    predictions: List[Dict],
    ground_truth: List[Dict],
    iou_threshold: float = 0.5,
    small_object_threshold: float = 0.01
) -> Dict[str, Any]:
    """
    Evaluate predictions against ground truth.
    
    Args:
        predictions: List of predictions with 'bbox' (xyxy), 'confidence', 'class_name'
        ground_truth: List of GT with 'bbox' (coco), 'category_name', 'area'
        iou_threshold: IoU threshold for matching
        small_object_threshold: Max area ratio for "small" objects
        
    Returns:
        Evaluation metrics dictionary
    """
    if not ground_truth:
        return {
            'precision': 1.0 if not predictions else 0.0,
            'recall': 1.0,
            'f1': 0.0,
            'tp': 0, 'fp': len(predictions), 'fn': 0,
            'small_object_recall': 1.0,
            'small_object_precision': 1.0
        }
    
    # Sort predictions by confidence
    sorted_preds = sorted(predictions, key=lambda x: x.get('confidence', 0), reverse=True)
    
    matched_gt = set()
    tp = 0
    
    # Get image area from first GT annotation
    image_area = None
    if ground_truth and 'image_width' in ground_truth[0]:
        image_area = ground_truth[0]['image_width'] * ground_truth[0]['image_height']
    
    small_area_threshold = image_area * small_object_threshold if image_area else float('inf')
    
    for pred in sorted_preds:
        pred_bbox = pred['bbox']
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
            tp += 1
            matched_gt.add(best_gt_idx)
    
    fp = len(predictions) - tp
    fn = len(ground_truth) - len(matched_gt)
    
    precision = tp / len(predictions) if predictions else 0
    recall = tp / len(ground_truth) if ground_truth else 0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) > 0 else 0
    
    # Small object metrics
    small_gts = [gt for gt in ground_truth if gt['area'] < small_area_threshold]
    small_matched = sum(1 for idx, gt in enumerate(ground_truth) 
                       if idx in matched_gt and gt['area'] < small_area_threshold)
    
    small_recall = small_matched / len(small_gts) if small_gts else 1.0
    
    # Calculate small object precision (predictions matching small objects)
    small_tp = 0
    for pred in sorted_preds:
        pred_bbox = pred['bbox']
        for gt_idx, gt in enumerate(ground_truth):
            if gt['area'] >= small_area_threshold:
                continue
            gt_bbox = coco_to_xyxy(gt['bbox'])
            if calculate_iou(pred_bbox, gt_bbox) >= iou_threshold:
                small_tp += 1
                break
    
    small_precision = small_tp / len(predictions) if predictions else 0
    
    return {
        'precision': precision,
        'recall': recall,
        'f1': f1,
        'tp': tp,
        'fp': fp,
        'fn': fn,
        'small_object_recall': small_recall,
        'small_object_precision': small_precision,
        'small_object_count': len(small_gts)
    }


def benchmark_model(
    model_path: Path,
    image_dir: Path,
    ground_truth: Dict[str, List[Dict]],
    use_sahi: bool = False,
    sahi_config: Optional[Dict[str, Any]] = None,
    config: BenchmarkConfig = None,
    device: str = "auto"
) -> ModelBenchmarkResult:
    """
    Benchmark a single model configuration.
    
    Args:
        model_path: Path to model weights
        image_dir: Directory with test images
        ground_truth: Ground truth by filename
        use_sahi: Whether to use SAHI inference
        sahi_config: SAHI configuration
        config: Benchmark configuration
        device: Inference device
        
    Returns:
        ModelBenchmarkResult with all metrics
    """
    from app.services.sahi_inference import SAHIDetector, SAHIConfig
    
    config = config or BenchmarkConfig()
    
    model_name = f"{model_path.stem}{'_sahi' if use_sahi else ''}"
    logger.info(f"\nBenchmarking: {model_name}")
    
    # Initialize detector
    if use_sahi:
        sahi_cfg = SAHIConfig(
            slice_width=sahi_config.get('slice_size', 512),
            slice_height=sahi_config.get('slice_size', 512),
            overlap_width_ratio=sahi_config.get('overlap_ratio', 0.2),
            overlap_height_ratio=sahi_config.get('overlap_ratio', 0.2),
            confidence_threshold=config.confidence_threshold,
            verbose=0
        )
        detector = SAHIDetector(model_path=model_path, config=sahi_cfg, device=device)
    else:
        detector = SAHIDetector(model_path=model_path, device=device)
    
    # Find test images
    image_extensions = {'.jpg', '.jpeg', '.png', '.bmp', '.webp'}
    images = [p for p in image_dir.iterdir() 
              if p.is_file() and p.suffix.lower() in image_extensions]
    
    # Collect results
    all_predictions = []
    all_gt = []
    inference_times = []
    class_counts = defaultdict(int)
    per_image_results = []
    small_object_total = 0
    
    try:
        from tqdm import tqdm
        image_iter = tqdm(images, desc=f"Evaluating {model_name}")
    except ImportError:
        image_iter = images
    
    for img_path in image_iter:
        gt_for_image = ground_truth.get(img_path.name, [])
        
        try:
            if use_sahi:
                result = detector.predict(img_path)
            else:
                result = detector.predict_standard(img_path)
            
            predictions = []
            for det in result.detections:
                predictions.append({
                    'bbox': det.bbox,
                    'confidence': det.confidence,
                    'class_name': det.class_name
                })
                class_counts[det.class_name] += 1
            
            inference_times.append(result.inference_time_ms)
            
            # Add image dimensions to GT for small object calculation
            for gt in gt_for_image:
                gt['image_width'] = result.image_width
                gt['image_height'] = result.image_height
            
            # Per-image evaluation
            img_eval = evaluate_predictions(
                predictions, gt_for_image,
                iou_threshold=0.5,
                small_object_threshold=config.small_object_threshold
            )
            
            per_image_results.append({
                'image': img_path.name,
                'num_predictions': len(predictions),
                'num_gt': len(gt_for_image),
                'inference_time_ms': result.inference_time_ms,
                **img_eval
            })
            
            all_predictions.extend(predictions)
            all_gt.extend(gt_for_image)
            small_object_total += img_eval['small_object_count']
            
        except Exception as e:
            logger.warning(f"Error processing {img_path.name}: {e}")
    
    # Aggregate metrics
    total_detections = len(all_predictions)
    
    # Calculate overall metrics
    overall_eval = {
        'precision': np.mean([r['precision'] for r in per_image_results]) if per_image_results else 0,
        'recall': np.mean([r['recall'] for r in per_image_results]) if per_image_results else 0,
        'small_object_recall': np.mean([r['small_object_recall'] for r in per_image_results]) if per_image_results else 0,
        'small_object_precision': np.mean([r['small_object_precision'] for r in per_image_results]) if per_image_results else 0
    }
    
    f1 = 2 * overall_eval['precision'] * overall_eval['recall'] / (overall_eval['precision'] + overall_eval['recall']) if (overall_eval['precision'] + overall_eval['recall']) > 0 else 0
    
    result = ModelBenchmarkResult(
        model_name=model_name,
        model_path=str(model_path),
        use_sahi=use_sahi,
        sahi_config=sahi_config,
        total_detections=total_detections,
        per_class_detections=dict(class_counts),
        mean_inference_time_ms=np.mean(inference_times) if inference_times else 0,
        total_inference_time_ms=sum(inference_times),
        precision=overall_eval['precision'],
        recall=overall_eval['recall'],
        f1_score=f1,
        small_object_recall=overall_eval['small_object_recall'],
        small_object_precision=overall_eval['small_object_precision'],
        small_object_count=small_object_total,
        per_image_results=per_image_results
    )
    
    return result


def run_comprehensive_benchmark(
    baseline_model: Optional[Path] = None,
    sahi_model: Optional[Path] = None,
    image_dir: Path = None,
    ground_truth_path: Optional[Path] = None,
    output_dir: Optional[Path] = None,
    config: BenchmarkConfig = None,
    device: str = "auto"
) -> ComprehensiveBenchmarkResult:
    """
    Run comprehensive benchmark comparing all model configurations.
    
    Args:
        baseline_model: Path to baseline model (non-SAHI trained)
        sahi_model: Path to SAHI-optimized model
        image_dir: Directory with test images
        ground_truth_path: Path to COCO JSON with ground truth
        output_dir: Output directory for reports
        config: Benchmark configuration
        device: Inference device
        
    Returns:
        ComprehensiveBenchmarkResult with all comparisons
    """
    config = config or BenchmarkConfig()
    
    logger.info("="*80)
    logger.info("COMPREHENSIVE SAHI BENCHMARK")
    logger.info("="*80)
    
    # Load ground truth
    ground_truth = {}
    total_gt_annotations = 0
    if ground_truth_path and ground_truth_path.exists():
        logger.info(f"Loading ground truth: {ground_truth_path}")
        ground_truth, _ = load_ground_truth(ground_truth_path)
        total_gt_annotations = sum(len(v) for v in ground_truth.values())
        logger.info(f"  Loaded {total_gt_annotations} annotations for {len(ground_truth)} images")
    
    # Count images
    image_extensions = {'.jpg', '.jpeg', '.png', '.bmp', '.webp'}
    images = [p for p in image_dir.iterdir() 
              if p.is_file() and p.suffix.lower() in image_extensions]
    
    result = ComprehensiveBenchmarkResult(
        timestamp=datetime.now().isoformat(),
        config={
            'slice_sizes': config.slice_sizes,
            'overlap_ratio': config.overlap_ratio,
            'confidence_threshold': config.confidence_threshold,
            'small_object_threshold': config.small_object_threshold
        },
        images_evaluated=len(images),
        ground_truth_annotations=total_gt_annotations
    )
    
    sahi_config = {
        'slice_size': config.slice_sizes[0],
        'overlap_ratio': config.overlap_ratio
    }
    
    # Benchmark configurations
    if baseline_model and baseline_model.exists():
        # Baseline without SAHI
        logger.info("\n--- Baseline Model (no SAHI) ---")
        result.baseline_result = benchmark_model(
            model_path=baseline_model,
            image_dir=image_dir,
            ground_truth=ground_truth,
            use_sahi=False,
            config=config,
            device=device
        )
        
        # Baseline with SAHI
        logger.info("\n--- Baseline Model + SAHI ---")
        result.baseline_sahi_result = benchmark_model(
            model_path=baseline_model,
            image_dir=image_dir,
            ground_truth=ground_truth,
            use_sahi=True,
            sahi_config=sahi_config,
            config=config,
            device=device
        )
    
    if sahi_model and sahi_model.exists():
        # New model without SAHI
        logger.info("\n--- New Model (no SAHI) ---")
        result.new_model_result = benchmark_model(
            model_path=sahi_model,
            image_dir=image_dir,
            ground_truth=ground_truth,
            use_sahi=False,
            config=config,
            device=device
        )
        
        # New model with SAHI
        logger.info("\n--- New Model + SAHI ---")
        result.new_model_sahi_result = benchmark_model(
            model_path=sahi_model,
            image_dir=image_dir,
            ground_truth=ground_truth,
            use_sahi=True,
            sahi_config=sahi_config,
            config=config,
            device=device
        )
    
    # Print summary
    print_benchmark_summary(result)
    
    # Save results
    if output_dir:
        output_dir.mkdir(parents=True, exist_ok=True)
        
        # Save JSON report
        json_path = output_dir / "benchmark_results.json"
        with open(json_path, 'w') as f:
            json.dump(result.to_dict(), f, indent=2)
        logger.info(f"\nResults saved to: {json_path}")
        
        # Generate visualizations
        if config.generate_visualizations:
            generate_benchmark_visualizations(result, output_dir)
    
    return result


def print_benchmark_summary(result: ComprehensiveBenchmarkResult):
    """Print formatted benchmark summary."""
    print("\n" + "="*100)
    print("BENCHMARK RESULTS SUMMARY")
    print("="*100)
    
    print(f"\nImages evaluated: {result.images_evaluated}")
    print(f"Ground truth annotations: {result.ground_truth_annotations}")
    
    # Collect all results
    configs = []
    if result.baseline_result:
        configs.append(("Baseline", result.baseline_result))
    if result.baseline_sahi_result:
        configs.append(("Baseline+SAHI", result.baseline_sahi_result))
    if result.new_model_result:
        configs.append(("NewModel", result.new_model_result))
    if result.new_model_sahi_result:
        configs.append(("NewModel+SAHI", result.new_model_sahi_result))
    
    if not configs:
        print("\nNo results to display.")
        return
    
    # Print comparison table
    print("\n--- Performance Comparison ---")
    header = f"{'Configuration':<20} {'Precision':>10} {'Recall':>10} {'F1':>10} {'SmallRecall':>12} {'Time(ms)':>10} {'Detections':>12}"
    print(header)
    print("-"*len(header))
    
    for name, r in configs:
        print(f"{name:<20} {r.precision:>10.3f} {r.recall:>10.3f} {r.f1_score:>10.3f} {r.small_object_recall:>12.3f} {r.mean_inference_time_ms:>10.1f} {r.total_detections:>12}")
    
    # Print improvements
    summary = result.get_summary()
    
    if 'sahi_improvement_baseline' in summary:
        imp = summary['sahi_improvement_baseline']
        print("\n--- SAHI Improvement (Baseline) ---")
        print(f"  Recall: {imp['recall_delta']:+.3f}")
        print(f"  Precision: {imp['precision_delta']:+.3f}")
        print(f"  Small Object Recall: {imp['small_object_recall_delta']:+.3f}")
        print(f"  Time Overhead: {imp['time_overhead_ms']:+.1f}ms")
    
    if 'model_improvement' in summary:
        imp = summary['model_improvement']
        print("\n--- Model Improvement (Baseline → New Model) ---")
        print(f"  Recall: {imp['recall_delta']:+.3f}")
        print(f"  Precision: {imp['precision_delta']:+.3f}")
        print(f"  Small Object Recall: {imp['small_object_recall_delta']:+.3f}")
    
    if 'total_improvement' in summary:
        imp = summary['total_improvement']
        print("\n--- Total Improvement (Baseline → New+SAHI) ---")
        print(f"  Recall: {imp['recall_delta']:+.3f} ({imp['recall_percentage']:+.1f}%)")
        print(f"  Precision: {imp['precision_delta']:+.3f}")
        print(f"  Small Object Recall: {imp['small_object_recall_delta']:+.3f}")
    
    print("\n" + "="*100)


def generate_benchmark_visualizations(result: ComprehensiveBenchmarkResult, output_dir: Path):
    """Generate visualization charts for benchmark results."""
    try:
        import matplotlib.pyplot as plt
        import seaborn as sns
    except ImportError:
        logger.warning("matplotlib/seaborn not installed, skipping visualizations")
        return
    
    # Collect data
    configs = []
    if result.baseline_result:
        configs.append(("Baseline", result.baseline_result))
    if result.baseline_sahi_result:
        configs.append(("Baseline+SAHI", result.baseline_sahi_result))
    if result.new_model_result:
        configs.append(("NewModel", result.new_model_result))
    if result.new_model_sahi_result:
        configs.append(("NewModel+SAHI", result.new_model_sahi_result))
    
    if not configs:
        return
    
    names = [c[0] for c in configs]
    precision = [c[1].precision for c in configs]
    recall = [c[1].recall for c in configs]
    small_recall = [c[1].small_object_recall for c in configs]
    times = [c[1].mean_inference_time_ms for c in configs]
    
    # Create figure with subplots
    fig, axes = plt.subplots(2, 2, figsize=(14, 10))
    
    # Precision & Recall bar chart
    ax = axes[0, 0]
    x = np.arange(len(names))
    width = 0.35
    ax.bar(x - width/2, precision, width, label='Precision', color='steelblue')
    ax.bar(x + width/2, recall, width, label='Recall', color='coral')
    ax.set_ylabel('Score')
    ax.set_title('Precision & Recall Comparison')
    ax.set_xticks(x)
    ax.set_xticklabels(names, rotation=15)
    ax.legend()
    ax.set_ylim(0, 1)
    ax.grid(axis='y', alpha=0.3)
    
    # Small object recall
    ax = axes[0, 1]
    colors = ['steelblue' if 'SAHI' not in n else 'coral' for n in names]
    ax.bar(names, small_recall, color=colors)
    ax.set_ylabel('Small Object Recall')
    ax.set_title('Small Object Detection Performance')
    ax.set_xticklabels(names, rotation=15)
    ax.set_ylim(0, 1)
    ax.grid(axis='y', alpha=0.3)
    
    # Inference time
    ax = axes[1, 0]
    ax.bar(names, times, color='seagreen')
    ax.set_ylabel('Time (ms)')
    ax.set_title('Mean Inference Time')
    ax.set_xticklabels(names, rotation=15)
    ax.grid(axis='y', alpha=0.3)
    
    # Detection count by class (for best config)
    ax = axes[1, 1]
    best_result = configs[-1][1]  # Use last (presumably best) config
    classes = list(best_result.per_class_detections.keys())[:10]  # Top 10 classes
    counts = [best_result.per_class_detections.get(c, 0) for c in classes]
    ax.barh(classes, counts, color='purple')
    ax.set_xlabel('Detections')
    ax.set_title(f'Detections by Class ({configs[-1][0]})')
    ax.grid(axis='x', alpha=0.3)
    
    plt.tight_layout()
    
    # Save figure
    fig_path = output_dir / "benchmark_comparison.png"
    plt.savefig(fig_path, dpi=150, bbox_inches='tight')
    plt.close()
    
    logger.info(f"Visualization saved to: {fig_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Comprehensive SAHI benchmark")
    
    parser.add_argument("--baseline-model", type=Path, default=None, help="Baseline model path")
    parser.add_argument("--sahi-model", type=Path, default=None, help="SAHI-optimized model path")
    parser.add_argument("--images", type=Path, required=True, help="Test image directory")
    parser.add_argument("--ground-truth", type=Path, default=None, help="COCO JSON ground truth")
    parser.add_argument("--output", type=Path, default=PROJECT_ROOT / "reports/sahi_benchmark", help="Output directory")
    
    parser.add_argument("--slice-size", type=int, default=512, help="SAHI slice size")
    parser.add_argument("--overlap", type=float, default=0.2, help="SAHI overlap ratio")
    parser.add_argument("--confidence", type=float, default=0.25, help="Confidence threshold")
    parser.add_argument("--small-threshold", type=float, default=0.01, help="Small object area threshold")
    
    parser.add_argument("--device", type=str, default="auto", help="Inference device")
    parser.add_argument("--no-viz", action="store_true", help="Skip visualizations")
    
    args = parser.parse_args()
    
    if not args.baseline_model and not args.sahi_model:
        parser.error("At least one of --baseline-model or --sahi-model is required")
    
    config = BenchmarkConfig(
        slice_sizes=[args.slice_size],
        overlap_ratio=args.overlap,
        confidence_threshold=args.confidence,
        small_object_threshold=args.small_threshold,
        generate_visualizations=not args.no_viz
    )
    
    run_comprehensive_benchmark(
        baseline_model=args.baseline_model,
        sahi_model=args.sahi_model,
        image_dir=args.images,
        ground_truth_path=args.ground_truth,
        output_dir=args.output,
        config=config,
        device=args.device
    )
