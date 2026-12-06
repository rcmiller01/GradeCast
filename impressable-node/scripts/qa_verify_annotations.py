#!/usr/bin/env python3
"""Sample recent annotations for manual QA verification."""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
from pathlib import Path
from typing import List

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.annotation_store import read_entries


def filter_entries(entries, comic_id: str | None) -> List:
    if comic_id:
        return [entry for entry in entries if entry.comic_id == comic_id]
    return list(entries)

def sample_entries(entries, ratio: float, limit: int | None) -> List:
    if not entries:
        return []
    count = math.ceil(len(entries) * ratio)
    if limit:
        count = min(count, limit)
    count = max(1, min(count, len(entries)))
    return random.sample(entries, count)

def main() -> None:
    parser = argparse.ArgumentParser(description="Randomly sample annotations for QA checks")
    parser.add_argument("--comic-id", help="Only sample annotations for a specific comic ID")
    parser.add_argument("--sample-ratio", type=float, default=0.1, help="Fraction of entries to sample (0-1]")
    parser.add_argument("--limit", type=int, help="Max number of samples to return")
    parser.add_argument("--seed", type=int, help="Random seed for reproducibility")
    parser.add_argument("--json-output", help="Optional path to write sampled entries as JSON")
    args = parser.parse_args()

    if args.sample_ratio <= 0 or args.sample_ratio > 1:
        raise ValueError("sample-ratio must be within (0, 1]")

    if args.seed is not None:
        random.seed(args.seed)

    entries = read_entries(PROJECT_ROOT)
    filtered = filter_entries(entries, args.comic_id)
    filtered.sort(key=lambda entry: entry.created_at, reverse=True)

    samples = sample_entries(filtered, args.sample_ratio, args.limit)

    print(f"Total annotations: {len(entries)}")
    print(f"Filtered annotations: {len(filtered)}")
    print(f"Samples returned: {len(samples)}\n")

    for entry in samples:
        roi_summary = (
            f"ROI x={entry.location_roi.x:.2f} y={entry.location_roi.y:.2f} "
            f"w={entry.location_roi.width:.2f} h={entry.location_roi.height:.2f}"
            if entry.location_roi
            else "ROI: full image"
        )
        print(
            " - "
            + f"{entry.comic_id} | {entry.view} | defects={entry.defect_types or ['baseline']}"
            + f" | severity={entry.severity or 'n/a'} | {roi_summary}"
            + f" | notes={entry.notes or ''}"
        )

    if args.json_output:
        output_path = Path(args.json_output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("w", encoding="utf-8") as fp:
            json.dump([sample.to_csv_row() for sample in samples], fp, indent=2)
        print(f"\nSaved JSON sample to {output_path}")

if __name__ == "__main__":
    main()
