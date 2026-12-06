#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Diagnostic script to debug Faster R-CNN 0% validation accuracy issue."""
import json
import sys
from pathlib import Path

import torch
from PIL import Image
from torchvision.transforms import functional as F

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from scripts.train_detection import CocoLikeDataset, build_model

def diagnose_model():
    """Run diagnostic checks on the trained model."""

    # Paths
    val_json = PROJECT_ROOT / "data/vlm_annotations_val_filtered.json"
    image_root = PROJECT_ROOT / "data/test_images"
    checkpoint_path = PROJECT_ROOT / "artifacts/detection/best_detection.pt"

    # Check if checkpoint exists
    if not checkpoint_path.exists():
        print(f"[X] No checkpoint found at {checkpoint_path}")
        print("   Model has not been trained yet.")
        return

    print(f"[OK] Found checkpoint at {checkpoint_path}")

    # Load dataset
    print("\n=== Loading validation dataset ===")
    val_dataset = CocoLikeDataset(val_json, image_root, augment=False)
    print(f"[OK] Dataset loaded: {len(val_dataset)} images")
    print(f"[OK] Classes: {val_dataset.class_names}")
    print(f"[OK] Label mapping: {val_dataset.label_to_name}")

    # Load checkpoint
    print("\n=== Loading checkpoint ===")
    checkpoint = torch.load(checkpoint_path, map_location="cpu")
    print(f"[OK] Checkpoint from epoch {checkpoint['epoch']}")
    print(f"[OK] Classes in checkpoint: {checkpoint.get('class_names', 'N/A')}")

    # Build model
    print("\n=== Building model ===")
    num_classes = len(val_dataset.class_names) + 1  # +1 for background
    model = build_model("fasterrcnn_resnet50_fpn_v2", num_classes, pretrained=False)
    model.load_state_dict(checkpoint["model_state"])
    model.eval()
    print(f"[OK] Model loaded with {num_classes} classes (including background)")

    # Test on first 5 images
    print("\n=== Testing predictions on first 5 images ===")
    device = torch.device("cpu")
    model.to(device)

    total_predictions = 0
    total_gt_boxes = 0

    for idx in range(min(5, len(val_dataset))):
        image_tensor, target = val_dataset[idx]
        gt_boxes = target["boxes"]
        gt_labels = target["labels"]

        print(f"\n--- Image {idx+1} (ID: {target['image_id'].item()}) ---")
        print(f"  Ground truth: {len(gt_boxes)} boxes")
        for box, label in zip(gt_boxes, gt_labels):
            class_name = val_dataset.label_to_name[label.item()]
            print(f"    - {class_name}: {box.tolist()}")

        # Run inference
        with torch.no_grad():
            output = model([image_tensor.to(device)])[0]

        pred_boxes = output["boxes"].cpu()
        pred_labels = output["labels"].cpu()
        pred_scores = output["scores"].cpu()

        # Filter by confidence threshold
        conf_threshold = 0.3
        mask = pred_scores >= conf_threshold
        filtered_boxes = pred_boxes[mask]
        filtered_labels = pred_labels[mask]
        filtered_scores = pred_scores[mask]

        print(f"  Predictions (conf ≥ {conf_threshold}): {len(filtered_boxes)} boxes")
        if len(filtered_boxes) > 0:
            for box, label, score in zip(filtered_boxes[:10], filtered_labels[:10], filtered_scores[:10]):
                class_name = val_dataset.label_to_name.get(label.item(), f"Unknown({label.item()})")
                print(f"    - {class_name} ({score:.3f}): {box.tolist()}")
        else:
            # Show all predictions regardless of confidence
            print(f"  All predictions (no threshold): {len(pred_boxes)} boxes")
            for box, label, score in zip(pred_boxes[:5], pred_labels[:5], pred_scores[:5]):
                class_name = val_dataset.label_to_name.get(label.item(), f"Unknown({label.item()})")
                print(f"    - {class_name} ({score:.3f}): {box.tolist()}")

        total_predictions += len(filtered_boxes)
        total_gt_boxes += len(gt_boxes)

    # Summary
    print("\n=== Diagnosis Summary ===")
    print(f"Total ground truth boxes: {total_gt_boxes}")
    print(f"Total predictions (conf ≥ 0.3): {total_predictions}")

    if total_predictions == 0 and total_gt_boxes > 0:
        print("\n[X] ISSUE IDENTIFIED: Model produces no predictions above threshold")
        print("   Possible causes:")
        print("   1. Model not converging during training (check training loss)")
        print("   2. Confidence threshold too high (predictions exist but are low confidence)")
        print("   3. Class imbalance or annotation quality issues")
        print("\n   Recommendation: Check raw prediction scores (shown above)")
    elif total_predictions > 0 and total_gt_boxes > 0:
        print("\n[WARNING]  Model is making predictions, but validation metrics are 0%")
        print("   Possible causes:")
        print("   1. IoU mismatch - predictions don't overlap with ground truth")
        print("   2. Class label mismatch - wrong category predictions")
        print("   3. Coordinate system mismatch (e.g., COCO uses [x, y, w, h] not [x1, y1, x2, y2])")
        print("\n   Recommendation: Manually check if predicted boxes overlap with GT boxes")
    elif total_gt_boxes == 0:
        print("\n[X] ISSUE IDENTIFIED: No ground truth annotations in validation set")
        print("   Recommendation: Check annotation files and dataset splits")
    else:
        print("\n[OK] Both predictions and ground truth exist, need deeper analysis")

    # Additional checks
    print("\n=== Additional Checks ===")

    # Check if images exist
    sample = val_dataset.items[0]
    image_path = image_root / sample["file_name"]
    if image_path.exists():
        print(f"[OK] Sample image exists: {image_path}")
        img = Image.open(image_path)
        print(f"  Image size: {img.size}")
    else:
        print(f"[X] Sample image missing: {image_path}")

    # Check annotation distribution
    print("\n=== Annotation Statistics ===")
    data = json.loads(val_json.read_text())
    anns_by_class = {}
    for ann in data["annotations"]:
        cat_id = ann["category_id"]
        anns_by_class[cat_id] = anns_by_class.get(cat_id, 0) + 1

    for cat in data["categories"]:
        count = anns_by_class.get(cat["id"], 0)
        print(f"  {cat['name']}: {count} annotations")

if __name__ == "__main__":
    diagnose_model()
