"""Human-grounded local visual triage; never a grade or defect verdict.

The frozen DINOv3 backbone embeds the exact candidate region and a wider
context crop. A calibrated linear head can defer only supported family/view
cells. Missing, malformed, or unvalidated artifacts always return uncertain.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
from PIL import Image


TRIAGE_HEAD_SCHEMA = "visual_triage_head.v1"
HIGH_IMPACT_FAMILIES = frozenset({
    "water_damage", "staple_issue", "tape", "missing_piece",
    "detached_cover", "staple_detached", "spine_split", "spine_issue",
})


def view_group(view: str) -> str:
    if view in {"front_flat", "back_flat"}:
        return "flat"
    if view in {"front_angled", "back_angled"}:
        return "angled"
    return "centerfold" if view == "centerfold" else "unsupported"


def binomial_miss_upper_95(misses: int, positives: int) -> float:
    """One-sided exact Clopper-Pearson bound; zero samples cannot pass."""
    if positives <= 0 or misses < 0 or misses > positives:
        return 1.0
    if misses == positives:
        return 1.0
    from scipy.stats import beta

    return float(beta.ppf(0.95, misses + 1, positives - misses))


def triage_decision(
    artifact: Mapping[str, Any] | None, *, family: str, view: str,
    features: Sequence[float] | None, shadow: bool = False,
) -> dict[str, Any]:
    """Return defer/uncertain/forward with a versioned, auditable reason."""
    base = {"action": "uncertain", "reason": "model_unavailable", "policy": TRIAGE_HEAD_SCHEMA}
    if not artifact or artifact.get("schema_version") != TRIAGE_HEAD_SCHEMA:
        return base
    cell = (artifact.get("cells") or {}).get(f"{family}/{view}")
    if not isinstance(cell, dict) or not (cell.get("promoted") or (shadow and cell.get("validated"))):
        return {**base, "reason": "unsupported_family_view"}
    if features is None:
        return {**base, "reason": "embedding_unavailable"}
    try:
        vector = np.asarray(features, dtype=np.float64)
        center = np.asarray(cell["feature_mean"], dtype=np.float64)
        scale = np.asarray(cell["feature_scale"], dtype=np.float64)
        weights = np.asarray(cell["weights"], dtype=np.float64)
        if not (vector.ndim == center.ndim == scale.ndim == weights.ndim == 1):
            raise ValueError("invalid vector dimensions")
        if not (len(vector) == len(center) == len(scale) == len(weights)):
            raise ValueError("feature length mismatch")
        if not all(np.isfinite(array).all() for array in (vector, center, scale, weights)):
            raise ValueError("nonfinite model input")
        if np.any(scale <= 0):
            raise ValueError("invalid feature scale")
        logit = float(np.dot((vector - center) / scale, weights) + float(cell["intercept"]))
        probability = 1.0 / (1.0 + math.exp(-max(-80.0, min(80.0, logit))))
        threshold = float(cell["defer_below_probability"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return {**base, "reason": "invalid_model_artifact"}
    if not 0.0 <= threshold <= 1.0:
        return {**base, "reason": "invalid_model_artifact"}
    if probability < threshold:
        return {"action": "proposed_defer" if shadow else "defer",
                "reason": "validated_local_artifact",
                "policy": TRIAGE_HEAD_SCHEMA, "positive_probability": probability}
    return {"action": "forward", "reason": "local_model_not_clean",
            "policy": TRIAGE_HEAD_SCHEMA, "positive_probability": probability}


def load_validated_head(path: str | Path) -> dict[str, Any] | None:
    """Reject malformed or non-promoted manifests before inference."""
    try:
        artifact = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(artifact, dict) or artifact.get("schema_version") != TRIAGE_HEAD_SCHEMA:
        return None
    if not isinstance(artifact.get("cells"), dict):
        return None
    if any(cell.get("promoted") for cell in artifact["cells"].values()
           if isinstance(cell, dict)) and not artifact.get("backbone_revision"):
        return None
    for cell in artifact["cells"].values():
        if not isinstance(cell, dict):
            return None
        if cell.get("promoted"):
            try:
                valid = bool(cell.get("human_holdout_sha256")) and (
                    float(cell.get("miss_upper_95", 1.0)) <= 0.01
                    and int(cell.get("severe_or_high_impact_misses", 1)) == 0
                    and len(str(cell.get("canary_report_sha256") or "")) == 64
                    and float(cell.get("canary_p90_seconds", 1200)) < 1200
                    and float(cell.get("canary_miss_upper_95", 1.0)) <= 0.01
                )
            except (TypeError, ValueError):
                return None
            if not valid:
                return None
    return artifact


class DINORegionEncoder:
    """Batch ROI+context embeddings using the existing DINOv3 model ID."""

    def __init__(self, model_id: str = "facebook/dinov3-vits16-pretrain-lvd1689m") -> None:
        self.model_id = model_id
        self.revision: str | None = None
        self._model: Any = None
        self._device: Any = None

    def _load(self) -> tuple[Any, Any]:
        if self._model is None:
            import torch
            from transformers import AutoModel

            if torch.cuda.is_available():
                self._device = torch.device("cuda")
            elif getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
                self._device = torch.device("mps")
            else:
                self._device = torch.device("cpu")
            self._model = AutoModel.from_pretrained(
                self.model_id, local_files_only=True
            ).to(self._device).eval()
            self.revision = getattr(self._model.config, "_commit_hash", None)
        return self._model, self._device

    @staticmethod
    def _crop(image: Image.Image, box: Sequence[float], expansion: float) -> Image.Image:
        x1, y1, x2, y2 = (float(value) for value in box)
        cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
        width, height = (x2 - x1) * expansion, (y2 - y1) * expansion
        side = max(width, height, 32.0)
        rect = (max(0, int(cx - side / 2)), max(0, int(cy - side / 2)),
                min(image.width, int(cx + side / 2)), min(image.height, int(cy + side / 2)))
        return image.crop(rect).resize((224, 224), Image.Resampling.BICUBIC)

    def encode(
        self, image: Image.Image, groups: Sequence[Mapping[str, Any]], *, batch_size: int = 32,
    ) -> dict[str, list[float]]:
        import torch

        model, device = self._load()
        mean = torch.tensor((0.485, 0.456, 0.406), dtype=torch.float32).view(3, 1, 1)
        std = torch.tensor((0.229, 0.224, 0.225), dtype=torch.float32).view(3, 1, 1)
        if batch_size < 2:
            raise ValueError("batch_size must fit both ROI and context")
        result = {}
        groups_per_batch = max(1, batch_size // 2)
        for offset in range(0, len(groups), groups_per_batch):
            segment = groups[offset:offset + groups_per_batch]
            prepared = []
            for group in segment:
                box = group["union_bbox_xyxy"]
                for expansion in (1.25, 3.0):
                    crop = self._crop(image, box, expansion)
                    tensor = torch.from_numpy(
                        np.asarray(crop.convert("RGB"), dtype=np.float32).copy() / 255
                    ).permute(2, 0, 1)
                    prepared.append((tensor - mean) / std)
            batch = torch.stack(prepared).to(device)
            with torch.inference_mode():
                output = model(pixel_values=batch).last_hidden_state[:, 0].float().cpu().numpy()
            for index, group in enumerate(segment):
                result[str(group["group_id"])] = np.concatenate(output[2 * index:2 * index + 2]).tolist()
        return result
