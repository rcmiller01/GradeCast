#!/usr/bin/env python3
"""Baseline multi-label classification training script for defect taxonomy."""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Sequence

import numpy as np
import pandas as pd
import torch
from PIL import Image
from sklearn.metrics import precision_recall_fscore_support, roc_auc_score
from torch import nn
from torch.cuda import amp
from torch.utils.data import DataLoader, Dataset, WeightedRandomSampler
from torchvision import transforms
from torchvision.ops import sigmoid_focal_loss
from tqdm.auto import tqdm

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.image_preprocess import IMAGENET_STATS, NormalizationStats  # noqa: E402
from app.core.grading_rules_loader import load_grading_rules  # noqa: E402
from app.models.baseline_classifier import ComicClassifier  # noqa: E402
from app.core.losses import AsymmetricLoss  # noqa: E402
import subprocess
import hashlib

Image.MAX_IMAGE_PIXELS = None

default_train_manifest = lambda version: PROJECT_ROOT / "dataset_manifests" / version / "train.jsonl"
default_val_manifest = lambda version: PROJECT_ROOT / "dataset_manifests" / version / "val.jsonl"

def seed_everything(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)


def load_norm_stats(path: Path | None) -> NormalizationStats:
    if path and path.exists():
        return NormalizationStats.from_json(path)
    stats_path = PROJECT_ROOT / "data" / "preprocess" / "norm_stats.json"
    if stats_path.exists():
        return NormalizationStats.from_json(stats_path)
    return IMAGENET_STATS


def load_class_names(class_list_path: Path | None) -> List[str]:
    if class_list_path and class_list_path.exists():
        with class_list_path.open("r", encoding="utf-8") as fp:
            payload = json.load(fp)
        if isinstance(payload, list):
            return [str(item) for item in payload]
    rules = load_grading_rules()
    return sorted(rules.get("defects", {}).keys())


@dataclass
class ManifestRecord:
    path: Path
    defect_types: List[str]
    view: str
    metadata: Dict[str, object]


class ManifestDataset(Dataset):
    """Dataset that reads JSONL manifests and emits normalized tensors + multi-label targets."""

    def __init__(
        self,
        manifest_path: Path,
        class_names: Sequence[str],
        input_size: int = 768,
        augment: bool = False,
        include_tiles: bool = True,
        include_augmented: bool = True,
        norm_stats: NormalizationStats | None = None,
        toy_limit: int | None = None,
    ) -> None:
        self.manifest_path = manifest_path
        self.class_names = list(class_names)
        self.class_to_index = {name: idx for idx, name in enumerate(self.class_names)}
        self.records = self._load_records(include_tiles, include_augmented)
        if toy_limit:
            self.records = self.records[:toy_limit]
        if not self.records:
            raise ValueError(f"No usable records found in {manifest_path}")
        self.norm_stats = norm_stats or IMAGENET_STATS
        self.input_size = input_size
        self.augment = augment
        self.base_transform = transforms.Compose(
            [
                transforms.Resize((input_size, input_size), interpolation=Image.Resampling.BICUBIC)
                if input_size
                else transforms.Lambda(lambda x: x),
                transforms.ToTensor(),
                transforms.Normalize(mean=self.norm_stats.mean, std=self.norm_stats.std),
            ]
        )
        if augment:
            self.augment_transform = transforms.Compose(
                [
                    transforms.RandomHorizontalFlip(),
                    transforms.RandomVerticalFlip(p=0.2),
                    transforms.ColorJitter(brightness=0.1, contrast=0.1, saturation=0.1, hue=0.02),
                    transforms.RandomRotation(degrees=5),
                ]
            )
        else:
            self.augment_transform = None
        self.targets = torch.stack([self._labels_for(record) for record in self.records])

    def _load_records(self, include_tiles: bool, include_augmented: bool) -> List[ManifestRecord]:
        records: List[ManifestRecord] = []
        with self.manifest_path.open("r", encoding="utf-8") as fp:
            for line in fp:
                payload = json.loads(line)
                rel_path = payload["image_path"]
                path = (PROJECT_ROOT / rel_path).resolve()
                if not path.exists():
                    continue
                if not include_tiles and payload.get("is_tile"):
                    continue
                if not include_augmented and payload.get("is_augmented"):
                    continue
                records.append(
                    ManifestRecord(
                        path=path,
                        defect_types=[str(item) for item in payload.get("defect_types", [])],
                        view=payload.get("view", ""),
                        metadata=payload,
                    )
                )
        return records

    def _labels_for(self, record: ManifestRecord) -> torch.Tensor:
        vector = torch.zeros(len(self.class_names), dtype=torch.float32)
        for defect in record.defect_types:
            idx = self.class_to_index.get(defect)
            if idx is not None:
                vector[idx] = 1.0
        return vector

    def __len__(self) -> int:
        return len(self.records)

    def __getitem__(self, idx: int) -> tuple[torch.Tensor, torch.Tensor]:
        record = self.records[idx]
        image = Image.open(record.path).convert("RGB")
        if self.augment_transform:
            image = self.augment_transform(image)
        tensor = self.base_transform(image)
        return tensor, self.targets[idx]

    def positive_counts(self) -> torch.Tensor:
        return self.targets.sum(dim=0)

    def sample_weights(self, class_weights: torch.Tensor) -> List[float]:
        weights = torch.matmul(self.targets, class_weights)
        return (weights + 1e-3).tolist()

def make_loss_fn(
    loss_type: str,
    pos_weight: torch.Tensor,
    focal_alpha: float,
    focal_gamma: float,
) -> callable:
    pos_weight = pos_weight.clone()

    def loss_fn(logits: torch.Tensor, targets: torch.Tensor) -> torch.Tensor:
        if loss_type == "focal":
            return sigmoid_focal_loss(
                logits,
                targets,
                alpha=focal_alpha,
                gamma=focal_gamma,
                reduction="mean",
            )
        elif loss_type == "asymmetric":
            # Asymmetric Loss usually doesn't need pos_weight as it handles imbalance via gamma_neg/pos
            # But we can pass it if we modified the class to support it. 
            # The current implementation in app/core/losses.py doesn't take pos_weight in __init__ or forward.
            # So we instantiate it here.
            # Note: make_loss_fn returns a callable, but AsymmetricLoss is a Module.
            # We can just return the module instance if we change the signature or wrap it.
            # Let's wrap it.
            criterion = AsymmetricLoss(gamma_neg=4, gamma_pos=1, clip=0.05)
            return criterion(logits, targets)
            
        return nn.functional.binary_cross_entropy_with_logits(logits, targets, pos_weight=pos_weight)

    return loss_fn


def compute_class_weights(dataset: ManifestDataset) -> torch.Tensor:
    positives = dataset.positive_counts()
    total = torch.tensor(len(dataset), dtype=torch.float32)
    negatives = total - positives
    pos_weight = torch.where(positives > 0, negatives / (positives + 1e-6), torch.ones_like(positives))
    return pos_weight


def build_dataloader(
    dataset: ManifestDataset,
    batch_size: int,
    num_workers: int,
    use_weighted_sampler: bool,
    class_weights: torch.Tensor,
) -> DataLoader:
    if use_weighted_sampler:
        sampler = WeightedRandomSampler(dataset.sample_weights(class_weights), num_samples=len(dataset), replacement=True)
        return DataLoader(dataset, batch_size=batch_size, sampler=sampler, num_workers=num_workers, pin_memory=True)
    return DataLoader(dataset, batch_size=batch_size, shuffle=True, num_workers=num_workers, pin_memory=True)


def train_one_epoch(
    model: nn.Module,
    loader: DataLoader,
    loss_fn,
    optimizer: torch.optim.Optimizer,
    scaler: amp.GradScaler,
    device: torch.device,
    use_amp: bool,
    max_steps: int | None = None,
) -> float:
    model.train()
    total_loss = 0.0
    total_samples = 0
    step = 0
    for images, targets in tqdm(loader, desc="train", leave=False):
        images = images.to(device, non_blocking=True)
        targets = targets.to(device, non_blocking=True)
        optimizer.zero_grad(set_to_none=True)
        with amp.autocast(enabled=use_amp):
            logits = model(images)
            loss = loss_fn(logits, targets)
        scaler.scale(loss).backward()
        scaler.step(optimizer)
        scaler.update()
        batch_size = images.size(0)
        total_loss += loss.item() * batch_size
        total_samples += batch_size
        step += 1
        if max_steps and step >= max_steps:
            break
    return total_loss / max(1, total_samples)


def evaluate(
    model: nn.Module,
    loader: DataLoader,
    loss_fn,
    device: torch.device,
    threshold: float = 0.5,
    max_steps: int | None = None,
) -> dict:
    model.eval()
    all_probs: List[np.ndarray] = []
    all_targets: List[np.ndarray] = []
    total_loss = 0.0
    total_samples = 0
    step = 0
    with torch.no_grad():
        for images, targets in tqdm(loader, desc="eval", leave=False):
            images = images.to(device, non_blocking=True)
            targets = targets.to(device, non_blocking=True)
            logits = model(images)
            loss = loss_fn(logits, targets)
            probs = torch.sigmoid(logits)
            batch = images.size(0)
            total_loss += loss.item() * batch
            total_samples += batch
            all_probs.append(probs.cpu().numpy())
            all_targets.append(targets.cpu().numpy())
            step += 1
            if max_steps and step >= max_steps:
                break
    if not all_probs:
        raise RuntimeError("Evaluation produced no outputs")
    probs = np.concatenate(all_probs, axis=0)
    targets = np.concatenate(all_targets, axis=0)
    preds = (probs >= threshold).astype(np.int32)
    precision, recall, f1, support = precision_recall_fscore_support(
        targets,
        preds,
        average=None,
        zero_division=0,
    )
    macro_precision, macro_recall, macro_f1, _ = precision_recall_fscore_support(
        targets,
        preds,
        average="macro",
        zero_division=0,
    )
    try:
        roc_auc = roc_auc_score(targets, probs, average="macro")
    except ValueError:
        roc_auc = math.nan
    per_class = {
        "precision": precision.tolist(),
        "recall": recall.tolist(),
        "f1": f1.tolist(),
        "support": support.tolist(),
    }
    
    # Per-class ROC-AUC
    per_class_auc = []
    for i in range(targets.shape[1]):
        try:
            auc = roc_auc_score(targets[:, i], probs[:, i])
        except ValueError:
            auc = 0.5 # Undefined if only one class present
        per_class_auc.append(auc)
    per_class["roc_auc"] = per_class_auc
    confusion = {
        "tp": (np.logical_and(targets == 1, preds == 1).sum(axis=0)).tolist(),
        "fp": (np.logical_and(targets == 0, preds == 1).sum(axis=0)).tolist(),
        "tn": (np.logical_and(targets == 0, preds == 0).sum(axis=0)).tolist(),
        "fn": (np.logical_and(targets == 1, preds == 0).sum(axis=0)).tolist(),
    }
    return {
        "loss": total_loss / max(1, total_samples),
        "macro_precision": macro_precision,
        "macro_recall": macro_recall,
        "macro_f1": macro_f1,
        "roc_auc": roc_auc,
        "per_class": per_class,
        "confusion": confusion,
    }


class MetricsLogger:
    def __init__(self, output_dir: Path) -> None:
        self.csv_path = output_dir / "metrics.csv"
        if not self.csv_path.exists():
            self.csv_path.write_text("epoch,split,loss,macro_precision,macro_recall,macro_f1,roc_auc\n", encoding="utf-8")

    def log(self, epoch: int, split: str, metrics: dict) -> None:
        row = (
            f"{epoch},{split},{metrics['loss']:.6f},{metrics['macro_precision']:.4f},{metrics['macro_recall']:.4f},"
            f"{metrics['macro_f1']:.4f},{metrics['roc_auc'] if not math.isnan(metrics['roc_auc']) else 'nan'}\n"
        )
        with self.csv_path.open("a", encoding="utf-8") as fp:
            fp.write(row)

    def dump_per_class(self, epoch: int, split: str, class_names: Sequence[str], per_class: dict, output_dir: Path) -> None:
        df = pd.DataFrame(per_class)
        df.insert(0, "class", class_names)
        df.to_csv(output_dir / f"per_class_{split}_epoch{epoch:03d}.csv", index=False)

    def dump_confusion(self, epoch: int, split: str, class_names: Sequence[str], confusion: dict, output_dir: Path) -> None:
        df = pd.DataFrame(confusion)
        df.insert(0, "class", class_names)
        df.to_csv(output_dir / f"confusion_{split}_epoch{epoch:03d}.csv", index=False)


def staged_unfreeze(model: ComicClassifier, epoch: int, freeze_epochs: int) -> None:
    if epoch == freeze_epochs:
        for param in model.encoder.parameters():
            param.requires_grad = True


def freeze_backbone(model: ComicClassifier) -> None:
    for param in model.encoder.parameters():
        param.requires_grad = False


def save_checkpoint(
    output_dir: Path,
    epoch: int,
    model: ComicClassifier,
    optimizer,
    best_metric: float,
    class_names: Sequence[str],
    dropout: float,
) -> Path:
    checkpoint = {
        "epoch": epoch,
        "model_state": model.state_dict(),
        "optimizer_state": optimizer.state_dict(),
        "best_metric": best_metric,
        "class_names": list(class_names),
        "backbone": model.backbone_name,
        "dropout": dropout,
    }
    path = output_dir / f"checkpoint_epoch{epoch:03d}.pt"
    torch.save(checkpoint, path)
    latest = output_dir / "latest.pt"
    torch.save(checkpoint, latest)
    return path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Train baseline multi-label classifier")
    parser.add_argument("--dataset-version", default="v0.1_phase2")
    parser.add_argument("--train-manifest", type=Path)
    parser.add_argument("--val-manifest", type=Path)
    parser.add_argument("--class-list", type=Path, help="Optional JSON file defining defect label order")
    parser.add_argument("--norm-stats", type=Path, help="Path to normalization stats JSON")
    parser.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "artifacts" / "baseline_classifier")
    parser.add_argument("--epochs", type=int, default=5)
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--lr", type=float, default=5e-4)
    parser.add_argument("--min-lr", type=float, default=1e-6)
    parser.add_argument("--weight-decay", type=float, default=1e-4)
    parser.add_argument("--backbone", choices=["resnet50", "efficientnet_b3"], default="resnet50")
    parser.add_argument("--dropout", type=float, default=0.2)
    parser.add_argument("--loss-type", choices=["bce", "focal", "asymmetric"], default="bce")
    parser.add_argument("--focal-alpha", type=float, default=0.35)
    parser.add_argument("--focal-gamma", type=float, default=2.0)
    parser.add_argument("--threshold", type=float, default=0.5)
    parser.add_argument("--num-workers", type=int, default=4)
    parser.add_argument("--input-size", type=int, default=768)
    parser.add_argument("--amp", action="store_true", help="Enable mixed precision")
    parser.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--freeze-backbone-epochs", type=int, default=1)
    parser.add_argument("--use-weighted-sampler", action="store_true")
    parser.add_argument("--max-train-steps", type=int)
    parser.add_argument("--max-eval-steps", type=int)
    parser.add_argument("--toy-limit", type=int, help="Limit number of samples for quick smoke tests")
    parser.add_argument("--include-tiles", action="store_true", help="Keep tiled patches in training data")
    parser.add_argument("--include-augmented", action="store_true", help="Keep augmented variants from manifests")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    seed_everything(args.seed)
    output_dir = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    train_manifest = args.train_manifest or default_train_manifest(args.dataset_version)
    val_manifest = args.val_manifest or default_val_manifest(args.dataset_version)

    norm_stats = load_norm_stats(args.norm_stats)
    class_names = load_class_names(args.class_list)

    train_dataset = ManifestDataset(
        train_manifest,
        class_names,
        input_size=args.input_size,
        augment=True,
        include_tiles=args.include_tiles,
        include_augmented=args.include_augmented,
        norm_stats=norm_stats,
        toy_limit=args.toy_limit,
    )
    val_dataset = ManifestDataset(
        val_manifest,
        class_names,
        input_size=args.input_size,
        augment=False,
        include_tiles=True,
        include_augmented=True,
        norm_stats=norm_stats,
        toy_limit=args.toy_limit,
    )

    class_weights = compute_class_weights(train_dataset)
    train_loader = build_dataloader(
        train_dataset,
        batch_size=args.batch_size,
        num_workers=args.num_workers,
        use_weighted_sampler=args.use_weighted_sampler,
        class_weights=class_weights,
    )
    val_loader = DataLoader(
        val_dataset,
        batch_size=args.batch_size,
        shuffle=False,
        num_workers=args.num_workers,
        pin_memory=True,
    )

    device = torch.device(args.device)
    model = ComicClassifier(args.backbone, num_classes=len(class_names), dropout=args.dropout)
    freeze_backbone(model)
    model.to(device)

    optimizer = torch.optim.AdamW(filter(lambda p: p.requires_grad, model.parameters()), lr=args.lr, weight_decay=args.weight_decay)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=max(1, args.epochs), eta_min=args.min_lr)
    scaler = amp.GradScaler(enabled=args.amp and device.type == "cuda")
    pos_weight = class_weights.to(device)
    loss_fn = make_loss_fn(args.loss_type, pos_weight, args.focal_alpha, args.focal_gamma)

    logger = MetricsLogger(output_dir)
    best_macro_f1 = -math.inf

    
    # Experiment Tracking
    git_hash = "unknown"
    try:
        git_hash = subprocess.check_output(['git', 'rev-parse', '--short', 'HEAD']).decode('ascii').strip()
    except: pass
    
    train_manifest_hash = "unknown"
    if train_manifest.exists():
        train_manifest_hash = hashlib.md5(train_manifest.read_bytes()).hexdigest()

    config_path = output_dir / "training_config.json"
    raw_config = vars(args) | {
        "train_manifest": str(train_manifest),
        "val_manifest": str(val_manifest),
        "norm_stats": norm_stats.to_json(),
        "class_names": class_names,
        "timestamp": datetime.utcnow().isoformat(),
        "git_commit": git_hash,
        "train_manifest_md5": train_manifest_hash,
    }
    config = {k: str(v) if isinstance(v, Path) else v for k, v in raw_config.items()}
    config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")

    for epoch in range(1, args.epochs + 1):
        staged_unfreeze(model, epoch, args.freeze_backbone_epochs)
        train_loss = train_one_epoch(
            model,
            train_loader,
            loss_fn,
            optimizer,
            scaler,
            device,
            use_amp=args.amp and device.type == "cuda",
            max_steps=args.max_train_steps,
        )
        train_metrics = {
            "loss": train_loss,
            "macro_precision": math.nan,
            "macro_recall": math.nan,
            "macro_f1": math.nan,
            "roc_auc": math.nan,
        }
        logger.log(epoch, "train", train_metrics)

        val_metrics = evaluate(
            model,
            val_loader,
            loss_fn,
            device,
            threshold=args.threshold,
            max_steps=args.max_eval_steps,
        )
        logger.log(epoch, "val", val_metrics)
        logger.dump_per_class(epoch, "val", class_names, val_metrics["per_class"], output_dir)
        logger.dump_confusion(epoch, "val", class_names, val_metrics["confusion"], output_dir)

        improved = val_metrics["macro_f1"] > best_macro_f1
        if improved:
            best_macro_f1 = val_metrics["macro_f1"]
            best_path = save_checkpoint(output_dir, epoch, model, optimizer, best_macro_f1, class_names, args.dropout)
            (output_dir / "best_checkpoint.txt").write_text(str(best_path.name), encoding="utf-8")

        scheduler.step()

    class_index_path = output_dir / "class_mapping.json"
    class_index_path.write_text(json.dumps({"class_names": class_names}, indent=2), encoding="utf-8")
    print(json.dumps({"best_macro_f1": best_macro_f1, "output_dir": str(output_dir)}, indent=2))


if __name__ == "__main__":
    main()
