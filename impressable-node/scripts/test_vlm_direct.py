"""
Direct VLM test - bypasses backend, calls Ollama API directly.
Tests VLM quality for auto-annotation without backend dependencies.
"""

import asyncio
import httpx
import json
import base64
from pathlib import Path
from PIL import Image

from typing import List, Dict, Any

def scale_bbox_to_original(bbox: List[float], scale_factor: float) -> List[float]:
    """
    Scale bbox from normalized coordinates back to original.
    
    Args:
        bbox: [x, y, w, h] in normalized coordinates
        scale_factor: The scale factor used for normalization (new/old)
        
    Returns:
        [x, y, w, h] in original coordinates
    """
    if not bbox or len(bbox) != 4:
        return bbox
    
    x, y, w, h = bbox
    return [
        int(x / scale_factor),
        int(y / scale_factor),
        int(w / scale_factor),
        int(h / scale_factor)
    ]

# Defect types from the grading system
DEFECT_TYPES = [
    "corner_crease", "edge_crease", "surface_crease",
    "corner_chip", "edge_chip", "surface_chip",
    "spine_stress", "spine_split", "spine_roll",
    "color_fade", "sun_damage", "water_damage",
    "stain", "dirt", "writing",
    "tear", "hole", "missing_piece", "restoration",
    "official_grade"  # For reading grades from slabbed comics
]

PROMPT_TEMPLATE = """You are a professional comic book grading expert analyzing this comic book cover for defects.

IMPORTANT: Find ALL defects, not just the most obvious one. A typical used comic has 3-10 defects.

CRITICAL INSTRUCTIONS:
1. Analyze ONLY the comic book cover itself - ignore backgrounds, tables, or borders
2. If the comic is in a CGC/CBCS slab (plastic grading case), look THROUGH the plastic at the comic inside. Ignore the grading label at the top.
3. Bounding boxes MUST use format [x, y, width, height] where:
   - x, y = top-left corner in pixels
   - width, height = box dimensions in pixels
   - Do NOT use [x1, y1, x2, y2] format
4. Only detect REAL defects on the comic paper - not shadows, photo artifacts, or background edges
5. BE THOROUGH: Check ALL four corners, BOTH edges (left and right), the ENTIRE spine, and the FULL cover surface

DEFECT DETECTION RULES:

CREASES (corner_crease, edge_crease, surface_crease):
- Look for visible fold lines, bent paper, or compression marks
- Must see an actual crease line or deformation
- Ignore natural paper texture or printing patterns

CHIPS (corner_chip, edge_chip, surface_chip):
- Missing paper material or torn edges
- White/exposed paper showing through
- Actual physical damage, not just discoloration

SPINE ISSUES (spine_stress, spine_split, spine_roll):
- Spine stress: Color breaks, stress lines along spine edge
- Spine split: Separation or tearing of spine
- Spine roll: Curved/rolled spine edge
- IMPORTANT: Ignore the photo edge where comic meets background

COLOR DEFECTS (color_fade, sun_damage):
- Only detect if LOCALIZED and ASYMMETRIC
- One area clearly lighter than others (not overall aging)
- Do NOT mark entire cover as faded
- Ignore natural vintage paper yellowing

SURFACE DEFECTS (stain, dirt, writing):
- Stain: Foreign substance with defined edges (not aging)
- Dirt: Visible grime or soiling (not paper discoloration)
- Writing: Pen/pencil marks on cover
- Do NOT confuse edge browning/oxidation with stains

STRUCTURAL DAMAGE (tear, hole, missing_piece):
- Tear: Ripped paper with visible separation
- Hole: Complete puncture through cover
- Missing piece: Paper actually gone

For EACH defect you find, provide:
1. defect_type (one of: {defect_types})
2. bbox [x, y, width, height] in pixels (image is {width}x{height})
3. severity (1-10 scale: 1=barely visible, 5=moderate, 10=severe)
4. description (1 sentence explaining what you see)

BBOX EXAMPLES:
- Top-left corner chip at (50, 30) that is 40px wide and 35px tall:
  "bbox": [50, 30, 40, 35]  ✓ CORRECT
  NOT [50, 30, 90, 65]  ✗ WRONG (that's x1,y1,x2,y2)

- Vertical spine crease from top to bottom (10px from left edge, 800px tall, 20px wide):
  "bbox": [10, 20, 20, 800]  ✓ CORRECT

Return ONLY a valid JSON array with ALL defects found:
[
  {{
    "defect_type": "corner_crease",
    "bbox": [10, 15, 50, 60],
    "severity": 5,
    "description": "Moderate crease at top-left corner with visible fold line"
  }},
  {{
    "defect_type": "spine_stress",
    "bbox": [5, 20, 15, 800],
    "severity": 4,
    "description": "Color breaks visible along left spine edge"
  }}
]

SPECIAL: If you see a CGC, CBCS, or PGX grading label at the top of the image, read the official numeric grade (like 3.0, 7.5, 9.4) and include it as the FIRST item:
[
  {{
    "defect_type": "official_grade",
    "bbox": [x, y, w, h of label],
    "severity": 0,
    "description": "CGC 3.0" or "CBCS 7.5" etc.
  }},
  ... other defects ...
]

If NO defects are visible, return: []

REMEMBER: Be thorough! Check corners, edges, spine, and surface. Most comics have multiple defects.
"""

# Image normalization settings
STANDARD_WIDTH = 1024  # Normalize all images to this width
MAX_HEIGHT = 1536      # Cap height to prevent very tall images


def normalize_image(image_path: Path) -> tuple:
    """
    Normalize image to standard size for consistent VLM inference.
    
    Returns:
        tuple: (normalized_image, original_width, original_height, scale_factor)
    """
    img = Image.open(image_path)
    orig_width, orig_height = img.size
    
    # Calculate new dimensions maintaining aspect ratio
    scale = STANDARD_WIDTH / orig_width
    new_height = int(orig_height * scale)
    new_width = STANDARD_WIDTH
    
    # Cap height if too tall
    if new_height > MAX_HEIGHT:
        scale = MAX_HEIGHT / orig_height
        new_width = int(orig_width * scale)
        new_height = MAX_HEIGHT
    
    # High-quality resize using Lanczos resampling
    normalized = img.resize((new_width, new_height), Image.Resampling.LANCZOS)
    
    return normalized, orig_width, orig_height, scale


def validate_bbox(bbox: list, img_width: int, img_height: int) -> list:
    """
    Validate and clamp bbox to image boundaries.

    Args:
        bbox: [x, y, width, height]
        img_width: Image width in pixels
        img_height: Image height in pixels

    Returns:
        [x, y, width, height] clamped to valid image coordinates
    """
    if not bbox or len(bbox) != 4:
        return bbox

    x, y, w, h = bbox

    # Clamp to image boundaries
    x = max(0, min(x, img_width - 1))
    y = max(0, min(y, img_height - 1))
    w = max(1, min(w, img_width - x))
    h = max(1, min(h, img_height - y))

    return [int(x), int(y), int(w), int(h)]


async def encode_normalized_image_base64(img: Image.Image) -> str:
    """Convert PIL Image to base64 string."""
    import io
    buffer = io.BytesIO()
    # Save as JPEG with high quality
    img.save(buffer, format='JPEG', quality=95)
    buffer.seek(0)
    return base64.b64encode(buffer.read()).decode('utf-8')


async def encode_image_base64(image_path: Path) -> str:
    """Convert image to base64 string."""
    with open(image_path, 'rb') as f:
        return base64.b64encode(f.read()).decode('utf-8')

async def call_ollama_vision(
    image_path: Path,
    ollama_url: str = "http://localhost:11434",
    model: str = "qwen3-vl:235b-cloud"
) -> Dict[str, Any]:
    """
    Call Ollama vision API with normalized image.
    
    Returns dict with 'response' and 'scale_factor' for bbox conversion.
    """

    # Normalize image for consistent VLM inference
    normalized_img, orig_width, orig_height, scale = normalize_image(image_path)
    norm_width, norm_height = normalized_img.size

    print(f"Normalizing image: {orig_width}x{orig_height} -> {norm_width}x{norm_height} (scale: {scale:.3f})")

    # Encode normalized image
    image_b64 = await encode_normalized_image_base64(normalized_img)

    # Keep normalized image in memory - caller will save and close it
    # normalized_img.close()  # REMOVED: caller needs to save this image

    # Build prompt with NORMALIZED dimensions
    prompt = PROMPT_TEMPLATE.format(
        defect_types=", ".join(DEFECT_TYPES),
        width=norm_width,
        height=norm_height
    )

    # Call Ollama API
    print(f"Calling Ollama API at {ollama_url}...")

    async with httpx.AsyncClient(timeout=300.0) as client:
        response = await client.post(
            f"{ollama_url}/api/generate",
            json={
                "model": model,
                "prompt": prompt,
                "images": [image_b64],
                "stream": False
            }
        )

    if response.status_code != 200:
        raise Exception(f"Ollama API error: {response.status_code} - {response.text}")

    result = response.json()
    # Add scale factor and normalized image for saving
    result['scale_factor'] = scale
    result['original_size'] = (orig_width, orig_height)
    result['normalized_size'] = (norm_width, norm_height)
    result['normalized_image'] = normalized_img  # Return image for saving

    return result

def parse_vlm_response(response_text: str) -> List[Dict[str, Any]]:
    """Extract JSON array from VLM response."""

    # VLM might wrap JSON in markdown code blocks
    text = response_text.strip()

    # Remove markdown code blocks
    if text.startswith("```json"):
        text = text[7:]
    elif text.startswith("```"):
        text = text[3:]

    if text.endswith("```"):
        text = text[:-3]

    text = text.strip()

    # Try to parse as JSON
    try:
        defects = json.loads(text)
        if not isinstance(defects, list):
            print(f"WARNING: Expected JSON array, got {type(defects)}")
            return []
        return defects
    except json.JSONDecodeError as e:
        print(f"ERROR: Failed to parse JSON - {e}")
        print(f"Raw response: {text[:200]}...")
        return []

async def test_image(image_path: Path, ollama_url: str = "http://localhost:11434"):
    """Test VLM on a single image with normalization."""

    print(f"\n{'='*70}")
    print(f"Testing: {image_path.name}")
    print(f"{'='*70}")

    try:
        # Call VLM (now with normalization)
        response = await call_ollama_vision(image_path, ollama_url)

        # Get normalization info and normalized image
        scale_factor = response.get('scale_factor', 1.0)
        original_size = response.get('original_size', (0, 0))
        normalized_size = response.get('normalized_size', (0, 0))
        normalized_img = response.get('normalized_image')

        # Parse response
        response_text = response.get('response', '')
        print(f"\nVLM Response ({len(response_text)} chars):")
        print(response_text[:300] + "..." if len(response_text) > 300 else response_text)

        defects = parse_vlm_response(response_text)

        # Validate bboxes against normalized image dimensions (NO SCALING BACK!)
        for defect in defects:
            if 'bbox' in defect:
                bbox = defect['bbox']
                validated_bbox = validate_bbox(bbox, normalized_size[0], normalized_size[1])
                defect['bbox'] = validated_bbox

        print(f"\n[RESULT] Detected {len(defects)} defects (bboxes in normalized {normalized_size[0]}x{normalized_size[1]} coordinates)")

        for i, defect in enumerate(defects, 1):
            print(f"\n  Defect #{i}:")
            print(f"    Type: {defect.get('defect_type', 'UNKNOWN')}")
            print(f"    BBox (normalized coords): {defect.get('bbox', 'N/A')}")
            print(f"    Severity: {defect.get('severity', 'N/A')}/10")
            print(f"    Desc: {defect.get('description', 'N/A')}")

        # Save normalized image
        normalized_images_dir = Path("data/test_images_normalized")
        normalized_images_dir.mkdir(parents=True, exist_ok=True)

        normalized_image_path = normalized_images_dir / image_path.name
        if normalized_img:
            normalized_img.save(normalized_image_path, quality=95)
            print(f"[OK] Saved normalized image to {normalized_image_path}")
            normalized_img.close()

        # Save results
        output_dir = Path("data/vlm_test_results")
        output_dir.mkdir(parents=True, exist_ok=True)

        output_file = output_dir / f"{image_path.stem}_vlm.json"
        with open(output_file, 'w') as f:
            json.dump({
                'image': image_path.name,
                'original_size': list(normalized_size),  # Use normalized as primary
                'normalized_size': list(normalized_size),  # Keep for backward compat
                'scale_factor': scale_factor,
                'defect_count': len(defects),
                'defects': defects,
                'raw_response': response_text
            }, f, indent=2)

        print(f"[OK] Saved annotation to {output_file}")

        return defects

    except Exception as e:
        print(f"\n[ERROR] Test failed: {e}")
        import traceback
        traceback.print_exc()
        return None

async def test_all_images(
    test_dir: Path = Path("data/test_images"),
    ollama_url: str = "http://localhost:11434"
):
    """Test all images in directory."""

    # Find all test images
    images = list(test_dir.glob("*.jpg")) + list(test_dir.glob("*.JPEG"))
    images = [img for img in images if img.is_file()]

    print(f"Found {len(images)} test images")

    results = []
    for image_path in images:
        defects = await test_image(image_path, ollama_url)
        results.append({
            'image': image_path.name,
            'defect_count': len(defects) if defects else 0,
            'success': defects is not None
        })

    # Summary report
    print(f"\n{'='*70}")
    print("TEST SUMMARY")
    print(f"{'='*70}")

    total_images = len(results)
    successful = sum(1 for r in results if r['success'])
    total_defects = sum(r['defect_count'] for r in results)

    print(f"\nImages tested: {total_images}")
    print(f"Successful: {successful}/{total_images}")
    print(f"Total defects detected: {total_defects}")
    print(f"Average defects per image: {total_defects/successful if successful > 0 else 0:.1f}")

    print("\nPer-image results:")
    for r in results:
        status = "[OK]" if r['success'] else "[FAIL]"
        print(f"  {status} {r['image']:30s} - {r['defect_count']} defects")

    # Save summary
    output_dir = Path("data/vlm_test_results")
    summary_file = output_dir / "summary.json"
    with open(summary_file, 'w') as f:
        json.dump({
            'total_images': total_images,
            'successful': successful,
            'total_defects': total_defects,
            'results': results
        }, f, indent=2)

    print(f"\n[OK] Summary saved to {summary_file}")

if __name__ == "__main__":
    import sys

    # Check if Ollama URL provided
    ollama_url = "http://localhost:11434"
    if len(sys.argv) > 1:
        ollama_url = sys.argv[1]

    print(f"Using Ollama at: {ollama_url}")
    print("(Override with: python test_vlm_direct.py http://localhost:11434)")

    asyncio.run(test_all_images(ollama_url=ollama_url))
