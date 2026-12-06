"""
OCR Provider implementations for comic cover text extraction.

Supported providers:
- Google Cloud Vision API
- Azure Computer Vision
- Ximilar OCR API
- Tesseract (local fallback)
- AWS Textract (placeholder)
"""
import asyncio
import base64
import logging
import os
from typing import List, Optional

import httpx
from fastapi import HTTPException
from pydantic import BaseModel

logger = logging.getLogger(__name__)


# =============================================================================
# Types
# =============================================================================

class BoundingBox(BaseModel):
    """Bounding box for OCR region."""
    x: float
    y: float
    width: float
    height: float


class OCRRegion(BaseModel):
    """A detected text region from OCR."""
    text: str
    bounding_box: BoundingBox
    confidence: float
    type: str  # 'title', 'issue', 'publisher', 'date', 'price', 'barcode', 'other'
    source_pass: str = ""
    normalized_bounding_box: Optional[BoundingBox] = None


class OCRResult(BaseModel):
    """Result from OCR extraction."""
    full_text: str
    regions: List[OCRRegion]
    confidence: float
    engine: str = ""
    latency_ms: float = 0.0


# =============================================================================
# Text Classification
# =============================================================================

# Known publisher patterns for classification
KNOWN_PUBLISHERS = [
    {"name": "Marvel Comics", "patterns": ["marvel", "marvel comics"]},
    {"name": "DC Comics", "patterns": ["dc", "dc comics", "detective comics"]},
    {"name": "Image Comics", "patterns": ["image", "image comics"]},
    {"name": "Dark Horse Comics", "patterns": ["dark horse", "dark horse comics"]},
    {"name": "IDW Publishing", "patterns": ["idw", "idw publishing"]},
    {"name": "Boom! Studios", "patterns": ["boom", "boom!", "boom studios"]},
    {"name": "Dynamite Entertainment", "patterns": ["dynamite"]},
    {"name": "Valiant Comics", "patterns": ["valiant"]},
    {"name": "Archie Comics", "patterns": ["archie"]},
    {"name": "Oni Press", "patterns": ["oni", "oni press"]},
]

ISSUE_PATTERNS = [
    r"(?:no\.?|number|issue|#)\s*(\d+)",
    r"^\s*(\d{1,4})\s*$",
    r"vol(?:ume)?\.?\s*\d+\s*(?:no\.?|#)?\s*(\d+)",
]

DATE_PATTERNS = [
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s*(\d{4})",
    r"(\d{4})",
    r"©\s*(\d{4})",
]


def classify_text_region(text: str) -> str:
    """Classify what type of text a region contains."""
    import re

    text_lower = text.lower().strip()

    # Check for issue number
    for pattern in ISSUE_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE):
            return "issue"

    # Check for price
    if re.match(r"^\$[\d.]+$", text):
        return "price"

    # Check for barcode
    if re.match(r"^\d{10,13}$", text):
        return "barcode"

    # Check for year/date
    for pattern in DATE_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE):
            return "date"

    # Check for publisher
    for pub in KNOWN_PUBLISHERS:
        if any(p in text_lower for p in pub["patterns"]):
            return "publisher"

    # Default to title if it's substantial text
    if len(text) >= 3 and re.search(r"[a-zA-Z]", text):
        return "title"

    return "other"


# =============================================================================
# Google Cloud Vision OCR
# =============================================================================

async def google_vision_ocr(image_bytes: bytes) -> OCRResult:
    """Use Google Cloud Vision API for OCR."""
    api_key = os.getenv("GOOGLE_VISION_API_KEY")
    if not api_key:
        raise HTTPException(status_code=500, detail="Google Vision API key not configured")

    base64_image = base64.b64encode(image_bytes).decode("utf-8")

    async with httpx.AsyncClient() as client:
        response = await client.post(
            f"https://vision.googleapis.com/v1/images:annotate?key={api_key}",
            json={
                "requests": [{
                    "image": {"content": base64_image},
                    "features": [{"type": "TEXT_DETECTION"}]
                }]
            }
        )

        if response.status_code != 200:
            logger.error(f"Google Vision API error: {response.status_code}")
            raise HTTPException(status_code=response.status_code, detail="Google Vision API error")

        data = response.json()

        if not data.get("responses") or not data["responses"][0].get("textAnnotations"):
            return OCRResult(full_text="", regions=[], confidence=0)

        annotations = data["responses"][0]["textAnnotations"]
        full_text = annotations[0]["description"] if annotations else ""

        regions = []
        for ann in annotations[1:]:  # Skip first (full text)
            vertices = ann.get("boundingPoly", {}).get("vertices", [])
            if len(vertices) >= 4:
                x = min(v.get("x", 0) for v in vertices)
                y = min(v.get("y", 0) for v in vertices)
                width = max(v.get("x", 0) for v in vertices) - x
                height = max(v.get("y", 0) for v in vertices) - y

                regions.append(OCRRegion(
                    text=ann["description"],
                    bounding_box=BoundingBox(x=x, y=y, width=width, height=height),
                    confidence=ann.get("confidence", 0.9),
                    type=classify_text_region(ann["description"])
                ))

        return OCRResult(
            full_text=full_text,
            regions=regions,
            confidence=0.9
        )


# =============================================================================
# AWS Textract OCR
# =============================================================================

async def aws_textract_ocr(image_bytes: bytes) -> OCRResult:
    """Use AWS Textract for OCR."""
    # Placeholder - implement with boto3
    raise HTTPException(status_code=501, detail="AWS Textract not yet implemented")


# =============================================================================
# Azure Computer Vision OCR
# =============================================================================

async def azure_vision_ocr(image_bytes: bytes) -> OCRResult:
    """Use Azure Computer Vision for OCR."""
    endpoint = os.getenv("AZURE_VISION_ENDPOINT")
    api_key = os.getenv("AZURE_VISION_API_KEY")

    if not endpoint or not api_key:
        raise HTTPException(status_code=500, detail="Azure Vision not configured")

    async with httpx.AsyncClient() as client:
        response = await client.post(
            f"{endpoint}/vision/v3.2/read/analyze",
            headers={
                "Ocp-Apim-Subscription-Key": api_key,
                "Content-Type": "application/octet-stream"
            },
            content=image_bytes
        )

        if response.status_code != 202:
            logger.error(f"Azure Vision API error: {response.status_code}")
            raise HTTPException(status_code=response.status_code, detail="Azure Vision API error")

        # Azure uses async processing - need to poll for results
        operation_url = response.headers.get("Operation-Location")

        for _ in range(10):  # Max 10 attempts
            await asyncio.sleep(1)
            result_response = await client.get(
                operation_url,
                headers={"Ocp-Apim-Subscription-Key": api_key}
            )
            result = result_response.json()

            if result.get("status") == "succeeded":
                lines = []
                regions = []

                for read_result in result.get("analyzeResult", {}).get("readResults", []):
                    for line in read_result.get("lines", []):
                        lines.append(line["text"])
                        bbox = line.get("boundingBox", [0, 0, 0, 0, 0, 0, 0, 0])
                        regions.append(OCRRegion(
                            text=line["text"],
                            bounding_box=BoundingBox(
                                x=bbox[0],
                                y=bbox[1],
                                width=bbox[2] - bbox[0],
                                height=bbox[5] - bbox[1]
                            ),
                            confidence=line.get("confidence", 0.9),
                            type=classify_text_region(line["text"])
                        ))

                return OCRResult(
                    full_text="\n".join(lines),
                    regions=regions,
                    confidence=0.9
                )
            elif result.get("status") == "failed":
                logger.error("Azure Vision processing failed")
                raise HTTPException(status_code=500, detail="Azure Vision processing failed")

        raise HTTPException(status_code=500, detail="Azure Vision timeout")


# =============================================================================
# Ximilar OCR
# =============================================================================

async def ximilar_ocr(image_bytes: bytes) -> OCRResult:
    """Use Ximilar OCR API for text extraction."""
    api_key = os.getenv("XIMILAR_API_KEY")
    if not api_key:
        raise HTTPException(status_code=500, detail="Ximilar API key not configured")

    endpoint = os.getenv("XIMILAR_OCR_ENDPOINT", "https://api.ximilar.com/ocr/v2/read")
    base64_image = base64.b64encode(image_bytes).decode("utf-8")

    payload = {"records": [{"_base64": base64_image}]}
    headers = {
        "Authorization": f"Token {api_key}",
        "Content-Type": "application/json"
    }

    async with httpx.AsyncClient() as client:
        response = await client.post(endpoint, json=payload, headers=headers, timeout=30.0)
        if response.status_code != 200:
            logger.error(f"Ximilar OCR API error: {response.status_code}")
            raise HTTPException(status_code=response.status_code, detail="Ximilar OCR API error")

        data = response.json()
        records = data.get("records", [])
        if not records:
            return OCRResult(full_text="", regions=[], confidence=0)

        record = records[0]

        # Ximilar returns OCR results in _ocr field
        ocr_data = record.get("_ocr", {})

        # Collect all text from OCR objects (Ximilar may use `objects` or `texts`)
        all_text = []
        regions = []
        ocr_objects = ocr_data.get("objects") or ocr_data.get("texts") or []

        for obj in ocr_objects:
            text = obj.get("text", "")
            if not text:
                continue

            all_text.append(text)

            # Extract bounding box if available
            bbox = obj.get("bound_box") or obj.get("polygon") or []
            if len(bbox) >= 4:
                # Polygon format: list of points; flatten to rect
                if isinstance(bbox[0], (list, tuple)) and len(bbox) >= 4:
                    xs = [p[0] for p in bbox]
                    ys = [p[1] for p in bbox]
                    x0, x1 = min(xs), max(xs)
                    y0, y1 = min(ys), max(ys)
                else:
                    x0, y0 = bbox[0], bbox[1]
                    x1, y1 = bbox[2], bbox[3]

                regions.append(OCRRegion(
                    text=text,
                    bounding_box=BoundingBox(
                        x=x0,
                        y=y0,
                        width=x1 - x0,
                        height=y1 - y0
                    ),
                    confidence=obj.get("prob", 0.9),
                    type=classify_text_region(text)
                ))

        full_text = "\n".join(all_text)
        status = record.get("_status", {})
        confidence = status.get("confidence", 0.9) if status.get("code") == 200 else 0.5

        return OCRResult(full_text=full_text, regions=regions, confidence=confidence)


# =============================================================================
# Tesseract OCR (Local Fallback)
# =============================================================================

async def tesseract_ocr(image_bytes: bytes) -> OCRResult:
    """Use local Tesseract for OCR (fallback)."""
    try:
        import pytesseract
        from PIL import Image
        import io

        image = Image.open(io.BytesIO(image_bytes))

        # Get detailed OCR data
        data = pytesseract.image_to_data(image, output_type=pytesseract.Output.DICT)

        full_text = pytesseract.image_to_string(image)
        regions = []

        for i, text in enumerate(data["text"]):
            if text.strip():
                regions.append(OCRRegion(
                    text=text,
                    bounding_box=BoundingBox(
                        x=data["left"][i],
                        y=data["top"][i],
                        width=data["width"][i],
                        height=data["height"][i]
                    ),
                    confidence=data["conf"][i] / 100,
                    type=classify_text_region(text)
                ))

        return OCRResult(
            full_text=full_text,
            regions=regions,
            confidence=sum(data["conf"]) / len(data["conf"]) / 100 if data["conf"] else 0
        )

    except ImportError:
        raise HTTPException(status_code=500, detail="Tesseract not installed")


# =============================================================================
# Provider Dispatch
# =============================================================================

async def extract_text(image_bytes: bytes, provider: str = "ximilar") -> OCRResult:
    """
    Extract text from image using specified OCR provider.

    Args:
        image_bytes: Raw image data
        provider: OCR provider name (google, aws, azure, ximilar, rapidocr,
            tesseract)

    Returns:
        OCRResult with extracted text and regions
    """
    if provider == "google":
        return await google_vision_ocr(image_bytes)
    elif provider == "aws":
        return await aws_textract_ocr(image_bytes)
    elif provider == "azure":
        return await azure_vision_ocr(image_bytes)
    elif provider == "ximilar":
        return await ximilar_ocr(image_bytes)
    elif provider == "rapidocr":
        # Lazy import keeps the local model/runtime entirely off legacy and
        # hosted OCR paths, including model-cache initialization.
        from .local_ocr import rapidocr_ocr

        return await rapidocr_ocr(image_bytes)
    else:
        return await tesseract_ocr(image_bytes)
