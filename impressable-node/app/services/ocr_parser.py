"""
OCR text parsing for comic cover identification.

Extracts structured comic metadata (title, issue number, publisher, year)
from raw OCR results using spatial and size heuristics.
"""
import re
from datetime import datetime
from typing import Dict, List, Any

from .ocr_providers import OCRResult, OCRRegion, KNOWN_PUBLISHERS, ISSUE_PATTERNS, DATE_PATTERNS


def parse_comic_from_ocr(ocr_result: OCRResult) -> Dict[str, Any]:
    """
    Parse OCR result to extract comic metadata.

    Uses spatial and size heuristics:
    - Titles tend to be at the top of the cover (low Y coordinate)
    - Titles tend to be larger text (bigger bounding box)
    - Author/artist signatures are often smaller and lower on the cover

    Args:
        ocr_result: OCR extraction result with text and regions

    Returns:
        Dictionary with title, issue_number, publisher, year, confidence, source
    """
    text = ocr_result.full_text
    regions = ocr_result.regions

    result = {
        "title": "",
        "issue_number": "",
        "publisher": "Unknown",
        "confidence": ocr_result.confidence,
        "source": "ocr"
    }

    # Extract publisher
    text_lower = text.lower()
    for pub in KNOWN_PUBLISHERS:
        if any(p in text_lower for p in pub["patterns"]):
            result["publisher"] = pub["name"]
            break

    # Extract issue number
    for pattern in ISSUE_PATTERNS:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            result["issue_number"] = match.group(1)
            break

    # Extract year
    for pattern in DATE_PATTERNS:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            year = int(match.group(1))
            if 1930 <= year <= datetime.now().year + 1:
                result["year"] = year
                break

    # Extract title using spatial/size heuristics
    result["title"] = _extract_title(regions, text)

    # Final cleanup: normalize title
    if result["title"]:
        # Extract "X Comics" pattern if present
        match = re.search(r"([A-Za-z]+(?:\s+[A-Za-z]+)*)\s*COMICS", result["title"], re.IGNORECASE)
        if match:
            result["title"] = match.group(1).strip() + " Comics"

    return result


def _extract_title(regions: List[OCRRegion], full_text: str) -> str:
    """
    Extract title from OCR regions using spatial/size heuristics.

    Args:
        regions: List of OCR regions with bounding boxes
        full_text: Full extracted text (fallback)

    Returns:
        Extracted title string
    """
    if not regions:
        return _extract_title_from_text(full_text)

    # Estimate image height from regions (use max Y + height)
    max_y = max((r.bounding_box.y + r.bounding_box.height) for r in regions)
    image_height = max_y if max_y > 0 else 1000

    # Score each region as a title candidate
    title_candidates = _score_title_candidates(regions, image_height)

    if not title_candidates:
        return _extract_title_from_text(full_text)

    # Sort by score descending
    title_candidates.sort(key=lambda x: x[2], reverse=True)

    # Look for "COMICS" in top candidates and try to combine with preceding word
    title = _find_comics_title(title_candidates, image_height)

    if title:
        return title

    # No "COMICS" found - use highest scoring candidate
    top_regions = [(r, txt, sc) for r, txt, sc in title_candidates if sc > 20]
    if top_regions:
        return top_regions[0][1]
    elif title_candidates:
        return title_candidates[0][1]

    return _extract_title_from_text(full_text)


def _score_title_candidates(regions: List[OCRRegion], image_height: float) -> List[tuple]:
    """
    Score each OCR region as a potential title candidate.

    Args:
        regions: List of OCR regions
        image_height: Estimated image height for position scoring

    Returns:
        List of (region, text, score) tuples
    """
    title_candidates = []

    for r in regions:
        txt = r.text.strip()
        if len(txt) < 2 or not re.search(r"[a-zA-Z]", txt):
            continue

        # Skip things that are clearly not titles
        if re.match(r"^\$[\d.]+$", txt):  # Price
            continue
        if re.match(r"^\d{10,13}$", txt):  # Barcode
            continue
        if re.match(r"^\d+\s*(pages?|pgs?)\b", txt, re.IGNORECASE):  # Page count
            continue
        # Skip likely author/artist signatures
        if re.match(r"^by\s+", txt, re.IGNORECASE):
            continue

        score = 0.0

        # Position score: top 30% of image gets bonus (titles at top)
        y_ratio = r.bounding_box.y / image_height
        if y_ratio < 0.15:
            score += 40  # Very top - likely title
        elif y_ratio < 0.30:
            score += 25  # Upper area
        elif y_ratio > 0.70:
            score -= 20  # Bottom - likely credits/barcode

        # Size score: larger text is more likely to be title
        height = r.bounding_box.height
        if height > 50:
            score += 30  # Large text
        elif height > 30:
            score += 20
        elif height > 15:
            score += 10

        # Content score
        txt_lower = txt.lower()
        if "comics" in txt_lower:
            score += 50  # Strong indicator
        if txt_lower in ["comics", "comic"]:
            score += 10  # Standalone "COMICS" word

        # Penalize very short words unless they're part of known titles
        if len(txt) <= 3 and "comics" not in txt_lower:
            score -= 10

        # Penalize text with many digits (issue numbers, dates, prices)
        digit_ratio = sum(c.isdigit() for c in txt) / len(txt)
        if digit_ratio > 0.3:
            score -= 15

        title_candidates.append((r, txt, score))

    return title_candidates


def _find_comics_title(title_candidates: List[tuple], image_height: float) -> str:
    """
    Find and combine "COMICS" with preceding title word.

    E.g., "ZIP" + "COMICS" -> "Zip Comics"

    Args:
        title_candidates: List of (region, text, score) tuples
        image_height: Estimated image height

    Returns:
        Combined title or empty string if no "COMICS" found
    """
    # Look for "COMICS" in top candidates
    comics_candidate = None
    for i, (r, txt, score) in enumerate(title_candidates[:10]):
        txt_lower = txt.lower()
        # Must contain "comics" as a separate word and be short enough to be a title
        if re.search(r'\bcomics\b', txt_lower) and len(txt) < 30:
            comics_candidate = (r, txt, score)
            break

    if not comics_candidate:
        return ""

    r, txt, score = comics_candidate
    comics_y = r.bounding_box.y
    comics_x = r.bounding_box.x

    # Look for the best title word to combine with "COMICS"
    prefix_word = ""
    best_prefix_score = -1

    for r2, txt2, score2 in title_candidates:
        if txt2.lower() == txt.lower() or "comics" in txt2.lower():
            continue  # Skip self and other "comics" variants
        if not txt2.isalpha():
            continue  # Only alphabetic words
        if len(txt2) < 2 or len(txt2) > 25:
            continue

        r2_y = r2.bounding_box.y
        r2_x = r2.bounding_box.x
        r2_height = r2.bounding_box.height

        # Calculate prefix score
        prefix_score = 0

        # Is it above "COMICS"? (y < comics_y)
        if r2_y < comics_y:
            prefix_score += 30

        # Is it to the left of "COMICS"?
        if r2_x < comics_x:
            prefix_score += 20

        # Large text bonus (similar size to COMICS suggests title)
        if r2_height > 100:
            prefix_score += 40
        elif r2_height > 50:
            prefix_score += 25
        elif r2_height > 30:
            prefix_score += 10

        # In top 30% of image
        y_ratio = r2_y / image_height
        if y_ratio < 0.15:
            prefix_score += 30
        elif y_ratio < 0.30:
            prefix_score += 15

        if prefix_score > best_prefix_score:
            best_prefix_score = prefix_score
            prefix_word = txt2

    if prefix_word and best_prefix_score > 30:
        return f"{prefix_word} {txt}".title()
    else:
        return txt.title()


def _extract_title_from_text(text: str) -> str:
    """
    Fallback title extraction from raw text (no region info).

    Args:
        text: Full OCR text

    Returns:
        Extracted title or empty string
    """
    if not text:
        return ""

    lines = [l.strip() for l in text.split("\n") if l.strip()]

    for line in lines:
        if len(line) < 3 or not re.search(r"[a-zA-Z]", line):
            continue
        # Skip publisher-only lines
        if any(p in line.lower() for pub in KNOWN_PUBLISHERS for p in pub["patterns"]):
            if len(line) < 20:  # Allow if it's part of longer text
                continue
        # Skip prices/barcodes
        if re.match(r"^\$[\d.]+$", line) or re.match(r"^\d{10,}$", line):
            continue
        return line

    return ""
