"""
COCO-format annotation API endpoints for YOLOv8 dataset creation.

These endpoints manage the annotation database for training YOLOv8:
- Upload images to annotation queue
- Get images needing annotation
- Submit/update COCO annotations
- Export complete dataset in COCO format
- VLM pre-fill integration
"""

import asyncio
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from app.core.type_guards import FloatNotBool, IntNotBool

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/coco", tags=["COCO Annotations"])


# ============================================================================
# Pydantic Models
# ============================================================================


class COCOBoundingBox(BaseModel):
    """Bounding box in COCO format: [x, y, width, height]"""

    x: float = Field(..., ge=0, description="Top-left X coordinate (pixels)")
    y: float = Field(..., ge=0, description="Top-left Y coordinate (pixels)")
    width: float = Field(..., gt=0, description="Box width (pixels)")
    height: float = Field(..., gt=0, description="Box height (pixels)")

    def to_list(self) -> List[float]:
        return [self.x, self.y, self.width, self.height]


class COCOAnnotation(BaseModel):
    """Single defect annotation in COCO format"""

    defect_type: str = Field(..., description="Defect type (e.g., corner_crease)")
    bbox: List[FloatNotBool] = Field(
        ..., min_length=4, max_length=4, description="[x, y, width, height]"
    )
    severity: IntNotBool = Field(..., ge=1, le=10, description="Severity score 1-10")
    description: Optional[str] = Field(None, description="Defect description")
    confidence: FloatNotBool = Field(
        1.0,
        ge=0.0,
        le=1.0,
        description="Annotation confidence (1.0 = manual, <1.0 = VLM)",
    )
    source: str = Field("manual", description="Source: manual, vlm, or hybrid")


class ImageAnnotationRequest(BaseModel):
    """Request to save annotations for an image"""

    image_id: str = Field(..., description="Unique image identifier")
    annotations: List[COCOAnnotation] = Field(
        ..., description="List of defect annotations"
    )
    annotator: str = Field("user", description="Annotator identifier")
    notes: Optional[str] = Field(None, description="General notes about this image")


class VLMPreFillRequest(BaseModel):
    """Request VLM pre-fill for an image"""

    image_id: str = Field(..., description="Image identifier")
    ollama_url: Optional[str] = Field(
        "http://localhost:11434", description="Ollama API URL"
    )
    model: Optional[str] = Field("qwen3-vl:235b-cloud", description="VLM model to use")


class COCOImageInfo(BaseModel):
    """Image metadata in COCO format"""

    id: str
    file_name: str
    width: int
    height: int
    date_captured: str
    annotated: bool = False
    annotation_count: int = 0


# ============================================================================
# Utility Functions
# ============================================================================


def get_annotation_dir() -> Path:
    """Get the annotation data directory"""
    base_dir = Path("data/coco_annotations")
    base_dir.mkdir(parents=True, exist_ok=True)
    return base_dir


def get_images_dir() -> Path:
    """Get the images directory for annotation"""
    images_dir = Path("data/coco_annotations/images")
    images_dir.mkdir(parents=True, exist_ok=True)
    return images_dir


def load_coco_dataset() -> Dict[str, Any]:
    """Load existing COCO dataset or create new one"""
    anno_dir = get_annotation_dir()
    coco_file = anno_dir / "annotations.json"

    if coco_file.exists():
        with open(coco_file, "r") as f:
            return json.load(f)

    # Create new COCO dataset
    return {
        "info": {
            "description": "Comic Book Defect Dataset for YOLOv8",
            "version": "1.0",
            "year": datetime.now().year,
            "contributor": "GradeCast Manual Annotation",
            "date_created": datetime.now().isoformat(),
        },
        "licenses": [],
        "images": [],
        "annotations": [],
        "categories": [
            {"id": 1, "name": "corner_crease", "supercategory": "crease"},
            {"id": 2, "name": "edge_crease", "supercategory": "crease"},
            {"id": 3, "name": "surface_crease", "supercategory": "crease"},
            {"id": 4, "name": "corner_chip", "supercategory": "chip"},
            {"id": 5, "name": "edge_chip", "supercategory": "chip"},
            {"id": 6, "name": "surface_chip", "supercategory": "chip"},
            {"id": 7, "name": "spine_stress", "supercategory": "spine"},
            {"id": 8, "name": "spine_issue", "supercategory": "spine"},
            {"id": 9, "name": "spine_roll", "supercategory": "spine"},
            {"id": 10, "name": "color_fade", "supercategory": "color"},
            {"id": 11, "name": "sun_damage", "supercategory": "color"},
            {"id": 12, "name": "water_damage", "supercategory": "color"},
            {"id": 13, "name": "stain", "supercategory": "surface"},
            {"id": 14, "name": "dirt", "supercategory": "surface"},
            {"id": 15, "name": "writing", "supercategory": "surface"},
            {"id": 16, "name": "tear", "supercategory": "structural"},
            {"id": 17, "name": "hole", "supercategory": "structural"},
            {"id": 18, "name": "missing_piece", "supercategory": "structural"},
            {"id": 19, "name": "restoration", "supercategory": "other"},
        ],
    }


def save_coco_dataset(dataset: Dict[str, Any]) -> Path:
    """Save COCO dataset to disk"""
    anno_dir = get_annotation_dir()
    coco_file = anno_dir / "annotations.json"

    with open(coco_file, "w") as f:
        json.dump(dataset, f, indent=2)

    logger.info(
        f"Saved COCO dataset: {len(dataset['images'])} images, {len(dataset['annotations'])} annotations"
    )
    return coco_file


def get_category_id(defect_type: str, categories: List[Dict]) -> Optional[int]:
    """Get category ID for defect type"""
    for cat in categories:
        if cat["name"] == defect_type:
            return cat["id"]
    return None


# ============================================================================
# API Endpoints
# ============================================================================


@router.post("/images/upload", status_code=201)
async def upload_image_for_annotation(
    file: UploadFile = File(...), image_id: Optional[str] = Form(None)
) -> Dict[str, Any]:
    """
    Upload an image to the annotation queue.

    The image is saved to data/coco_annotations/images/ and added to the COCO dataset.
    Returns the image_id for subsequent annotation requests.
    """
    if not file.filename:
        raise HTTPException(status_code=400, detail="No filename provided")

    # Generate image_id if not provided
    if not image_id:
        image_id = (
            Path(file.filename).stem + "_" + datetime.now().strftime("%Y%m%d%H%M%S")
        )

    # Save image
    images_dir = get_images_dir()
    image_path = images_dir / f"{image_id}{Path(file.filename).suffix}"

    with open(image_path, "wb") as f:
        content = await file.read()
        f.write(content)

    # Get image dimensions
    from PIL import Image

    img = Image.open(image_path)
    width, height = img.size

    # Load COCO dataset
    dataset = load_coco_dataset()

    # Check if image already exists
    existing = next((img for img in dataset["images"] if img["id"] == image_id), None)
    if existing:
        raise HTTPException(
            status_code=400, detail=f"Image with ID '{image_id}' already exists"
        )

    # Add image to dataset
    dataset["images"].append(
        {
            "id": image_id,
            "file_name": image_path.name,
            "width": width,
            "height": height,
            "date_captured": datetime.now().isoformat(),
        }
    )

    save_coco_dataset(dataset)

    logger.info(f"Uploaded image: {image_id} ({width}x{height})")

    return {
        "image_id": image_id,
        "filename": image_path.name,
        "width": width,
        "height": height,
        "path": str(image_path),
    }


@router.get("/images")
def list_images(
    annotated: Optional[bool] = None, limit: int = 50, offset: int = 0
) -> Dict[str, Any]:
    """
    List images in the annotation queue.

    Query params:
    - annotated: Filter by annotation status (true/false/null for all)
    - limit: Max results to return
    - offset: Skip first N results
    """
    dataset = load_coco_dataset()

    # Build annotation count map
    anno_counts = {}
    for anno in dataset["annotations"]:
        image_id = anno["image_id"]
        anno_counts[image_id] = anno_counts.get(image_id, 0) + 1

    # Filter and format images
    images = []
    for img in dataset["images"]:
        anno_count = anno_counts.get(img["id"], 0)
        is_annotated = anno_count > 0

        # Apply filter
        if annotated is not None and is_annotated != annotated:
            continue

        images.append(
            {**img, "annotated": is_annotated, "annotation_count": anno_count}
        )

    # Apply pagination
    total = len(images)
    images = images[offset : offset + limit]

    return {"images": images, "total": total, "limit": limit, "offset": offset}


@router.get("/images/{image_id}")
def get_image_annotations(image_id: str) -> Dict[str, Any]:
    """
    Get image metadata and existing annotations.

    Returns image info + all annotations for this image.
    """
    dataset = load_coco_dataset()

    # Find image
    image = next((img for img in dataset["images"] if img["id"] == image_id), None)
    if not image:
        raise HTTPException(status_code=404, detail=f"Image '{image_id}' not found")

    # Get annotations for this image
    annotations = [
        anno for anno in dataset["annotations"] if anno["image_id"] == image_id
    ]

    return {
        "image": image,
        "annotations": annotations,
        "annotation_count": len(annotations),
    }


@router.post("/images/{image_id}/annotations", status_code=201)
def save_image_annotations(
    image_id: str, request: ImageAnnotationRequest
) -> Dict[str, Any]:
    """
    Save/update annotations for an image.

    This replaces all existing annotations for the image with the provided set.
    Use this after manual correction of VLM pre-fill or from-scratch annotation.
    """
    dataset = load_coco_dataset()

    # Verify image exists
    image = next((img for img in dataset["images"] if img["id"] == image_id), None)
    if not image:
        raise HTTPException(status_code=404, detail=f"Image '{image_id}' not found")

    # Remove existing annotations for this image
    dataset["annotations"] = [
        anno for anno in dataset["annotations"] if anno["image_id"] != image_id
    ]

    # Add new annotations
    next_id = max([anno["id"] for anno in dataset["annotations"]], default=0) + 1

    for anno in request.annotations:
        # Get category ID
        category_id = get_category_id(anno.defect_type, dataset["categories"])
        if category_id is None:
            raise HTTPException(
                status_code=400, detail=f"Unknown defect type: {anno.defect_type}"
            )

        # Create COCO annotation
        dataset["annotations"].append(
            {
                "id": next_id,
                "image_id": image_id,
                "category_id": category_id,
                "bbox": anno.bbox,
                "area": anno.bbox[2] * anno.bbox[3],  # width * height
                "segmentation": [],  # Not using segmentation masks
                "iscrowd": 0,
                "attributes": {
                    "severity": anno.severity,
                    "description": anno.description,
                    "confidence": anno.confidence,
                    "source": anno.source,
                    "annotator": request.annotator,
                    "timestamp": datetime.now().isoformat(),
                },
            }
        )
        next_id += 1

    save_coco_dataset(dataset)

    logger.info(f"Saved {len(request.annotations)} annotations for image {image_id}")

    return {
        "image_id": image_id,
        "annotations_saved": len(request.annotations),
        "total_annotations": len(
            [a for a in dataset["annotations"] if a["image_id"] == image_id]
        ),
    }


@router.post("/images/{image_id}/vlm-prefill")
async def vlm_prefill_annotations(
    image_id: str, request: VLMPreFillRequest
) -> Dict[str, Any]:
    """
    Generate VLM pre-fill annotations for an image.

    Calls the VLM (via Ollama) to detect defects and returns suggested annotations.
    User should review and correct these before saving.
    """
    dataset = load_coco_dataset()

    # Verify image exists
    image = next((img for img in dataset["images"] if img["id"] == image_id), None)
    if not image:
        raise HTTPException(status_code=404, detail=f"Image '{image_id}' not found")

    # Get image path
    images_dir = get_images_dir()
    image_path = images_dir / image["file_name"]

    if not image_path.exists():
        raise HTTPException(
            status_code=404, detail=f"Image file not found: {image_path}"
        )

    # Call VLM using the test script's logic
    try:
        from scripts.test_vlm_direct import test_image as vlm_test_image

        logger.info(f"Calling VLM for image {image_id} at {request.ollama_url}")

        # Run VLM detection
        defects = await vlm_test_image(image_path, request.ollama_url)

        if defects is None:
            raise HTTPException(status_code=500, detail="VLM detection failed")

        # Convert VLM results to COCO annotations
        annotations = []
        for defect in defects:
            annotations.append(
                COCOAnnotation(
                    defect_type=defect.get("defect_type", "unknown"),
                    bbox=defect.get("bbox", [0, 0, 10, 10]),
                    severity=defect.get("severity", 5),
                    description=defect.get("description", ""),
                    confidence=0.7,  # VLM confidence
                    source="vlm",
                )
            )

        logger.info(f"VLM detected {len(annotations)} defects for image {image_id}")

        return {
            "image_id": image_id,
            "vlm_model": request.model,
            "annotations": [anno.dict() for anno in annotations],
            "count": len(annotations),
            "note": "Review and correct these annotations before saving",
        }

    except ImportError as e:
        logger.error(f"VLM script import failed: {e}")
        raise HTTPException(status_code=500, detail="VLM detection not available")
    except Exception as e:
        logger.error(f"VLM pre-fill error: {e}")
        raise HTTPException(status_code=500, detail=f"VLM detection failed: {str(e)}")


@router.get("/export")
def export_coco_dataset() -> FileResponse:
    """
    Export complete COCO dataset as JSON file.

    Returns the full COCO-format dataset for YOLOv8 training.
    """
    anno_dir = get_annotation_dir()
    coco_file = anno_dir / "annotations.json"

    if not coco_file.exists():
        raise HTTPException(status_code=404, detail="No annotations exist yet")

    return FileResponse(
        path=coco_file, media_type="application/json", filename="coco_annotations.json"
    )


@router.get("/stats")
def get_annotation_stats() -> Dict[str, Any]:
    """
    Get annotation dataset statistics.

    Returns counts by defect type, annotation status, etc.
    """
    dataset = load_coco_dataset()

    # Count images by status
    anno_counts = {}
    for anno in dataset["annotations"]:
        image_id = anno["image_id"]
        anno_counts[image_id] = anno_counts.get(image_id, 0) + 1

    annotated_images = len(anno_counts)
    total_images = len(dataset["images"])
    unannotated_images = total_images - annotated_images

    # Count by defect type
    defect_counts = {}
    severity_sum = {}
    for anno in dataset["annotations"]:
        cat_id = anno["category_id"]
        cat_name = next(c["name"] for c in dataset["categories"] if c["id"] == cat_id)

        defect_counts[cat_name] = defect_counts.get(cat_name, 0) + 1

        if "attributes" in anno and "severity" in anno["attributes"]:
            if cat_name not in severity_sum:
                severity_sum[cat_name] = []
            severity_sum[cat_name].append(anno["attributes"]["severity"])

    # Calculate average severity per defect type
    avg_severity = {
        defect: sum(severities) / len(severities)
        for defect, severities in severity_sum.items()
    }

    return {
        "total_images": total_images,
        "annotated_images": annotated_images,
        "unannotated_images": unannotated_images,
        "total_annotations": len(dataset["annotations"]),
        "avg_annotations_per_image": len(dataset["annotations"])
        / max(annotated_images, 1),
        "defect_type_counts": defect_counts,
        "avg_severity_by_type": avg_severity,
        "categories": dataset["categories"],
    }


@router.delete("/images/{image_id}")
def delete_image(image_id: str) -> Dict[str, str]:
    """
    Delete an image and all its annotations.

    Use with caution - this is permanent.
    """
    dataset = load_coco_dataset()

    # Find and remove image
    image = next((img for img in dataset["images"] if img["id"] == image_id), None)
    if not image:
        raise HTTPException(status_code=404, detail=f"Image '{image_id}' not found")

    dataset["images"] = [img for img in dataset["images"] if img["id"] != image_id]

    # Remove annotations
    anno_count = len([a for a in dataset["annotations"] if a["image_id"] == image_id])
    dataset["annotations"] = [
        anno for anno in dataset["annotations"] if anno["image_id"] != image_id
    ]

    # Delete image file
    images_dir = get_images_dir()
    image_path = images_dir / image["file_name"]
    if image_path.exists():
        image_path.unlink()

    save_coco_dataset(dataset)

    logger.info(f"Deleted image {image_id} and {anno_count} annotations")

    return {
        "status": "deleted",
        "image_id": image_id,
        "annotations_deleted": anno_count,
    }
