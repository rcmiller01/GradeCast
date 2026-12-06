#!/usr/bin/env python3
"""
Run inference with a single model on unseen test images.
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
    print(f"Loading model from: {model_path}")
    model = YOLO(str(model_path))

    # Load image list
    with open(image_list) as f:
        image_paths = [Path(line.strip()) for line in f if line.strip()]

    print(f"Processing {len(image_paths)} images...")
    print(f"Confidence threshold: {conf_threshold}")

    # Run predictions
    results_data = {
        'model': str(model_path),
        'conf_threshold': conf_threshold,
        'images': [],
        'total_predictions': 0,
        'predictions_by_class': defaultdict(int)
    }

    for idx, img_path in enumerate(image_paths, 1):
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

        print(f"  [{idx}/{len(image_paths)}] {img_path.name}: {len(predictions)} predictions")

    # Save results
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with open(output_file, 'w') as f:
        json.dump(results_data, f, indent=2)

    print(f"\n{'='*70}")
    print(f"Results saved to: {output_file}")
    print(f"Total predictions: {results_data['total_predictions']}")
    print(f"\nPredictions by class:")
    for cls_name, count in sorted(results_data['predictions_by_class'].items(), key=lambda x: x[1], reverse=True):
        print(f"  {cls_name}: {count}")
    print(f"{'='*70}\n")

    return results_data


def main():
    parser = argparse.ArgumentParser(description='Run inference on unseen test images')
    parser.add_argument('--weights', type=Path, required=True,
                        help='Path to model weights')
    parser.add_argument('--image-list', type=Path, required=True,
                        help='Path to file with list of images')
    parser.add_argument('--output', type=Path, required=True,
                        help='Output JSON file')
    parser.add_argument('--conf', type=float, default=0.25,
                        help='Confidence threshold')

    args = parser.parse_args()

    run_inference(args.weights, args.image_list, args.output, args.conf)


if __name__ == '__main__':
    main()
