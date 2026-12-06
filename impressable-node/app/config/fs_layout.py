import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATASET_ROOT = Path(os.getenv("DATASET_ROOT", PROJECT_ROOT / "dataset"))


def get_comic_folder(comic_id: str) -> Path:
    """Returns the base folder for a specific comic."""
    return DATASET_ROOT / "comics" / comic_id


def get_baseline_folder(comic_id: str) -> Path:
    """Returns the baseline images folder for a specific comic."""
    return get_comic_folder(comic_id) / "baseline"


def get_defects_folder(comic_id: str) -> Path:
    """Returns the defect images folder for a specific comic."""
    return get_comic_folder(comic_id) / "defects"


def ensure_comic_layout(comic_id: str) -> Path:
    """
    Ensure the following structure exists:

        dataset/comics/<comic_id>/
          ├── baseline/
          └── defects/

    Returns the base comic folder path.
    """
    base_folder = get_comic_folder(comic_id)
    baseline_folder = get_baseline_folder(comic_id)
    defects_folder = get_defects_folder(comic_id)

    base_folder.mkdir(parents=True, exist_ok=True)
    baseline_folder.mkdir(exist_ok=True)
    defects_folder.mkdir(exist_ok=True)

    return base_folder
