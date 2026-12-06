#!/usr/bin/env python3
"""
Direct OpenRouter VLM annotation with generous rate limiting.

Bypasses Ollama proxy and calls OpenRouter API directly.
Adds configurable delay between requests to avoid 429 rate limits.

Usage:
    source ../.env && python scripts/annotate_openrouter_direct.py \
        --images_dir data/test_images_normalized \
        --output data/vlm_annotations_openrouter.json \
        --delay 10
"""

import argparse
import asyncio
import base64
import io
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from PIL import Image

# Reuse prompt and parsing from test_vlm_direct
sys.path.insert(0, str(Path(__file__).parent))
from test_vlm_direct import (
    DEFECT_TYPES,
    PROMPT_TEMPLATE,
    normalize_image,
    parse_vlm_response,
    validate_bbox,
)

# --- Configuration ---
DEFAULT_MODEL = "qwen/qwen-2.5-vl-72b-instruct"
DEFAULT_DELAY = 10  # seconds between requests
MAX_RETRIES = 5
RETRY_BASE_DELAY = 15  # base delay for exponential backoff on 429
SAVE_INTERVAL = 5  # save progress every N images

ALL_DEFECT_CLASSES = [
    "corner_crease", "edge_crease", "surface_crease",
    "corner_chip", "edge_chip", "surface_chip",
    "spine_stress", "spine_split", "spine_roll",
    "color_fade", "sun_damage", "water_damage",
    "stain", "dirt", "writing",
    "tear", "hole", "missing_piece", "restoration",
]


async def call_openrouter_vision(
    image_path: Path,
    api_key: str,
    model: str = DEFAULT_MODEL,
) -> Dict[str, Any]:
    """
    Call OpenRouter vision API directly with normalized image.

    Returns dict with 'response', 'scale_factor', 'normalized_size', etc.
    """
    # Normalize image
    normalized_img, orig_width, orig_height, scale = normalize_image(image_path)
    norm_width, norm_height = normalized_img.size

    # Encode to base64 JPEG
    buffer = io.BytesIO()
    normalized_img.save(buffer, format="JPEG", quality=90)
    buffer.seek(0)
    image_b64 = base64.b64encode(buffer.read()).decode("utf-8")

    # Build prompt
    prompt = PROMPT_TEMPLATE.format(
        defect_types=", ".join(DEFECT_TYPES),
        width=norm_width,
        height=norm_height,
    )

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://github.com/comic-grader",
        "X-Title": "Comic Grader Annotation",
    }

    payload = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/jpeg;base64,{image_b64}",
                            "detail": "high",
                        },
                    },
                ],
            }
        ],
        "max_tokens": 2048,
        "temperature": 0.0,
    }

    async with httpx.AsyncClient(timeout=120.0) as client:
        response = await client.post(
            "https://openrouter.ai/api/v1/chat/completions",
            json=payload,
            headers=headers,
        )

        if response.status_code == 429:
            raise httpx.HTTPStatusError(
                "Rate limited (429)",
                request=response.request,
                response=response,
            )

        response.raise_for_status()
        result = response.json()

    text = result["choices"][0]["message"]["content"]
    model_used = result.get("model", model)
    tokens = result.get("usage", {}).get("total_tokens")

    return {
        "response": text,
        "model_used": model_used,
        "tokens_used": tokens,
        "scale_factor": scale,
        "original_size": (orig_width, orig_height),
        "normalized_size": (norm_width, norm_height),
        "normalized_image": normalized_img,
    }


async def annotate_all(
    images_dir: Path,
    output_file: Path,
    api_key: str,
    model: str = DEFAULT_MODEL,
    delay: float = DEFAULT_DELAY,
    resume: bool = True,
):
    print("=" * 70)
    print("OPENROUTER DIRECT VLM ANNOTATION")
    print("=" * 70)
    print(f"Model: {model}")
    print(f"Delay between requests: {delay}s")
    print(f"Output: {output_file}")
    print(f"Resume: {resume}")

    # Find images
    image_files = set()
    for ext in ["*.jpg", "*.jpeg", "*.png", "*.JPEG", "*.JPG", "*.PNG"]:
        image_files.update(images_dir.rglob(ext))
    image_files = sorted(image_files, key=lambda p: p.name)
    print(f"\nFound {len(image_files)} images in {images_dir}")

    if not image_files:
        print("No images found!")
        return

    # Load existing for resume
    processed_images = set()
    coco_dataset = None

    if resume and output_file.exists():
        try:
            with open(output_file, "r") as f:
                coco_dataset = json.load(f)
            processed_images = {img["file_name"] for img in coco_dataset.get("images", [])}
            print(f"[RESUME] {len(processed_images)} images already done")
        except Exception as e:
            print(f"[WARN] Could not load existing: {e}")

    if coco_dataset is None:
        coco_dataset = {
            "info": {
                "description": "Comic Defect Dataset - OpenRouter VLM",
                "version": "1.0",
                "date_created": datetime.now().isoformat(),
                "contributor": f"{model} via OpenRouter",
            },
            "licenses": [],
            "images": [],
            "annotations": [],
            "categories": [
                {"id": i + 1, "name": name}
                for i, name in enumerate(ALL_DEFECT_CLASSES)
            ],
        }

    annotation_id = (
        max((a["id"] for a in coco_dataset["annotations"]), default=0) + 1
    )

    # Filter already done
    to_process = [img for img in image_files if img.name not in processed_images]
    print(f"To process: {len(to_process)} (skipping {len(processed_images)})")

    if not to_process:
        print("All done!")
        return

    successful = 0
    failed = 0
    total_defects = 0
    start_time = time.time()

    for idx, image_path in enumerate(to_process, 1):
        print(f"\n[{idx}/{len(to_process)}] {image_path.name}")

        defects = None
        last_error = None

        for attempt in range(MAX_RETRIES):
            try:
                result = await call_openrouter_vision(image_path, api_key, model)
                response_text = result["response"]
                defects = parse_vlm_response(response_text)

                # Close normalized image
                if result.get("normalized_image"):
                    result["normalized_image"].close()

                if defects is not None:
                    break

            except httpx.HTTPStatusError as e:
                if e.response.status_code == 429:
                    wait = RETRY_BASE_DELAY * (2 ** attempt)
                    print(f"  [429] Rate limited. Waiting {wait}s (attempt {attempt+1}/{MAX_RETRIES})")
                    await asyncio.sleep(wait)
                    last_error = "429 Rate Limited"
                else:
                    last_error = f"HTTP {e.response.status_code}"
                    print(f"  [ERROR] {last_error} (attempt {attempt+1})")
                    await asyncio.sleep(delay)
            except Exception as e:
                last_error = str(e)
                print(f"  [ERROR] {last_error} (attempt {attempt+1})")
                await asyncio.sleep(delay)

        if defects is None:
            print(f"  [FAIL] {last_error}")
            failed += 1
            # Still wait before next request
            await asyncio.sleep(delay)
            continue

        # Get image dimensions
        img = Image.open(image_path)
        width, height = img.size
        img.close()

        norm_size = result.get("normalized_size", (width, height))

        # Add image
        image_id = image_path.stem
        coco_dataset["images"].append({
            "id": image_id,
            "file_name": image_path.name,
            "width": width,
            "height": height,
            "date_captured": datetime.now().isoformat(),
        })

        # Filter and validate defects
        valid_defects = [
            d for d in defects if d.get("defect_type") in ALL_DEFECT_CLASSES
        ]

        if len(valid_defects) < len(defects):
            unknown = [
                d.get("defect_type")
                for d in defects
                if d.get("defect_type") not in ALL_DEFECT_CLASSES
            ]
            print(f"  [WARN] Filtered unknown types: {unknown}")

        print(f"  [OK] {len(valid_defects)} defects")

        for defect in valid_defects:
            defect_type = defect["defect_type"]
            category = next(
                (c for c in coco_dataset["categories"] if c["name"] == defect_type),
                None,
            )
            if not category:
                continue

            bbox = defect.get("bbox", [0, 0, 10, 10])
            bbox = validate_bbox(bbox, norm_size[0], norm_size[1])

            coco_dataset["annotations"].append({
                "id": annotation_id,
                "image_id": image_id,
                "category_id": category["id"],
                "bbox": bbox,
                "area": bbox[2] * bbox[3],
                "segmentation": [],
                "iscrowd": 0,
                "attributes": {
                    "severity": defect.get("severity", 5),
                    "description": defect.get("description", ""),
                    "confidence": 0.7,
                    "source": "vlm-openrouter",
                    "annotator": model,
                },
            })
            annotation_id += 1
            total_defects += 1

        successful += 1

        # Save periodically
        if idx % SAVE_INTERVAL == 0:
            output_file.parent.mkdir(parents=True, exist_ok=True)
            with open(output_file, "w") as f:
                json.dump(coco_dataset, f, indent=2)
            elapsed = time.time() - start_time
            rate = idx / elapsed if elapsed > 0 else 0
            remaining = (len(to_process) - idx) / rate if rate > 0 else 0
            print(f"  [SAVE] {len(coco_dataset['images'])} imgs, {len(coco_dataset['annotations'])} annos, ~{remaining/60:.1f}min left")

        # GENEROUS DELAY between requests to avoid 429
        if idx < len(to_process):
            print(f"  [WAIT] {delay}s before next request...")
            await asyncio.sleep(delay)

    # Final save
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with open(output_file, "w") as f:
        json.dump(coco_dataset, f, indent=2)

    elapsed = time.time() - start_time
    print("\n" + "=" * 70)
    print("ANNOTATION COMPLETE")
    print("=" * 70)
    print(f"Processed: {successful}/{len(to_process)}")
    print(f"Failed: {failed}/{len(to_process)}")
    print(f"Total defects: {total_defects}")
    print(f"Total images in dataset: {len(coco_dataset['images'])}")
    print(f"Total annotations: {len(coco_dataset['annotations'])}")
    print(f"Time: {elapsed/60:.1f} min")
    print(f"Saved to: {output_file}")

    # Defect breakdown
    class_counts = {}
    for anno in coco_dataset["annotations"]:
        cat_id = anno["category_id"]
        cat_name = next(
            c["name"] for c in coco_dataset["categories"] if c["id"] == cat_id
        )
        class_counts[cat_name] = class_counts.get(cat_name, 0) + 1

    if class_counts:
        print("\nDefect breakdown:")
        for dt, count in sorted(class_counts.items(), key=lambda x: -x[1]):
            print(f"  {dt:20s}: {count:3d}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Direct OpenRouter VLM annotation")
    parser.add_argument(
        "--images_dir", type=str, default="data/test_images_normalized",
        help="Directory with images",
    )
    parser.add_argument(
        "--output", type=str, default="data/vlm_annotations_openrouter.json",
        help="Output COCO JSON",
    )
    parser.add_argument(
        "--model", type=str, default=DEFAULT_MODEL,
        help="OpenRouter model ID",
    )
    parser.add_argument(
        "--delay", type=float, default=DEFAULT_DELAY,
        help="Seconds between requests (default: 10)",
    )
    parser.add_argument(
        "--no-resume", action="store_true",
        help="Start fresh",
    )

    args = parser.parse_args()

    api_key = os.getenv("OPENROUTER_API_KEY")
    if not api_key:
        # Try loading from ../.env
        env_file = Path(__file__).resolve().parents[1] / ".env"
        if not env_file.exists():
            env_file = Path(__file__).resolve().parents[2] / ".env"
        if env_file.exists():
            for line in env_file.read_text().splitlines():
                if line.startswith("OPENROUTER_API_KEY="):
                    api_key = line.split("=", 1)[1].strip().strip('"').strip("'")
                    break

    if not api_key:
        print("ERROR: OPENROUTER_API_KEY not found in env or ../.env")
        sys.exit(1)

    print(f"API key: {api_key[:12]}...")

    asyncio.run(
        annotate_all(
            images_dir=Path(args.images_dir),
            output_file=Path(args.output),
            api_key=api_key,
            model=args.model,
            delay=args.delay,
            resume=not args.no_resume,
        )
    )
