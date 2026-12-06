#!/usr/bin/env python3
"""
Compare YOLOv8s and YOLO26s predictions on unseen test images.
"""
import argparse
from pathlib import Path
from ultralytics import YOLO
import json
from collections import defaultdict


def run_inference(model_path: Path, image_list: Path, output_file: Path, conf_threshold: float = 0.25):
    """Run inference on images and save results."""
    print(f"\n{'='*70}")
    print(f"Running inference with {model_path.name}")
    print(f"{'='*70}")

    # Load model
    model = YOLO(str(model_path))

    # Load image list
    with open(image_list) as f:
        image_paths = [Path(line.strip()) for line in f if line.strip()]

    print(f"Processing {len(image_paths)} images...")

    # Run predictions
    results_data = {
        'model': str(model_path),
        'conf_threshold': conf_threshold,
        'images': [],
        'total_predictions': 0,
        'predictions_by_class': defaultdict(int)
    }

    for img_path in image_paths:
        if not img_path.exists():
            print(f"WARNING: Image not found: {img_path}")
            continue

        # Run inference
        results = model.predict(
            source=str(img_path),
            conf=conf_threshold,
            iou=0.45,
            verbose=False
        )

        # Extract predictions
        predictions = []
        for result in results:
            boxes = result.boxes
            for i in range(len(boxes)):
                box = boxes.xyxy[i].cpu().numpy().tolist()
                conf = float(boxes.conf[i].cpu().numpy())
                cls = int(boxes.cls[i].cpu().numpy())
                cls_name = model.names[cls]

                predictions.append({
                    'bbox': [float(x) for x in box],
                    'confidence': conf,
                    'class_id': cls,
                    'class_name': cls_name
                })

                results_data['predictions_by_class'][cls_name] += 1

        results_data['images'].append({
            'image_name': img_path.name,
            'image_path': str(img_path),
            'num_predictions': len(predictions),
            'predictions': predictions
        })

        results_data['total_predictions'] += len(predictions)

        if len(results_data['images']) % 10 == 0:
            print(f"  Processed {len(results_data['images'])}/{len(image_paths)} images...")

    # Save results
    with open(output_file, 'w') as f:
        json.dump(results_data, f, indent=2)

    print(f"\nResults saved to: {output_file}")
    print(f"Total predictions: {results_data['total_predictions']}")
    print(f"\nPredictions by class:")
    for cls_name, count in sorted(results_data['predictions_by_class'].items(), key=lambda x: x[1], reverse=True):
        print(f"  {cls_name}: {count}")

    return results_data


def compare_results(yolov8_results: dict, yolo26_results: dict):
    """Compare results from both models."""
    print(f"\n{'='*70}")
    print("Model Comparison")
    print(f"{'='*70}")

    print(f"\nTotal Predictions:")
    print(f"  YOLOv8s:  {yolov8_results['total_predictions']}")
    print(f"  YOLO26s:  {yolo26_results['total_predictions']}")
    print(f"  Difference: {yolo26_results['total_predictions'] - yolov8_results['total_predictions']} "
          f"({((yolo26_results['total_predictions'] / yolov8_results['total_predictions']) - 1) * 100:.1f}%)")

    print(f"\nPredictions by Class:")
    print(f"{'Class':<20} {'YOLOv8s':>10} {'YOLO26s':>10} {'Difference':>12} {'Change %':>10}")
    print("-" * 70)

    all_classes = set(yolov8_results['predictions_by_class'].keys()) | \
                  set(yolo26_results['predictions_by_class'].keys())

    for cls_name in sorted(all_classes):
        v8_count = yolov8_results['predictions_by_class'].get(cls_name, 0)
        v26_count = yolo26_results['predictions_by_class'].get(cls_name, 0)
        diff = v26_count - v8_count

        if v8_count > 0:
            change_pct = ((v26_count / v8_count) - 1) * 100
            print(f"{cls_name:<20} {v8_count:>10} {v26_count:>10} {diff:>12} {change_pct:>9.1f}%")
        else:
            print(f"{cls_name:<20} {v8_count:>10} {v26_count:>10} {diff:>12} {'N/A':>10}")

    # Per-image comparison
    print(f"\nPer-Image Predictions:")
    print(f"{'Image':>10} {'YOLOv8s':>10} {'YOLO26s':>10} {'Difference':>12}")
    print("-" * 45)

    for v8_img, v26_img in zip(yolov8_results['images'], yolo26_results['images']):
        img_name = v8_img['image_name'][:10]
        v8_preds = v8_img['num_predictions']
        v26_preds = v26_img['num_predictions']
        diff = v26_preds - v8_preds
        print(f"{img_name:>10} {v8_preds:>10} {v26_preds:>10} {diff:>12}")


def main():
    parser = argparse.ArgumentParser(description='Compare YOLOv8s and YOLO26s on unseen test images')
    parser.add_argument('--yolov8-weights', type=Path,
                        default='runs/train/yolov8s_baseline/weights/best.pt',
                        help='Path to YOLOv8s weights')
    parser.add_argument('--yolo26-weights', type=Path,
                        default='runs/train/yolo26s_baseline/weights/best.pt',
                        help='Path to YOLO26s weights')
    parser.add_argument('--image-list', type=Path,
                        default='data/unseen_test_50.txt',
                        help='Path to file with list of images')
    parser.add_argument('--output-dir', type=Path,
                        default='data/inference_results',
                        help='Directory to save results')
    parser.add_argument('--conf', type=float, default=0.25,
                        help='Confidence threshold')

    args = parser.parse_args()

    # Create output directory
    args.output_dir.mkdir(parents=True, exist_ok=True)

    # Run inference with YOLOv8s
    yolov8_output = args.output_dir / 'yolov8s_predictions.json'
    yolov8_results = run_inference(args.yolov8_weights, args.image_list, yolov8_output, args.conf)

    # Run inference with YOLO26s
    yolo26_output = args.output_dir / 'yolo26s_predictions.json'
    yolo26_results = run_inference(args.yolo26_weights, args.image_list, yolo26_output, args.conf)

    # Compare results
    compare_results(yolov8_results, yolo26_results)

    print(f"\n{'='*70}")
    print("Comparison complete!")
    print(f"Results saved to: {args.output_dir}")
    print(f"{'='*70}\n")


if __name__ == '__main__':
    main()
