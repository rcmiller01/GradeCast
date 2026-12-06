
"""QA script to verify dataset integrity and stats."""
import logging
import sys
from collections import Counter
from pathlib import Path

project_root = Path(__file__).resolve().parents[1]
sys.path.append(str(project_root))

from app.core.annotation_store import read_entries
from app.core.fs_layout import get_comic_root

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger(__name__)

def run_qa():
    entries = read_entries()
    logger.info(f"--- Dataset QA Report ---")
    logger.info(f"Total Annotations: {len(entries)}")
    
    # 1. Class Balance
    defect_counts = Counter()
    for e in entries:
        for dtype in e.defect_types:
            if dtype: defect_counts[dtype] += 1
            
    logger.info("\n[Class Balance]")
    for dtype, count in defect_counts.most_common():
        logger.info(f"  {dtype}: {count}")

    # 2. Integrity Checks
    missing_roi = 0
    missing_bbox = 0
    missing_file = 0
    
    unique_images = list(set((e.comic_id, e.view, e.filename) for e in entries))
    logger.info(f"\n[Integrity Checks]")
    logger.info(f"  Unique Images: {len(unique_images)}")
    
    for e in entries:
        if not e.location_roi:
            missing_roi += 1
        if not e.bbox:
            # Maybe allowed if no defects? entries with empty defect_types
            if e.defect_types:
                missing_bbox += 1
        
        # Check source image existence
        # Construct path: comic_root / baseline / filename
        # Note: filename in entry might be just the name or relative path. 
        # Typically it is "front_cover.jpg".
        # We need to know where it is expected.
        try:
            comic_root = get_comic_root(e.comic_id)
            # Assuming 'baseline' view convention
            # But entry.filename often stores just leaf name "view.jpg".
            # Or logic in grading_service: target_path = get_comic_root/baseline/view.jpg
            expected_path = comic_root / "baseline" / e.filename
            if not expected_path.exists():
                # Try finding it recursively? No, keep it simple.
                missing_file += 1
        except Exception:
            missing_file += 1

    logger.info(f"  Missing ROI (Normalized): {missing_roi}")
    logger.info(f"  Missing BBox (Pixel): {missing_bbox}")
    logger.info(f"  Missing Source Files: {missing_file}")

    if missing_bbox > 0:
        logger.warning("  WARNING: Some entries have defects but no bounding boxes.")

if __name__ == "__main__":
    run_qa()
