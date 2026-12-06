#!/usr/bin/env python3
"""Baseline object-detection trainer for localized defect annotations."""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List
import subprocess
import hashlib

import numpy as np
import torch
from PIL import Image, ImageOps
from torch.cuda import amp
from torch.utils.data import DataLoader, Dataset
from torchvision.ops import box_iou
from torchvision.transforms import functional as F
from torchvision.models.detection import (
    fasterrcnn_resnet50_fpn_v2,
    FasterRCNN_ResNet50_FPN_V2_Weights,
    retinanet_resnet50_fpn_v2,
    RetinaNet_ResNet50_FPN_V2_Weights,
)
from torchvision.models.detection.faster_rcnn import FastRCNNPredictor
from torchvision.models.detection.retinanet import RetinaNetClassificationHead
from tqdm.auto import tqdm

try:  # pycocotools is optional for COCO mAP computation
    from pycocotools.coco import COCO
    from pycocotools.cocoeval import COCOeval
except ImportError:  # pragma: no cover - optional dependency
    COCO = None
    COCOeval = None

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

SEED = 42


def seed_everything(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)


class CocoLikeDataset(Dataset):
    """Minimal COCO-style dataset wrapper backed by plain JSON."""

    def __init__(
        self,
        annotation_path: Path,
        image_root: Path,
        augment: bool = False,
        score_threshold: float = 0.0,
    ) -> None:
        self.annotation_path = annotation_path
        self.image_root = image_root
        self.augment = augment
        payload = json.loads(annotation_path.read_text(encoding="utf-8"))

        categories = sorted(payload.get("categories", []), key=lambda item: item["id"])
        if not categories:
            raise ValueError("COCO JSON must include at least one category")

        self.label_to_name = {idx: cat["name"] for idx, cat in enumerate(categories, start=1)}
        self.id_to_label = {cat["id"]: idx for idx, cat in enumerate(categories, start=1)}
        self.label_to_category_id = {idx: cat["id"] for idx, cat in enumerate(categories, start=1)}
        self.categories = categories

        images = {img["id"]: img for img in payload.get("images", [])}
        if not images:
            raise ValueError("COCO JSON must include images")

        annotations_by_image: Dict[int, List[dict]] = defaultdict(list)
        for annotation in payload.get("annotations", []):
            bbox = annotation.get("bbox")
            if not bbox or len(bbox) < 4 or bbox[2] <= 0 or bbox[3] <= 0:
                continue
            category_id = annotation.get("category_id")
            if category_id not in self.id_to_label:
                continue
            annotations_by_image[annotation["image_id"]].append(annotation)

        self.items: List[dict] = []
        for image_id, meta in images.items():
            info = {
                "id": image_id,
                "file_name": meta["file_name"],
                "width": meta.get("width"),
                "height": meta.get("height"),
                "annotations": annotations_by_image.get(image_id, []),
            }
            self.items.append(info)

        if not self.items:
            raise ValueError("Dataset produced zero usable images")

    def __len__(self) -> int:
        return len(self.items)

    def _horizontal_flip(self, image, boxes):
        width = image.width
        flipped_image = ImageOps.mirror(image)
        if boxes.numel() == 0:
            return flipped_image, boxes
        flipped_boxes = boxes.clone()
        flipped_boxes[:, 0] = width - boxes[:, 2]
        flipped_boxes[:, 2] = width - boxes[:, 0]
        return flipped_image, flipped_boxes

    def __getitem__(self, idx: int):
        record = self.items[idx]
        image_path = (self.image_root / record["file_name"]).resolve()
        image = Image.open(image_path).convert("RGB")

        boxes: List[List[float]] = []
        labels: List[int] = []
        areas: List[float] = []
        iscrowd: List[int] = []

        for annotation in record["annotations"]:
            category_id = annotation.get("category_id")
            label = self.id_to_label.get(category_id)
            if not label:
                continue
            x, y, w, h = annotation["bbox"][:4]
            boxes.append([x, y, x + w, y + h])
            labels.append(label)
            areas.append(annotation.get("area", w * h))
            iscrowd.append(annotation.get("iscrowd", 0))

        boxes_tensor = torch.tensor(boxes, dtype=torch.float32)
        if boxes_tensor.numel() == 0:
            boxes_tensor = boxes_tensor.reshape(0, 4)
        labels_tensor = torch.tensor(labels, dtype=torch.int64)
        area_tensor = torch.tensor(areas, dtype=torch.float32)
        crowd_tensor = torch.tensor(iscrowd, dtype=torch.int64)

        if self.augment and random.random() < 0.5:
            image, boxes_tensor = self._horizontal_flip(image, boxes_tensor)

        image_tensor = F.to_tensor(image)

        target = {
            "boxes": boxes_tensor,
            "labels": labels_tensor,
            "image_id": torch.tensor(record["id"]),
            "area": area_tensor,
            "iscrowd": crowd_tensor,
        }
        return image_tensor, target

    @property
    def class_names(self) -> List[str]:
        return [self.label_to_name[idx] for idx in sorted(self.label_to_name.keys())]


def collate_fn(batch):
    images, targets = zip(*batch)
    return list(images), list(targets)


def build_model(model_name: str, num_classes: int, pretrained: bool = True):
    if model_name == "fasterrcnn_resnet50_fpn_v2":
        weights = FasterRCNN_ResNet50_FPN_V2_Weights.DEFAULT if pretrained else None
        model = fasterrcnn_resnet50_fpn_v2(weights=weights)
        in_features = model.roi_heads.box_predictor.cls_score.in_features
        model.roi_heads.box_predictor = FastRCNNPredictor(in_features, num_classes)
        return model
    if model_name == "retinanet_resnet50_fpn_v2":
        weights = RetinaNet_ResNet50_FPN_V2_Weights.DEFAULT if pretrained else None
        model = retinanet_resnet50_fpn_v2(weights=weights)
        in_features = model.head.classification_head.num_classes * model.head.classification_head.num_anchors
        # RetinaNet head uses conv filters; easiest approach is to rebuild classification head
        num_anchors = model.head.classification_head.num_anchors
        model.head.classification_head = RetinaNetClassificationHead(
            in_channels=model.backbone.out_channels,
            num_classes=num_classes,
            num_anchors=num_anchors,
            prior_prob=0.01,
        )
        return model
    raise ValueError(f"Unsupported model: {model_name}")


def train_one_epoch(model, loader, optimizer, scaler, device, amp_enabled, max_steps: int | None = None):
    model.train()
    total_loss = 0.0
    total_batches = 0
    for batch_idx, (images, targets) in enumerate(tqdm(loader, desc="train", leave=False), start=1):
        images = [img.to(device) for img in images]
        targets = [{k: v.to(device) for k, v in tgt.items()} for tgt in targets]

        optimizer.zero_grad(set_to_none=True)
        with amp.autocast(enabled=amp_enabled):
            loss_dict = model(images, targets)
            loss = sum(loss_dict.values())
        scaler.scale(loss).backward()
        scaler.step(optimizer)
        scaler.update()
        total_loss += float(loss.item())
        total_batches += 1
        if max_steps and batch_idx >= max_steps:
            break
    return total_loss / max(1, total_batches)


def match_detections(pred_boxes, pred_labels, pred_scores, gt_boxes, gt_labels, iou_threshold, score_threshold):
    matches = []
    used = set()
    for idx in torch.argsort(pred_scores, descending=True):
        score = pred_scores[idx]
        if float(score) < score_threshold:
            continue
        box = pred_boxes[idx]
        label = pred_labels[idx]
        ious = box_iou(box.unsqueeze(0), gt_boxes)
        best_iou, best_idx = (ious.squeeze(0).max(dim=0) if gt_boxes.numel() else (torch.tensor(0.0), torch.tensor(-1)))
        if best_idx >= 0 and best_iou >= iou_threshold and gt_labels[best_idx] == label and best_idx.item() not in used:
            matches.append((label.item(), float(best_iou)))
            used.add(best_idx.item())
        else:
            matches.append((label.item(), 0.0))
    return matches, used


def evaluate(
    model,
    loader,
    dataset,
    device,
    iou_threshold=0.5,
    score_threshold=0.3,
    max_images: int | None = None,
    coco_json_path: Path | None = None,
    enable_coco_metrics: bool = False,
):
    class_names = dataset.class_names
    label_to_category_id = dataset.label_to_category_id
    collect_coco = bool(enable_coco_metrics and coco_json_path and COCO and COCOeval)

    model.eval()
    stats: Dict[str, Dict[str, float]] = {
        name: {"tp": 0.0, "fp": 0.0, "fn": 0.0, "iou_sum": 0.0} for name in class_names
    }
    coco_predictions: List[dict] = []
    processed = 0
    stop = False

    with torch.no_grad():
        for images, targets in tqdm(loader, desc="eval", leave=False):
            images = [img.to(device) for img in images]
            outputs = model(images)
            for output, target in zip(outputs, targets):
                processed += 1
                pred_boxes = output["boxes"].cpu()
                pred_labels = output["labels"].cpu()
                pred_scores = output["scores"].cpu()
                gt_boxes = target["boxes"].cpu()
                gt_labels = target["labels"].cpu()

                matches, used = match_detections(
                    pred_boxes,
                    pred_labels,
                    pred_scores,
                    gt_boxes,
                    gt_labels,
                    iou_threshold,
                    score_threshold,
                )

                counted_gt = {idx for idx in used}
                for label_idx, iou in matches:
                    name = class_names[label_idx - 1]
                    if iou >= iou_threshold:
                        stats[name]["tp"] += 1
                        stats[name]["iou_sum"] += iou
                    else:
                        stats[name]["fp"] += 1
                for gt_idx, gt_label in enumerate(gt_labels):
                    if gt_idx not in counted_gt:
                        name = class_names[gt_label.item() - 1]
                        stats[name]["fn"] += 1

                if collect_coco and pred_boxes.numel() > 0:
                    image_id = int(target["image_id"].item()) if target["image_id"].numel() else None
                    if image_id is not None:
                        for box, label, score in zip(pred_boxes, pred_labels, pred_scores):
                            if float(score) < score_threshold:
                                continue
                            x1, y1, x2, y2 = box.tolist()
                            width = max(0.0, x2 - x1)
                            height = max(0.0, y2 - y1)
                            category_id = label_to_category_id.get(int(label.item()))
                            if not category_id:
                                continue
                            coco_predictions.append(
                                {
                                    "image_id": image_id,
                                    "category_id": category_id,
                                    "bbox": [x1, y1, width, height],
                                    "score": float(score.item()),
                                }
                            )

                if max_images and processed >= max_images:
                    stop = True
                    break
            if stop:
                break

    per_class = {}
    macro_precision = 0.0
    macro_recall = 0.0
    macro_f1 = 0.0
    macro_iou = 0.0
    classes_with_samples = 0

    for name, values in stats.items():
        tp = values["tp"]
        fp = values["fp"]
        fn = values["fn"]
        precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
        avg_iou = (values["iou_sum"] / tp) if tp > 0 else 0.0
        per_class[name] = {
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "avg_iou": avg_iou,
            "tp": tp,
            "fp": fp,
            "fn": fn,
        }
        if tp + fn > 0:
            macro_precision += precision
            macro_recall += recall
            macro_f1 += f1
            macro_iou += avg_iou
            classes_with_samples += 1

    divisor = max(1, classes_with_samples)
    metrics: Dict[str, float | Dict[str, dict]] = {
        "macro_precision": macro_precision / divisor,
        "macro_recall": macro_recall / divisor,
        "macro_f1": macro_f1 / divisor,
        "macro_iou": macro_iou / divisor,
        "per_class": per_class,
    }
    if collect_coco and coco_predictions:
        metrics.update(compute_coco_metrics(Path(coco_json_path), coco_predictions))
    return metrics


def compute_coco_metrics(gt_json: Path, predictions: List[dict]) -> Dict[str, float]:
    if not COCO or not COCOeval:
        return {}
    coco_gt = COCO(str(gt_json))
    coco_dt = coco_gt.loadRes(predictions)
    coco_eval = COCOeval(coco_gt, coco_dt, iouType="bbox")
    coco_eval.evaluate()
    coco_eval.accumulate()
    stats = coco_eval.stats
    return {
        "coco_mAP": float(stats[0]),
        "coco_AP50": float(stats[1]),
        "coco_AP75": float(stats[2]),
        "coco_AR10": float(stats[7]),
    }


class MetricsLogger:
    def __init__(self, output_dir: Path) -> None:
        self.metrics_path = output_dir / "metrics_detection.csv"
        if not self.metrics_path.exists():
            header = (
                "epoch,split,loss,macro_precision,macro_recall,macro_f1,macro_iou,"
                "coco_mAP,coco_AP50,coco_AP75,coco_AR10\n"
            )
            self.metrics_path.write_text(header, encoding="utf-8")

    def log(self, epoch: int, split: str, loss: float, metrics: Dict[str, float]) -> None:
        def fmt(key: str) -> float:
            value = metrics.get(key, float("nan"))
            return float(value) if isinstance(value, (int, float)) else float("nan")

        row = (
            f"{epoch},{split},{loss:.5f},{fmt('macro_precision'):.4f},{fmt('macro_recall'):.4f},"
            f"{fmt('macro_f1'):.4f},{fmt('macro_iou'):.4f},{fmt('coco_mAP'):.4f},"
            f"{fmt('coco_AP50'):.4f},{fmt('coco_AP75'):.4f},{fmt('coco_AR10'):.4f}\n"
        )
        with self.metrics_path.open("a", encoding="utf-8") as fp:
            fp.write(row)

    def dump_per_class(self, epoch: int, split: str, per_class: Dict[str, dict], output_dir: Path) -> None:
        if not per_class:
            return
        report_path = output_dir / f"per_class_{split}_epoch{epoch:03d}.json"
        report_path.write_text(json.dumps(per_class, indent=2), encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Train baseline detection model for defects")
    parser.add_argument("--train-json", type=Path, required=True, help="COCO-style JSON for training set")
    parser.add_argument("--val-json", type=Path, required=True, help="COCO-style JSON for validation set")
    parser.add_argument("--image-root", type=Path, default=PROJECT_ROOT / "dataset", help="Root directory for images referenced in JSON")
    parser.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "artifacts" / "detection")
    parser.add_argument("--epochs", type=int, default=10)
    parser.add_argument("--batch-size", type=int, default=2)
    parser.add_argument("--lr", type=float, default=0.0005)
    parser.add_argument("--min-lr", type=float, default=1e-6)
    parser.add_argument("--weight-decay", type=float, default=1e-4)
    parser.add_argument("--model", choices=["fasterrcnn_resnet50_fpn_v2", "retinanet_resnet50_fpn_v2"], default="fasterrcnn_resnet50_fpn_v2")
    parser.add_argument("--num-workers", type=int, default=4)
    parser.add_argument("--amp", action="store_true", help="Enable mixed precision")
    parser.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--score-threshold", type=float, default=0.3, help="Confidence threshold for evaluation metrics")
    parser.add_argument("--iou-threshold", type=float, default=0.5, help="IoU threshold for metric matching")
    parser.add_argument("--max-train-steps", type=int, help="Optional step cap per epoch for quick smoke tests")
    parser.add_argument("--max-val-images", type=int, help="Optional image cap for evaluation")
    parser.add_argument(
        "--coco-metrics",
        dest="coco_metrics",
        action="store_true",
        default=bool(COCO and COCOeval),
        help="Compute official COCO mAP metrics (requires pycocotools)",
    )
    parser.add_argument(
        "--no-coco-metrics",
        dest="coco_metrics",
        action="store_false",
        help="Disable COCO metrics even if pycocotools is installed",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.coco_metrics and not (COCO and COCOeval):
        raise RuntimeError("pycocotools is required for COCO metrics. Install it or pass --no-coco-metrics.")
    seed_everything(args.seed)
    output_dir = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    train_dataset = CocoLikeDataset(args.train_json, args.image_root, augment=True)
    val_dataset = CocoLikeDataset(args.val_json, args.image_root, augment=False)
    class_names = train_dataset.class_names

    train_loader = DataLoader(
        train_dataset,
        batch_size=args.batch_size,
        shuffle=True,
        num_workers=args.num_workers,
        collate_fn=collate_fn,
    )
    val_loader = DataLoader(
        val_dataset,
        batch_size=1,
        shuffle=False,
        num_workers=args.num_workers,
        collate_fn=collate_fn,
    )

    device = torch.device(args.device)
    model = build_model(args.model, num_classes=len(class_names) + 1, pretrained=True)
    model.to(device)

    params = [p for p in model.parameters() if p.requires_grad]
    optimizer = torch.optim.AdamW(params, lr=args.lr, weight_decay=args.weight_decay)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=max(1, args.epochs), eta_min=args.min_lr)
    scaler = amp.GradScaler(enabled=args.amp and device.type == "cuda")

    logger = MetricsLogger(output_dir)
    best_macro_f1 = -math.inf
    best_coco_map = -math.inf
    best_score = -math.inf
    best_score = -math.inf
    
    # Experiment Tracking
    git_hash = "unknown"
    try:
        git_hash = subprocess.check_output(['git', 'rev-parse', '--short', 'HEAD']).decode('ascii').strip()
    except: pass
    
    train_json_hash = "unknown"
    if args.train_json.exists():
        train_json_hash = hashlib.md5(args.train_json.read_bytes()).hexdigest()

    raw_config = vars(args) | {
        "class_names": class_names, 
        "timestamp": datetime.utcnow().isoformat(),
        "git_commit": git_hash,
        "train_json_md5": train_json_hash,
    }
    config = {k: str(v) if isinstance(v, Path) else v for k, v in raw_config.items()}
    (output_dir / "training_config_detection.json").write_text(json.dumps(config, indent=2), encoding="utf-8")

    for epoch in range(1, args.epochs + 1):
        train_loss = train_one_epoch(
            model,
            train_loader,
            optimizer,
            scaler,
            device,
            args.amp and device.type == "cuda",
            max_steps=args.max_train_steps,
        )
        logger.log(epoch, "train", train_loss, {"macro_precision": float("nan"), "macro_recall": float("nan"), "macro_f1": float("nan"), "macro_iou": float("nan")})

        metrics = evaluate(
            model,
            val_loader,
            val_dataset,
            device,
            iou_threshold=args.iou_threshold,
            score_threshold=args.score_threshold,
            max_images=args.max_val_images,
            coco_json_path=args.val_json if args.coco_metrics else None,
            enable_coco_metrics=args.coco_metrics,
        )
        logger.log(epoch, "val", 0.0, metrics)
        logger.dump_per_class(epoch, "val", metrics.get("per_class", {}), output_dir)

        macro_f1 = float(metrics.get("macro_f1", 0.0) or 0.0)
        best_macro_f1 = max(best_macro_f1, macro_f1)
        coco_map = metrics.get("coco_mAP")
        if isinstance(coco_map, (int, float)):
            coco_map_val = float(coco_map)
            best_coco_map = max(best_coco_map, coco_map_val)
            score_for_best = coco_map_val
        else:
            score_for_best = macro_f1

        if score_for_best > best_score:
            best_score = score_for_best
            checkpoint = {
                "epoch": epoch,
                "model_state": model.state_dict(),
                "optimizer_state": optimizer.state_dict(),
                "scheduler_state": scheduler.state_dict(),
                "class_names": class_names,
                "metrics": metrics,
            }
            torch.save(checkpoint, output_dir / "best_detection.pt")
        scheduler.step()

    summary = {
        "best_macro_f1": None if best_macro_f1 == -math.inf else best_macro_f1,
        "best_coco_mAP": None if best_coco_map == -math.inf else best_coco_map,
        "output_dir": str(output_dir),
    }
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
