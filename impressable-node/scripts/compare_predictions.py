#!/usr/bin/env python3
"""
Compare predictions from YOLOv8s and YOLO26s on unseen test images.
"""
import json
from pathlib import Path
from collections import defaultdict


def load_results(json_path: Path):
    """Load prediction results from JSON."""
    with open(json_path) as f:
        return json.load(f)


def compare_models(yolov8_path: Path, yolo26_path: Path):
    """Compare predictions from both models."""
    print(f"\n{'='*80}")
    print("MODEL COMPARISON: YOLOv8s vs YOLO26s on Unseen Test Set")
    print(f"{'='*80}\n")

    # Load results
    yolov8_results = load_results(yolov8_path)
    yolo26_results = load_results(yolo26_path)

    # Overall statistics
    print("OVERALL PREDICTIONS:")
    print(f"  YOLOv8s:  {yolov8_results['total_predictions']:4d} total defects detected")
    print(f"  YOLO26s:  {yolo26_results['total_predictions']:4d} total defects detected")

    diff = yolo26_results['total_predictions'] - yolov8_results['total_predictions']
    if yolov8_results['total_predictions'] > 0:
        pct_change = (diff / yolov8_results['total_predictions']) * 100
        print(f"  Difference: {diff:+4d} ({pct_change:+.1f}%)")
    else:
        print(f"  Difference: {diff:+4d}")

    # Per-class comparison
    print(f"\n{'='*80}")
    print("PREDICTIONS BY DEFECT CLASS:")
    print(f"{'='*80}")
    print(f"{'Class':<20} {'YOLOv8s':>10} {'YOLO26s':>10} {'Difference':>12} {'% Change':>12}")
    print("-" * 80)

    all_classes = set(yolov8_results['predictions_by_class'].keys()) | \
                  set(yolo26_results['predictions_by_class'].keys())

    # Sort by total detections (v8 + v26)
    class_totals = []
    for cls_name in all_classes:
        v8_count = yolov8_results['predictions_by_class'].get(cls_name, 0)
        v26_count = yolo26_results['predictions_by_class'].get(cls_name, 0)
        class_totals.append((cls_name, v8_count + v26_count))

    class_totals.sort(key=lambda x: x[1], reverse=True)

    for cls_name, _ in class_totals:
        v8_count = yolov8_results['predictions_by_class'].get(cls_name, 0)
        v26_count = yolo26_results['predictions_by_class'].get(cls_name, 0)
        diff = v26_count - v8_count

        if v8_count > 0:
            change_pct = ((v26_count / v8_count) - 1) * 100
            print(f"{cls_name:<20} {v8_count:>10} {v26_count:>10} {diff:>12} {change_pct:>11.1f}%")
        else:
            if v26_count > 0:
                print(f"{cls_name:<20} {v8_count:>10} {v26_count:>10} {diff:>12} {'NEW':>12}")
            else:
                print(f"{cls_name:<20} {v8_count:>10} {v26_count:>10} {diff:>12} {'N/A':>12}")

    # Small defect analysis
    small_defect_classes = ['surface_dirt', 'spine_tick', 'chip_out', 'surface_crease']
    print(f"\n{'='*80}")
    print("SMALL DEFECT DETECTION (STAL impact):")
    print(f"{'='*80}")

    v8_small_total = sum(yolov8_results['predictions_by_class'].get(cls, 0) for cls in small_defect_classes)
    v26_small_total = sum(yolo26_results['predictions_by_class'].get(cls, 0) for cls in small_defect_classes)

    print(f"\nTarget small defect classes: {', '.join(small_defect_classes)}")
    print(f"  YOLOv8s:  {v8_small_total:4d} small defects")
    print(f"  YOLO26s:  {v26_small_total:4d} small defects")

    if v8_small_total > 0:
        small_diff = v26_small_total - v8_small_total
        small_pct = (small_diff / v8_small_total) * 100
        print(f"  Improvement: {small_diff:+4d} ({small_pct:+.1f}%)")
        print(f"\nThis measures YOLO26's STAL (Small-Target-Aware Label Assignment) effectiveness")

    # Per-image statistics
    print(f"\n{'='*80}")
    print("PER-IMAGE STATISTICS:")
    print(f"{'='*80}")

    images_with_more_v26 = 0
    images_with_more_v8 = 0
    images_equal = 0

    for v8_img, v26_img in zip(yolov8_results['images'], yolo26_results['images']):
        v8_preds = v8_img['num_predictions']
        v26_preds = v26_img['num_predictions']

        if v26_preds > v8_preds:
            images_with_more_v26 += 1
        elif v8_preds > v26_preds:
            images_with_more_v8 += 1
        else:
            images_equal += 1

    total_images = len(yolov8_results['images'])
    print(f"Total images: {total_images}")
    print(f"  YOLO26s detected more:  {images_with_more_v26:3d} images ({images_with_more_v26/total_images*100:.1f}%)")
    print(f"  YOLOv8s detected more:  {images_with_more_v8:3d} images ({images_with_more_v8/total_images*100:.1f}%)")
    print(f"  Equal detections:       {images_equal:3d} images ({images_equal/total_images*100:.1f}%)")

    # Top differences
    print(f"\n{'='*80}")
    print("TOP 10 IMAGES WITH LARGEST DIFFERENCES:")
    print(f"{'='*80}")
    print(f"{'Image':<50} {'YOLOv8s':>10} {'YOLO26s':>10} {'Diff':>8}")
    print("-" * 80)

    image_diffs = []
    for v8_img, v26_img in zip(yolov8_results['images'], yolo26_results['images']):
        diff = v26_img['num_predictions'] - v8_img['num_predictions']
        image_diffs.append((v8_img['image_name'], v8_img['num_predictions'],
                          v26_img['num_predictions'], diff))

    # Sort by absolute difference
    image_diffs.sort(key=lambda x: abs(x[3]), reverse=True)

    for img_name, v8_count, v26_count, diff in image_diffs[:10]:
        # Truncate long names
        display_name = img_name[:47] + '...' if len(img_name) > 50 else img_name
        print(f"{display_name:<50} {v8_count:>10} {v26_count:>10} {diff:>+8}")

    print(f"\n{'='*80}\n")


def main():
    yolov8_path = Path('data/inference_results/yolov8s_unseen_predictions.json')
    yolo26_path = Path('data/inference_results/yolo26s_unseen_predictions.json')

    if not yolov8_path.exists():
        print(f"ERROR: YOLOv8s predictions not found: {yolov8_path}")
        return

    if not yolo26_path.exists():
        print(f"ERROR: YOLO26s predictions not found: {yolo26_path}")
        return

    compare_models(yolov8_path, yolo26_path)


if __name__ == '__main__':
    main()
