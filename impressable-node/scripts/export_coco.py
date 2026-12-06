
"""Export annotations to COCO format."""
import json
import logging
import sys
from pathlib import Path
from typing import Dict, List, Any

project_root = Path(__file__).resolve().parents[1]
sys.path.append(str(project_root))

from app.core.annotation_store import read_entries

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

def export_coco(output_path: Path):
    entries = read_entries()
    logger.info(f"Loaded {len(entries)} annotation entries.")

    categories_map: Dict[str, int] = {}
    next_category_id = 1
    
    images: List[Dict[str, Any]] = []
    annotations: List[Dict[str, Any]] = []
    
    # Map from (comic_id, view) to image_id
    image_lookup: Dict[str, int] = {}
    next_image_id = 1
    next_annotation_id = 1

    for entry in entries:
        # Identify Image
        # Use filename as unique key relative to comic? 
        # Actually comic_id + view is safer or just use the entry.filename if unique.
        # Let's use (comic_id, view) as the key for the "Image" object in COCO.
        image_key = f"{entry.comic_id}::{entry.view}"
        
        if image_key not in image_lookup:
            img_id = next_image_id
            image_lookup[image_key] = img_id
            next_image_id += 1
            
            # Try to get dims from EXIF or assume default for now
            width = 0
            height = 0
            if "Image Width" in entry.exif:
                 # EXIF usually has "Image Width": "123" or int
                 # Need to implement robust parsing if strictly required. 
                 # For placeholder, 0 is allowed in some COCO parsers but risky.
                 pass
            
            images.append({
                "id": img_id,
                "file_name": entry.filename,  # This might need to be full relative path?
                "width": width, 
                "height": height,
                "comic_id": entry.comic_id,
                "view": entry.view
            })
        else:
            img_id = image_lookup[image_key]

        # Process Defects
        for defect_type in entry.defect_types:
            if not defect_type: continue
            
            if defect_type not in categories_map:
                categories_map[defect_type] = next_category_id
                next_category_id += 1
            
            cat_id = categories_map[defect_type]
            
            # BBox conversion
            # COCO: [x, y, w, h]
            # Entry: x_min, y_min, x_max, y_max
            bbox_coco = []
            area = 0.0
            if entry.bbox:
                w = entry.bbox.x_max - entry.bbox.x_min
                h = entry.bbox.y_max - entry.bbox.y_min
                bbox_coco = [entry.bbox.x_min, entry.bbox.y_min, w, h]
                area = w * h
            
            annotations.append({
                "id": next_annotation_id,
                "image_id": img_id,
                "category_id": cat_id,
                "bbox": bbox_coco,
                "area": area,
                "iscrowd": 0,
                # Store severity etc in extra fields? Standard COCO doesn't support, but useful for debug
                "attributes": {
                    "severity": entry.severity,
                    "notes": entry.notes
                }
            })
            next_annotation_id += 1

    # Build Categories List
    categories = [{"id": v, "name": k, "supercategory": "defect"} for k, v in categories_map.items()]
    
    coco_output = {
        "info": {
            "description": "Comic Grader Defects",
            "version": "1.0",
        },
        "images": images,
        "annotations": annotations,
        "categories": categories
    }
    
    with output_path.open("w", encoding="utf-8") as fp:
        json.dump(coco_output, fp, indent=2)
    
    logger.info(f"Exported to {output_path}")
    logger.info(f"Stats: {len(images)} images, {len(annotations)} annotations, {len(categories)} categories.")

if __name__ == "__main__":
    out = project_root / "data" / "coco_instances.json"
    export_coco(out)
