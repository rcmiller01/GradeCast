"""Filesystem layout utilities for dataset organization."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable, Mapping

DATASET_ROOT_ENV_VAR = "DATASET_ROOT"
DEFAULT_DATASET_DIRNAME = "dataset"
BASELINE_DIRNAME = "baseline"
DEFECTS_DIRNAME = "defects"
METADATA_DIRNAME = "metadata"
DEFAULT_VIEWS: tuple[str, ...] = (
    "front_cover",
    "back_cover",
    "spine",
    "interior",
)


def _default_dataset_root() -> Path:
    return Path(__file__).resolve().parents[2] / DEFAULT_DATASET_DIRNAME


def get_dataset_root(create: bool = True) -> Path:
    """Return the dataset root, honoring DATASET_ROOT env override."""
    override = os.getenv(DATASET_ROOT_ENV_VAR)
    root = Path(override).expanduser() if override else _default_dataset_root()
    if create:
        root.mkdir(parents=True, exist_ok=True)
    return root


def sanitize_identifier(identifier: str) -> str:
    """Loosely slugify identifiers for filesystem safety."""
    slug = "".join(
        char.lower() if char.isalnum() else "_" for char in identifier.strip()
    )
    slug = "_".join(filter(None, slug.split("_")))
    if not slug:
        raise ValueError("Identifier must contain at least one alphanumeric character")
    return slug


def get_comic_root(comic_id: str, create: bool = True) -> Path:
    return get_dataset_root(create=create) / sanitize_identifier(comic_id)


def ensure_comic_layout(
    comic_id: str, views: Iterable[str] | None = None
) -> Mapping[str, Path]:
    """Ensure the base folder structure for a comic exists and return handy paths."""
    root = get_comic_root(comic_id, create=True)
    baseline_dir = root / BASELINE_DIRNAME
    defects_dir = root / DEFECTS_DIRNAME
    metadata_dir = root / METADATA_DIRNAME

    for path in (root, baseline_dir, defects_dir, metadata_dir):
        path.mkdir(parents=True, exist_ok=True)

    view_map: dict[str, Path] = {}
    for view in views or DEFAULT_VIEWS:
        view_slug = sanitize_identifier(view)
        view_map[view] = baseline_dir / f"{view_slug}.jpg"

    return {
        "comic_root": root,
        "baseline_dir": baseline_dir,
        "defects_dir": defects_dir,
        "metadata_dir": metadata_dir,
        "baseline_views": view_map,
    }


def baseline_image_path(comic_id: str, view: str, suffix: str = ".jpg") -> Path:
    view_slug = sanitize_identifier(view)
    return get_comic_root(comic_id) / BASELINE_DIRNAME / f"{view_slug}{suffix}"


def defect_image_path(
    comic_id: str,
    defect_category: str,
    severity: str,
    angle: str,
    suffix: str = ".jpg",
) -> Path:
    category_slug = sanitize_identifier(defect_category)
    severity_slug = sanitize_identifier(severity)
    angle_slug = sanitize_identifier(angle)
    filename = f"{category_slug}__{severity_slug}__{angle_slug}{suffix}"
    return get_comic_root(comic_id) / DEFECTS_DIRNAME / filename


def metadata_file_path(comic_id: str, filename: str = "metadata.json") -> Path:
    return get_comic_root(comic_id) / METADATA_DIRNAME / filename
