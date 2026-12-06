#!/usr/bin/env python
"""
End-to-end premium pipeline test with real comic images.

Usage:
    python scripts/test_premium_e2e.py [--image-dir PATH] [--comic COMIC_NAME]

Discovers comics in the image directory that have the premium 4/5-photo set
(cover, back, angled, centerfold), registers them as sessions, and runs the
full premium pipeline. Prints a detailed report per comic.

Requires the FastAPI app's dependencies on sys.path (run from impressable-node/).
"""

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# ── Ensure app is importable ──────────────────────────────────────────
script_dir = Path(__file__).resolve().parent
repo_root = script_dir.parent  # impressable-node/
sys.path.insert(0, str(repo_root))

from PIL import Image

from app.models.premium import ViewSlot
from app.services.premium_pipeline import (
    PremiumPipelineService,
    heuristic_page_quality,
)


# ── Image directory and comic discovery ───────────────────────────────

DEFAULT_IMAGE_DIR = Path(
    r"C:\Users\rober\.gemini\antigravity\scratch\comic_scraper\images"
)

# Mapping of filename keywords → ViewSlot
VIEW_KEYWORDS: Dict[str, ViewSlot] = {
    "cover": ViewSlot.FRONT_FLAT,
    "back": ViewSlot.BACK_FLAT,
    "angle": ViewSlot.FRONT_ANGLED,  # "angle", "angled"
    "center": ViewSlot.CENTERFOLD,   # "center", "centerfold"
}

# Known comic prefixes with their photo sets
KNOWN_COMICS = {
    "flyin jenny 2": {
        "cover": "flyin jenny 2 cover.webp",
        "back": "flyin jenny 2 back.webp",
        "angled": "flyin jenny 2 angled.webp",
        "centerfold": "flyin jenny 2 centerfold.webp",
    },
    "mr district attorney 62": {
        "cover": "mr district attorney 62 cover.webp",
        "back": "mr district attorney 62 back cover.webp",
        "angled": "mr district attorney 62 angled.webp",
        "centerfold": "mr district attorney 62 centerfold.webp",
    },
    "seven seas comics 3": {
        "cover": "seven seas comics 3 cover.webp",
        "back": "seven seas comics 3 back cover.webp",
        "angled": "seven seas comics 3 angle.webp",
        "centerfold": "seven seas comics 3 center.webp",
    },
    "superboy 21": {
        "cover": "superboy 21 cover.webp",
        "back": "superboy 21 back.webp",
        "angled": "superboy 21 top angle.webp",
        "centerfold": "superboy 21 center.webp",
        # Also has: "superboy 21 bottom angle.webp" (back_angled)
    },
}


def discover_comics(image_dir: Path) -> Dict[str, Dict[str, Path]]:
    """Discover comics that have at least cover + back photos.

    Returns: {comic_name: {slot_name: file_path, ...}, ...}
    """
    comics: Dict[str, Dict[str, Path]] = {}

    for comic_name, files in KNOWN_COMICS.items():
        slots: Dict[str, Path] = {}
        all_found = True

        for role, filename in files.items():
            fp = image_dir / filename
            if fp.exists():
                # Map role to ViewSlot
                if role == "cover":
                    slots[ViewSlot.FRONT_FLAT.value] = fp
                elif role == "back":
                    slots[ViewSlot.BACK_FLAT.value] = fp
                elif role == "angled":
                    slots[ViewSlot.FRONT_ANGLED.value] = fp
                elif role == "centerfold":
                    slots[ViewSlot.CENTERFOLD.value] = fp
            else:
                print(f"  WARNING: {filename} not found for {comic_name}")
                if role in ("cover", "back"):
                    all_found = False

        if all_found and len(slots) >= 2:
            comics[comic_name] = slots

    # Also check for superboy 21 back_angled
    sb_bottom = image_dir / "superboy 21 bottom angle.webp"
    if "superboy 21" in comics and sb_bottom.exists():
        comics["superboy 21"][ViewSlot.BACK_ANGLED.value] = sb_bottom

    return comics


def print_separator(char: str = "=", width: int = 72) -> None:
    print(char * width)


def print_header(title: str) -> None:
    print_separator()
    print(f"  {title}")
    print_separator()


async def run_comic_through_pipeline(
    comic_name: str,
    view_files: Dict[str, Path],
    svc: PremiumPipelineService,
) -> dict:
    """Run a single comic through the premium pipeline and return results."""

    # Clean comic_id (no spaces)
    comic_id = comic_name.replace(" ", "_")
    session = svc.get_or_create_session(comic_id)

    print(f"\n  Registering {len(view_files)} views...")
    for view_name, file_path in view_files.items():
        # Convert webp/jpg to JPEG in temp location for pipeline
        img = Image.open(str(file_path))
        img = img.convert("RGB")

        # Read as bytes for upload_view
        import io
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=95)
        file_bytes = buf.getvalue()

        filename = file_path.name
        view_slot = ViewSlot(view_name)

        status = await svc.upload_view(comic_id, view_slot, file_bytes, filename)
        errs = status.validation_errors or []
        ok = "OK" if status.uploaded else f"FAILED: {errs}"
        print(f"    {view_name:15s}  {status.width or 0}x{status.height or 0}  {ok}")

    # Check session readiness
    session_status = svc.get_session_status(comic_id)
    uploaded = [v for v in session_status.views if v.uploaded]
    print(f"  Session: {len(uploaded)}/{len(session_status.views)} views uploaded, "
          f"ready={session_status.ready_to_grade}")

    if not session_status.ready_to_grade:
        print("  ERROR: Session not ready (missing required views)")
        return {"comic": comic_name, "error": "not_ready"}

    # Run pipeline
    print(f"  Running premium pipeline...")
    t0 = time.time()
    result = await svc.run_pipeline(comic_id)
    elapsed = time.time() - t0

    return {
        "comic": comic_name,
        "comic_id": comic_id,
        "elapsed_s": round(elapsed, 2),
        "result": result,
    }


def format_result(data: dict) -> None:
    """Pretty-print pipeline results for a single comic."""
    comic = data["comic"]
    print_header(f"RESULTS: {comic}")

    if "error" in data:
        print(f"  ERROR: {data['error']}")
        return

    result = data["result"]
    elapsed = data["elapsed_s"]

    # ── Grades ────────────────────────────────────────────────
    print(f"\n  Grade:           {result.current_grade}")
    print(f"  Potential Grade: {result.potential_grade}")
    print(f"  Grade Confidence: {result.grade_confidence:.0%}")
    print(f"  Page Quality:    {result.page_quality or 'N/A (no centerfold)'}")
    print(f"  Pipeline Time:   {result.pipeline_ms:.0f}ms ({elapsed:.1f}s wall)")
    print(f"  Views Processed: {result.views_processed}")

    # ── Dimension Scores ──────────────────────────────────────
    if result.dimension_scores:
        print(f"\n  Dimension Scores:")
        for dim, score in result.dimension_scores.items():
            print(f"    {dim:20s}  {score:.1f}")

    # ── Defects ───────────────────────────────────────────────
    active = [d for d in result.defects if not d.is_duplicate]
    dupes = [d for d in result.defects if d.is_duplicate]
    print(f"\n  Defects: {len(active)} active, {len(dupes)} duplicates")

    if active:
        print(f"\n  {'Class':<20s}  {'Severity':<10s}  {'Conf':>5s}  {'View':<15s}  {'Zones'}")
        print(f"  {'-'*20}  {'-'*10}  {'-'*5}  {'-'*15}  {'-'*20}")
        for d in active:
            zones_list = [z.value if hasattr(z, 'value') else str(z)
                          for z in (d.proximity_zones or [])]
            zones = ", ".join(zones_list) if zones_list else "-"
            sources = ""
            if d.consensus_sources:
                sources = f"  [{','.join(d.consensus_sources)}]"
            sev = d.severity.value if hasattr(d.severity, 'value') else str(d.severity)
            print(f"  {d.defect_type:<20s}  {sev:<10s}  "
                  f"{d.confidence:5.2f}  {d.view.value:<15s}  {zones}{sources}")

    # ── Pressing ──────────────────────────────────────────────
    pressing = result.pressing
    if pressing:
        rec = pressing.recommendation
        rec_str = rec.value if hasattr(rec, 'value') else str(rec)
        print(f"\n  Pressing Analysis:")
        print(f"    Recommendation: {rec_str}")
        print(f"    Score:          {pressing.overall_score:.0%}")
        print(f"    Pressable:      {len(pressing.pressable_defects)} defects")
        print(f"    Non-pressable:  {len(pressing.non_pressable_defects)} defects")
        if pressing.estimated_grade_improvement:
            print(f"    Est. Improvement: +{pressing.estimated_grade_improvement:.1f}")
        if pressing.notes:
            for note in pressing.notes:
                print(f"    Note: {note}")

    # ── VLM Assessment ────────────────────────────────────────
    vlm = result.vlm_assessment
    if vlm:
        print(f"\n  VLM Assessment:")
        print(f"    Impression:    {vlm.overall_impression}")
        print(f"    Grade Mod:     {vlm.grade_modifier:+.1f}")
        print(f"    Confidence:    {vlm.grade_confidence:.0%}")
        if vlm.missed_defects:
            print(f"    Missed:        {', '.join(vlm.missed_defects)}")
    else:
        print(f"\n  VLM Assessment: Not available")

    # ── Bouncer Health ────────────────────────────────────────
    bh = result.bouncer_health
    if bh:
        print(f"\n  Bouncer Health:")
        print(f"    M2F selected/kept/rejected: "
              f"{bh.m2f_selected}/{bh.m2f_kept}/{bh.m2f_rejected}")
        print(f"    Critical overrides: {bh.critical_overrides}")
        print(f"    Passthrough: {bh.passthrough_count}")

    # ── Evidence Bundle ───────────────────────────────────────
    if result.evidence_bundle_path:
        print(f"\n  Evidence bundle: {result.evidence_bundle_path}")

    print()


async def run_heuristic_only(
    comic_name: str,
    centerfold_path: Path,
) -> None:
    """Quick heuristic page quality check (no pipeline, just the image)."""
    img = Image.open(str(centerfold_path)).convert("RGB")
    pq = heuristic_page_quality(img)
    w, h = img.size
    print(f"    Heuristic page quality for {comic_name}: {pq}  ({w}x{h})")


async def main():
    parser = argparse.ArgumentParser(
        description="End-to-end premium pipeline test with real comic images"
    )
    parser.add_argument(
        "--image-dir",
        type=Path,
        default=DEFAULT_IMAGE_DIR,
        help="Directory containing comic images",
    )
    parser.add_argument(
        "--comic",
        type=str,
        default=None,
        help="Run only this comic (by name prefix, e.g., 'superboy')",
    )
    parser.add_argument(
        "--heuristic-only",
        action="store_true",
        help="Only run heuristic page quality (skip full pipeline)",
    )
    args = parser.parse_args()

    image_dir = args.image_dir
    if not image_dir.exists():
        print(f"ERROR: Image directory not found: {image_dir}")
        sys.exit(1)

    print_header("PREMIUM PIPELINE E2E TEST")
    print(f"  Image directory: {image_dir}")

    # Discover comics
    comics = discover_comics(image_dir)
    print(f"  Found {len(comics)} comics with premium photo sets:\n")
    for name, views in comics.items():
        slots = ", ".join(views.keys())
        print(f"    {name}: {slots}")

    # Filter by --comic flag
    if args.comic:
        filtered = {
            k: v for k, v in comics.items()
            if args.comic.lower() in k.lower()
        }
        if not filtered:
            print(f"\nERROR: No comics matching '{args.comic}'")
            sys.exit(1)
        comics = filtered
        print(f"\n  Filtered to {len(comics)} comic(s)")

    # ── Heuristic-only mode ───────────────────────────────────
    if args.heuristic_only:
        print(f"\n  Running heuristic page quality only...\n")
        for name, views in comics.items():
            cf_slot = ViewSlot.CENTERFOLD.value
            if cf_slot in views:
                await run_heuristic_only(name, views[cf_slot])
            else:
                print(f"    {name}: no centerfold image")
        return

    # ── Full pipeline ─────────────────────────────────────────
    svc = PremiumPipelineService()
    results = []

    for name, views in comics.items():
        print_header(f"PROCESSING: {name}")
        try:
            data = await run_comic_through_pipeline(name, views, svc)
            results.append(data)
        except Exception as e:
            print(f"  PIPELINE ERROR: {e}")
            import traceback
            traceback.print_exc()
            results.append({"comic": name, "error": str(e)})

    # ── Print all results ─────────────────────────────────────
    print("\n")
    print_header("SUMMARY")
    for data in results:
        format_result(data)

    # ── Summary table ─────────────────────────────────────────
    print_header("GRADE SUMMARY TABLE")
    print(f"  {'Comic':<30s}  {'Grade':>6s}  {'Potential':>9s}  {'Page Q':>10s}  "
          f"{'Defects':>7s}  {'Time':>7s}")
    print(f"  {'-'*30}  {'-'*6}  {'-'*9}  {'-'*10}  {'-'*7}  {'-'*7}")

    for data in results:
        if "error" in data:
            print(f"  {data['comic']:<30s}  {'ERROR':>6s}")
            continue
        r = data["result"]
        active = len([d for d in r.defects if not d.is_duplicate])
        pq = r.page_quality or "N/A"
        print(f"  {data['comic']:<30s}  {r.current_grade:>6s}  "
              f"{r.potential_grade:>9s}  {pq:>10s}  {active:>7d}  "
              f"{data['elapsed_s']:>6.1f}s")

    # ── Save JSON results ─────────────────────────────────────
    output_path = repo_root / "output" / "premium_e2e_results.json"
    output_path.parent.mkdir(exist_ok=True)

    json_results = []
    for data in results:
        if "error" in data:
            json_results.append({"comic": data["comic"], "error": data["error"]})
        else:
            r = data["result"]
            json_results.append({
                "comic": data["comic"],
                "comic_id": data["comic_id"],
                "elapsed_s": data["elapsed_s"],
                "current_grade": r.current_grade,
                "potential_grade": r.potential_grade,
                "grade_confidence": r.grade_confidence,
                "page_quality": r.page_quality,
                "views_processed": r.views_processed,
                "defect_count": len([d for d in r.defects if not d.is_duplicate]),
                "defects": [
                    {
                        "class": d.defect_type,
                        "severity": d.severity.value if hasattr(d.severity, 'value') else str(d.severity),
                        "confidence": d.confidence,
                        "view": d.view.value,
                        "zones": [z.value if hasattr(z, 'value') else str(z)
                                  for z in (d.proximity_zones or [])],
                        "consensus_sources": d.consensus_sources,
                    }
                    for d in r.defects if not d.is_duplicate
                ],
                "pressing": {
                    "recommendation": (r.pressing.recommendation.value
                                       if hasattr(r.pressing.recommendation, 'value')
                                       else str(r.pressing.recommendation)),
                    "overall_score": r.pressing.overall_score,
                    "pressable_count": len(r.pressing.pressable_defects),
                    "non_pressable_count": len(r.pressing.non_pressable_defects),
                } if r.pressing else None,
                "vlm_assessment": {
                    "impression": r.vlm_assessment.overall_impression,
                    "grade_modifier": r.vlm_assessment.grade_modifier,
                    "missed_defects": r.vlm_assessment.missed_defects,
                } if r.vlm_assessment else None,
            })

    with open(output_path, "w") as f:
        json.dump(json_results, f, indent=2)
    print(f"\n  Results saved to: {output_path}")
    print()


if __name__ == "__main__":
    asyncio.run(main())
