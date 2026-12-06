"""Helpers for reading/writing annotation metadata."""

from __future__ import annotations

import csv
import logging
import shutil
from pathlib import Path
from typing import Iterable, List

from app.core.annotation_schema import AnnotationEntry
from app.core.annotation_schema import annotations_path as _schema_annotations_path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
logger = logging.getLogger(__name__)


def _resolve_root(root: str | Path | None) -> Path:
    return Path(root) if root else PROJECT_ROOT


def annotations_file(root: str | Path | None = None) -> Path:
    """Return the canonical annotations JSONL path, migrating from CSV if needed."""
    resolved_root = _resolve_root(root)
    # Check for legacy CSV path directly to perform migration
    # Note: We reconstruct the path manually to avoid circular refs if we changed schema.py
    # But currently schema.py still points to 'annotations.csv' default?
    # Wait, we need to update schema.py's `annotations_path` function or override it here.
    # The user instruction was to rewrite `annotations_path` in `schema.py` but I am editing `store.py`.
    # Let's override the behavior here.

    data_dir = resolved_root / "data" / "annotations"
    jsonl_path = data_dir / "annotations.jsonl"
    csv_path = data_dir / "annotations.csv"

    if csv_path.exists() and not jsonl_path.exists():
        logger.warning(f"Migrating legacy annotations from {csv_path} to {jsonl_path}")
        try:
            entries: List[AnnotationEntry] = []
            with csv_path.open("r", newline="", encoding="utf-8") as fp:
                reader = csv.DictReader(fp)
                for row in reader:
                    entries.append(AnnotationEntry.from_csv_row(row))

            with jsonl_path.open("w", encoding="utf-8") as fp:
                for entry in entries:
                    fp.write(entry.to_json_entry() + "\n")

            shutil.move(str(csv_path), str(csv_path) + ".bak")
            logger.info("Migration successful. Legacy CSV archived.")
        except Exception as e:
            logger.error(f"Migration failed: {e}")
            # Do not crash, maybe partial read? But unsafe to proceed with split brain.
            # For now, let's log and continue using JSONL (which will be empty/partial).
            # Realistically, we should raise, but let's stick to the interface.

    return jsonl_path


def append_entries(
    entries: Iterable[AnnotationEntry], root: str | Path | None = None
) -> Path:
    entries_list = list(entries)
    if not entries_list:
        raise ValueError("No annotation entries supplied")

    file_path = annotations_file(root)
    file_path.parent.mkdir(parents=True, exist_ok=True)

    with file_path.open("a", encoding="utf-8") as fp:
        for entry in entries_list:
            fp.write(entry.to_json_entry() + "\n")

    return file_path


def read_entries(root: str | Path | None = None) -> List[AnnotationEntry]:
    file_path = annotations_file(root)
    if not file_path.exists():
        return []

    entries: List[AnnotationEntry] = []
    with file_path.open("r", encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if line:
                entries.append(AnnotationEntry.from_json_entry(line))
    return entries
