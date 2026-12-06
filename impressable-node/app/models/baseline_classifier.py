"""Reusable baseline classifier module shared by training and inference."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

import torch
from torch import nn
from torchvision import models


def _build_backbone(name: str, pretrained: bool) -> tuple[nn.Module, int]:
    lname = name.lower()
    if lname == "resnet50":
        weights = models.ResNet50_Weights.DEFAULT if pretrained else None
        model = models.resnet50(weights=weights)
        feat_dim = model.fc.in_features
        model.fc = nn.Identity()
        return model, feat_dim
    if lname == "efficientnet_b3":
        weights = models.EfficientNet_B3_Weights.DEFAULT if pretrained else None
        model = models.efficientnet_b3(weights=weights)
        feat_dim = model.classifier[1].in_features
        model.classifier = nn.Identity()
        return model, feat_dim
    raise ValueError(f"Unsupported backbone: {name}")


class ComicClassifier(nn.Module):
    """Pretrained backbone with a lightweight multi-label head."""

    def __init__(
        self,
        backbone: str,
        num_classes: int,
        pretrained: bool = True,
        dropout: float = 0.2,
    ) -> None:
        super().__init__()
        self.backbone_name = backbone
        encoder, feat_dim = _build_backbone(backbone, pretrained)
        self.encoder = encoder
        self.head = nn.Sequential(
            nn.LayerNorm(feat_dim),
            nn.Dropout(dropout),
            nn.Linear(feat_dim, num_classes),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:  # noqa: D401
        features = self.encoder(x)
        if features.ndim == 4:
            features = torch.flatten(features, 1)
        return self.head(features)


def load_classifier_checkpoint(
    checkpoint_path: str | Path,
    device: torch.device | str = "cpu",
    strict: bool = True,
) -> tuple[ComicClassifier, dict]:
    """Load a classifier checkpoint and return the instantiated model plus metadata."""
    checkpoint = torch.load(checkpoint_path, map_location=device)
    class_names: Sequence[str] = checkpoint.get("class_names", [])
    if not class_names:
        raise ValueError("Checkpoint missing class_names metadata")
    model = ComicClassifier(
        backbone=checkpoint.get("backbone", "resnet50"),
        num_classes=len(class_names),
        pretrained=False,
        dropout=checkpoint.get("dropout", 0.2),
    )
    state_dict = checkpoint.get("model_state")
    if state_dict is None:
        raise ValueError("Checkpoint missing model_state")
    model.load_state_dict(state_dict, strict=strict)
    model.to(device)
    model.eval()
    metadata = {
        "class_names": list(class_names),
        "epoch": checkpoint.get("epoch"),
        "best_metric": checkpoint.get("best_metric"),
    }
    return model, metadata


__all__ = ["ComicClassifier", "load_classifier_checkpoint"]
