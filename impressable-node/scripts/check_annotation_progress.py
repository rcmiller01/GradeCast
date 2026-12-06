#!/usr/bin/env python3
"""
Check progress of GPT-4o SAHI annotation run.

Monitors the output JSON file and log to show:
- Images processed
- Defects found
- Estimated time remaining
- Current cost
"""

import json
import sys
from pathlib import Path
from datetime import datetime, timedelta

PROJECT_ROOT = Path(__file__).resolve().parents[1]

def main():
    # Check JSON output
    json_file = PROJECT_ROOT / "data" / "vlm_annotations_gpt4o_sahi_full.json"
    log_file = PROJECT_ROOT / "data" / "annotation_progress.log"

    if not json_file.exists():
        print("Annotation not started yet (no output file)")
        return

    try:
        with open(json_file) as f:
            data = json.load(f)

        images = data.get("images", [])
        config = data.get("config", {})

        print("="*70)
        print("GPT-4o SAHI Annotation Progress")
        print("="*70)
        print(f"\nConfig:")
        print(f"  Provider: {config.get('provider', 'unknown')}")
        print(f"  Model: {config.get('model', 'unknown')}")
        print(f"  Tile size: {config.get('tile_size', 'unknown')}")
        print(f"  Overlap: {config.get('overlap_ratio', 0)*100:.0f}%")

        print(f"\nProgress:")
        print(f"  Images processed: {len(images)}")

        if images:
            total_defects = sum(img.get("defects_merged", 0) for img in images)
            avg_defects = total_defects / len(images)

            print(f"  Total defects: {total_defects}")
            print(f"  Avg defects/image: {avg_defects:.1f}")

            # Estimate cost (rough: ~$0.025-0.035 per image)
            est_cost_per_image = 0.03
            total_cost = len(images) * est_cost_per_image

            print(f"\nCost Estimate:")
            print(f"  Images @ ~${est_cost_per_image:.3f}/image: ${total_cost:.2f}")

            # Recent images (last 5)
            print(f"\nRecent images:")
            for img in images[-5:]:
                print(f"  - {img.get('image_name')}: {img.get('defects_merged')} defects")

        print()

    except json.JSONDecodeError:
        print("JSON file incomplete (still writing)...")
    except Exception as e:
        print(f"Error reading progress: {e}")

    # Check log file
    if log_file.exists():
        print("\nRecent log output:")
        with open(log_file) as f:
            lines = f.readlines()
            for line in lines[-10:]:
                print(f"  {line.rstrip()}")


if __name__ == "__main__":
    main()
