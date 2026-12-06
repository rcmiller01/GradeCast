"""Image preprocessing utilities for dataset preparation and inference."""

from __future__ import annotations

import base64
import io
import json
from dataclasses import asdict, dataclass
from math import ceil
from pathlib import Path
from typing import Iterable, Iterator

import numpy as np

# FastAPI is only required for inference helpers; dataset tooling should work without it.
try:
    from fastapi import HTTPException
except ImportError:  # pragma: no cover

    class HTTPException(Exception):
        def __init__(self, status_code: int, detail: str):
            self.status_code = status_code
            self.detail = detail
            super().__init__(detail)


from PIL import Image, ImageChops, ImageEnhance, ImageFilter, ImageOps

Image.MAX_IMAGE_PIXELS = None  # allow large covers


@dataclass
class NormalizationStats:
    """Per-channel normalization parameters."""

    mean: tuple[float, float, float]
    std: tuple[float, float, float]

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)

    @classmethod
    def from_json(cls, payload: str | Path) -> "NormalizationStats":
        if isinstance(payload, (str, Path)) and Path(str(payload)).exists():
            with Path(payload).open("r", encoding="utf-8") as fp:
                data = json.load(fp)
        else:
            data = json.loads(str(payload))
        return cls(mean=tuple(data["mean"]), std=tuple(data["std"]))


IMAGENET_STATS = NormalizationStats(
    mean=(0.485, 0.456, 0.406),
    std=(0.229, 0.224, 0.225),
)


def load_image(path: Path) -> Image.Image:
    return Image.open(path).convert("RGB")


def deskew(image: Image.Image) -> Image.Image:
    # Placeholder hook for future perspective correction. For now, return image.
    return image


def resize_longest_edge(
    image: Image.Image, target: int = 2048, pad_to_square: bool = False
) -> Image.Image:
    width, height = image.size
    longest = max(width, height)
    if longest == target:
        resized = image
    else:
        scale = target / float(longest)
        new_size = (max(1, round(width * scale)), max(1, round(height * scale)))
        resized = image.resize(new_size, Image.Resampling.LANCZOS)

    if pad_to_square and resized.size[0] != resized.size[1]:
        max_edge = max(resized.size)
        padded = Image.new("RGB", (max_edge, max_edge), color=(0, 0, 0))
        offset = ((max_edge - resized.size[0]) // 2, (max_edge - resized.size[1]) // 2)
        padded.paste(resized, offset)
        return padded
    return resized


def normalize_array(
    arr: np.ndarray, stats: NormalizationStats | None = None
) -> np.ndarray:
    stats = stats or IMAGENET_STATS
    mean = np.array(stats.mean, dtype=np.float32)[:, None, None]
    std = np.array(stats.std, dtype=np.float32)[:, None, None]
    return (arr - mean) / std


def image_to_chw_array(image: Image.Image) -> np.ndarray:
    arr = np.asarray(image).astype("float32") / 255.0  # HWC
    arr = np.transpose(arr, (2, 0, 1))
    return arr


def preprocess_file(
    path: Path,
    target_longest_edge: int = 2048,
    pad_to_square: bool = False,
    normalization_stats: NormalizationStats | None = None,
) -> tuple[Image.Image, np.ndarray]:
    image = load_image(path)
    image = deskew(image)
    image = resize_longest_edge(
        image, target=target_longest_edge, pad_to_square=pad_to_square
    )
    tensor = image_to_chw_array(image)
    tensor = normalize_array(tensor, normalization_stats)
    return image, tensor


def compute_channel_stats(
    image_paths: Iterable[Path], sample_every: int = 1
) -> NormalizationStats:
    sums = np.zeros(3, dtype=np.float64)
    sq_sums = np.zeros(3, dtype=np.float64)
    pixel_count = 0

    for idx, path in enumerate(image_paths):
        if idx % sample_every:
            continue
        image = load_image(path)
        arr = image_to_chw_array(image)
        h, w = arr.shape[1:]
        pixels = h * w
        pixel_count += pixels
        sums += arr.reshape(3, -1).sum(axis=1)
        sq_sums += (arr**2).reshape(3, -1).sum(axis=1)

    if pixel_count == 0:
        raise ValueError("No images supplied for normalization stats")

    mean = (sums / pixel_count).astype(float)
    var = (sq_sums / pixel_count) - (mean**2)
    std = np.sqrt(np.maximum(var, 1e-8)).astype(float)
    return NormalizationStats(mean=tuple(mean), std=tuple(std))


def save_normalization_stats(stats: NormalizationStats, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fp:
        fp.write(stats.to_json())
    return path


def tile_image(
    image: Image.Image, tile_size: int, stride: int
) -> Iterator[tuple[Image.Image, dict]]:
    width, height = image.size
    cols = max(1, ceil((width - tile_size) / stride) + 1)
    rows = max(1, ceil((height - tile_size) / stride) + 1)

    for row in range(rows):
        for col in range(cols):
            left = min(col * stride, width - tile_size)
            top = min(row * stride, height - tile_size)
            right = left + tile_size
            bottom = top + tile_size
            tile = image.crop((left, top, right, bottom))
            metadata = {
                "row": row,
                "col": col,
                "x": left / width,
                "y": top / height,
                "width_norm": tile_size / width,
                "height_norm": tile_size / height,
            }
            yield tile, metadata


def apply_vignette(image: Image.Image, intensity: float = 0.15) -> Image.Image:
    if intensity <= 0:
        return image
    width, height = image.size
    vignette = Image.new("L", (width, height), 0)
    gradient = ImageOps.radial_gradient("L")
    gradient = gradient.resize((width, height))
    vignette = ImageChops.multiply(vignette, gradient)  # type: ignore[name-defined]
    mask = ImageEnhance.Brightness(vignette).enhance(intensity)
    return Image.composite(image, Image.new("RGB", image.size, color=0), mask)


def add_gaussian_noise(image: Image.Image, sigma: float = 0.01) -> Image.Image:
    if sigma <= 0:
        return image
    arr = np.asarray(image).astype(np.float32) / 255.0
    noise = np.random.normal(0, sigma, arr.shape).astype(np.float32)
    arr = np.clip(arr + noise, 0, 1)
    noisy = (arr * 255).astype(np.uint8)
    return Image.fromarray(noisy)


def load_and_preprocess_image(image_b64: str, target_size: int = 640) -> np.ndarray:
    """FastAPI helper for inference endpoints (kept for backwards compatibility)."""
    from app.api.dependencies import (  # local import to avoid hard dependency
        get_settings,
    )

    settings = get_settings()

    size_mb = len(image_b64) * 0.75 / 1024 / 1024
    if size_mb > settings.max_image_size_mb:
        raise HTTPException(
            status_code=413,
            detail=f"Image too large ({size_mb:.1f}MB > {settings.max_image_size_mb}MB)",
        )

    header_sep = image_b64.find(",")
    if header_sep != -1:
        header = image_b64[:header_sep]
        if not (
            header.startswith("data:image/jpeg") or header.startswith("data:image/png")
        ):
            raise HTTPException(400, "Only JPEG/PNG data URLs supported")
        image_b64 = image_b64[header_sep + 1 :]

    try:
        img_bytes = base64.b64decode(image_b64)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"Invalid base64 image data: {exc}")

    try:
        image = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"Unable to decode image: {exc}")

    image = resize_longest_edge(image, target=target_size, pad_to_square=True)
    tensor = image_to_chw_array(image)
    tensor = normalize_array(tensor, IMAGENET_STATS)
    return tensor[np.newaxis, ...]


from app.core.roi import RoiRegion, get_roi_slice


def slice_quadrants(
    image_path: Path, output_dir: Path, overlap: float = 0.05
) -> dict[str, Path]:
    """
    Slice image into 4 quadrants (TL, TR, BL, BR) with optional overlap.
    Saves crops to output_dir and returns map of {region_key: path}.
    """
    output_dir.mkdir(parents=True, exist_ok=True)

    image = load_image(image_path)
    w, h = image.size

    paths = {}

    regions = [RoiRegion.TL, RoiRegion.TR, RoiRegion.BL, RoiRegion.BR]

    for region in regions:
        # get_roi_slice returns normalized (x1, y1, x2, y2)
        nx1, ny1, nx2, ny2 = get_roi_slice(region, overlap=overlap)

        box = (int(nx1 * w), int(ny1 * h), int(nx2 * w), int(ny2 * h))

        crop = image.crop(box)

        # Save crop
        filename = f"{image_path.stem}_{region.value}{image_path.suffix}"
        out_path = output_dir / filename
        crop.save(out_path, quality=95)

        paths[region.value] = out_path

    return paths


__all__ = [
    "NormalizationStats",
    "IMAGENET_STATS",
    "compute_channel_stats",
    "deskew",
    "load_image",
    "normalize_array",
    "preprocess_file",
    "resize_longest_edge",
    "save_normalization_stats",
    "tile_image",
    "load_and_preprocess_image",
    "slice_quadrants",
]
