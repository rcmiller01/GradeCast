"""Config-driven data augmentation helpers."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List

from PIL import Image, ImageEnhance

from app.core.image_preprocess import add_gaussian_noise, apply_vignette


@dataclass
class ColorJitterConfig:
    brightness: float = 0.1
    contrast: float = 0.1
    saturation: float = 0.1


@dataclass
class AugmentationConfig:
    horizontal_flip_prob: float = 0.5
    rotation_deg: float = 10.0
    color_jitter: ColorJitterConfig = field(default_factory=ColorJitterConfig)
    gaussian_noise_sigma: float = 0.01
    vignette_intensity: float = 0.15
    defect_mix_paths: List[str] = field(default_factory=list)


class AugmentationPipeline:
    def __init__(self, config: AugmentationConfig | Dict | None = None):
        if config is None:
            config = AugmentationConfig()
        elif isinstance(config, dict):
            cfg = dict(config)
            color_cfg = cfg.get("color_jitter", {})
            cfg["color_jitter"] = ColorJitterConfig(**color_cfg)
            config = AugmentationConfig(**cfg)
        self.config = config
        self._defect_pool: List[Image.Image] = []
        for path in self.config.defect_mix_paths:
            candidate = Path(path)
            if candidate.exists():
                self._defect_pool.append(Image.open(candidate).convert("RGB"))

    def _maybe_flip(self, image: Image.Image, rng: random.Random) -> Image.Image:
        if rng.random() < self.config.horizontal_flip_prob:
            image = image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        return image

    def _maybe_rotate(self, image: Image.Image, rng: random.Random) -> Image.Image:
        max_deg = self.config.rotation_deg
        if max_deg <= 0:
            return image
        angle = rng.uniform(-max_deg, max_deg)
        return image.rotate(
            angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=(0, 0, 0)
        )

    def _color_jitter(self, image: Image.Image, rng: random.Random) -> Image.Image:
        cfg = self.config.color_jitter
        if cfg.brightness > 0:
            enhancer = ImageEnhance.Brightness(image)
            image = enhancer.enhance(1 + rng.uniform(-cfg.brightness, cfg.brightness))
        if cfg.contrast > 0:
            enhancer = ImageEnhance.Contrast(image)
            image = enhancer.enhance(1 + rng.uniform(-cfg.contrast, cfg.contrast))
        if cfg.saturation > 0:
            enhancer = ImageEnhance.Color(image)
            image = enhancer.enhance(1 + rng.uniform(-cfg.saturation, cfg.saturation))
        return image

    def _defect_mix(self, image: Image.Image, rng: random.Random) -> Image.Image:
        if not self._defect_pool:
            return image
        overlay = rng.choice(self._defect_pool).copy().convert("RGBA")
        overlay = overlay.resize((rng.randint(64, 256), rng.randint(64, 256)))
        x = rng.randint(0, max(0, image.size[0] - overlay.size[0]))
        y = rng.randint(0, max(0, image.size[1] - overlay.size[1]))
        base = image.convert("RGBA")
        base.paste(overlay, (x, y), overlay)
        return base.convert("RGB")

    def augment(self, image: Image.Image, seed: int | None = None) -> Image.Image:
        rng = random.Random(seed)
        augmented = image
        augmented = self._maybe_flip(augmented, rng)
        augmented = self._maybe_rotate(augmented, rng)
        augmented = self._color_jitter(augmented, rng)
        augmented = add_gaussian_noise(
            augmented, sigma=self.config.gaussian_noise_sigma
        )
        augmented = apply_vignette(augmented, intensity=self.config.vignette_intensity)
        augmented = self._defect_mix(augmented, rng)
        return augmented


def load_augmentation_config(path: Path) -> Dict:
    try:
        import yaml  # type: ignore[import-not-found]
    except ImportError as exc:  # noqa: BLE001
        raise RuntimeError("PyYAML is required to load augmentation configs") from exc

    with Path(path).open("r", encoding="utf-8") as fp:
        return yaml.safe_load(fp)


__all__ = ["AugmentationPipeline", "AugmentationConfig", "load_augmentation_config"]
