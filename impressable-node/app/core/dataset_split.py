"""Reusable dataset splitting helpers for annotations."""

from __future__ import annotations

import random
from collections import defaultdict
from typing import Dict, Iterable, List

from app.core.annotation_schema import AnnotationEntry

DEFAULT_SPLITS: Dict[str, float] = {"train": 0.7, "val": 0.2, "test": 0.1}


def validate_splits(splits: Dict[str, float]) -> Dict[str, float]:
    total = sum(splits.values())
    if not 0.99 <= total <= 1.01:
        raise ValueError(f"Split ratios must sum to 1.0, got {total}")
    if any(value <= 0 for value in splits.values()):
        raise ValueError("Split ratios must be positive")
    return splits


def group_entries(
    entries: Iterable[AnnotationEntry],
) -> Dict[str, List[AnnotationEntry]]:
    groups: Dict[str, List[AnnotationEntry]] = defaultdict(list)
    for entry in entries:
        key = entry.source_image or entry.filename
        groups[key].append(entry)
    return groups


def assign_splits(
    groups: Dict[str, List[AnnotationEntry]],
    splits: Dict[str, float],
    seed: int,
) -> Dict[str, List[AnnotationEntry]]:
    keys = list(groups.keys())
    rng = random.Random(seed)
    rng.shuffle(keys)

    split_names = list(splits.keys())
    cumulative = {name: 0.0 for name in split_names}
    total_keys = max(1, len(keys))
    pointer = 0

    assignments: Dict[str, List[AnnotationEntry]] = {name: [] for name in split_names}
    for key in keys:
        split_name = split_names[pointer]
        assignments[split_name].extend(groups[key])
        cumulative[split_name] += 1 / total_keys
        if (
            pointer < len(split_names) - 1
            and cumulative[split_name] >= splits[split_name]
        ):
            pointer += 1
    return assignments


def ensure_no_leakage(assignments: Dict[str, List[AnnotationEntry]]) -> None:
    seen: Dict[str, str] = {}
    for split, entries in assignments.items():
        for entry in entries:
            key = entry.source_image or entry.filename
            if key in seen and seen[key] != split:
                raise ValueError(f"Leakage detected for {key}: {seen[key]} vs {split}")
            seen[key] = split
