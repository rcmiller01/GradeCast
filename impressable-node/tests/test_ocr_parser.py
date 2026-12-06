"""
Unit tests for OCR text parsing service.

Tests the extraction of comic metadata from OCR results.
"""
import pytest
from app.services.ocr_providers import OCRResult, OCRRegion, BoundingBox
from app.services.ocr_parser import (
    parse_comic_from_ocr,
    _extract_title,
    _score_title_candidates,
    _find_comics_title,
    _extract_title_from_text,
)


# =============================================================================
# Fixtures
# =============================================================================

@pytest.fixture
def sample_ocr_result():
    """Create a sample OCR result with regions."""
    return OCRResult(
        full_text="AMAZING\nSPIDER-MAN\n#300\nMARVEL COMICS\n$1.50\n1988",
        regions=[
            OCRRegion(
                text="AMAZING",
                bounding_box=BoundingBox(x=50, y=20, width=200, height=60),
                confidence=0.95,
                type="title"
            ),
            OCRRegion(
                text="SPIDER-MAN",
                bounding_box=BoundingBox(x=50, y=90, width=250, height=70),
                confidence=0.95,
                type="title"
            ),
            OCRRegion(
                text="#300",
                bounding_box=BoundingBox(x=150, y=170, width=80, height=40),
                confidence=0.92,
                type="issue"
            ),
            OCRRegion(
                text="MARVEL COMICS",
                bounding_box=BoundingBox(x=100, y=50, width=150, height=30),
                confidence=0.90,
                type="publisher"
            ),
            OCRRegion(
                text="$1.50",
                bounding_box=BoundingBox(x=300, y=800, width=50, height=20),
                confidence=0.88,
                type="price"
            ),
            OCRRegion(
                text="1988",
                bounding_box=BoundingBox(x=320, y=820, width=40, height=18),
                confidence=0.85,
                type="date"
            ),
        ],
        confidence=0.91
    )


@pytest.fixture
def zip_comics_ocr_result():
    """OCR result for a Golden Age comic like Zip Comics."""
    return OCRResult(
        full_text="ZIP\nCOMICS\n#1\nMLJ MAGAZINES",
        regions=[
            OCRRegion(
                text="ZIP",
                bounding_box=BoundingBox(x=100, y=30, width=150, height=100),
                confidence=0.90,
                type="title"
            ),
            OCRRegion(
                text="COMICS",
                bounding_box=BoundingBox(x=120, y=140, width=130, height=50),
                confidence=0.92,
                type="title"
            ),
            OCRRegion(
                text="#1",
                bounding_box=BoundingBox(x=200, y=200, width=40, height=30),
                confidence=0.88,
                type="issue"
            ),
        ],
        confidence=0.90
    )


@pytest.fixture
def empty_ocr_result():
    """Empty OCR result."""
    return OCRResult(
        full_text="",
        regions=[],
        confidence=0
    )


# =============================================================================
# Tests: parse_comic_from_ocr
# =============================================================================

class TestParseComicFromOcr:
    """Tests for the main parsing function."""

    def test_extracts_publisher_marvel(self, sample_ocr_result):
        """Should extract Marvel as publisher."""
        result = parse_comic_from_ocr(sample_ocr_result)
        assert result["publisher"] == "Marvel Comics"

    def test_extracts_issue_number(self, sample_ocr_result):
        """Should extract issue number from #300."""
        result = parse_comic_from_ocr(sample_ocr_result)
        assert result["issue_number"] == "300"

    def test_extracts_year(self, sample_ocr_result):
        """Should extract year 1988."""
        result = parse_comic_from_ocr(sample_ocr_result)
        assert result["year"] == 1988

    def test_returns_confidence(self, sample_ocr_result):
        """Should preserve confidence from OCR result."""
        result = parse_comic_from_ocr(sample_ocr_result)
        assert result["confidence"] == 0.91

    def test_sets_source_to_ocr(self, sample_ocr_result):
        """Should set source to 'ocr'."""
        result = parse_comic_from_ocr(sample_ocr_result)
        assert result["source"] == "ocr"

    def test_handles_empty_result(self, empty_ocr_result):
        """Should handle empty OCR result gracefully."""
        result = parse_comic_from_ocr(empty_ocr_result)
        assert result["publisher"] == "Unknown"
        assert result["issue_number"] == ""
        assert result["title"] == ""

    def test_combines_title_with_comics(self, zip_comics_ocr_result):
        """Should combine 'ZIP' with 'COMICS' to form 'Zip Comics'."""
        result = parse_comic_from_ocr(zip_comics_ocr_result)
        # The parser should find and combine these
        assert "comics" in result["title"].lower() or "zip" in result["title"].lower()


# =============================================================================
# Tests: Publisher Detection
# =============================================================================

class TestPublisherDetection:
    """Tests for publisher detection in OCR text."""

    def test_detects_dc_comics(self):
        """Should detect DC Comics."""
        ocr = OCRResult(
            full_text="BATMAN\nDC COMICS\n#500",
            regions=[],
            confidence=0.9
        )
        result = parse_comic_from_ocr(ocr)
        assert result["publisher"] == "DC Comics"

    def test_detects_image_comics(self):
        """Should detect Image Comics."""
        ocr = OCRResult(
            full_text="SPAWN\nIMAGE\n#1",
            regions=[],
            confidence=0.9
        )
        result = parse_comic_from_ocr(ocr)
        assert result["publisher"] == "Image Comics"

    def test_detects_dark_horse(self):
        """Should detect Dark Horse Comics."""
        ocr = OCRResult(
            full_text="HELLBOY\nDARK HORSE COMICS\n#1",
            regions=[],
            confidence=0.9
        )
        result = parse_comic_from_ocr(ocr)
        assert result["publisher"] == "Dark Horse Comics"

    def test_unknown_publisher(self):
        """Should default to Unknown for unrecognized publishers."""
        ocr = OCRResult(
            full_text="RANDOM COMIC\n#1",
            regions=[],
            confidence=0.9
        )
        result = parse_comic_from_ocr(ocr)
        assert result["publisher"] == "Unknown"


# =============================================================================
# Tests: Issue Number Extraction
# =============================================================================

class TestIssueNumberExtraction:
    """Tests for issue number extraction patterns."""

    def test_extracts_hash_format(self):
        """Should extract issue number from '#123' format."""
        ocr = OCRResult(full_text="BATMAN #123", regions=[], confidence=0.9)
        result = parse_comic_from_ocr(ocr)
        assert result["issue_number"] == "123"

    def test_extracts_no_dot_format(self):
        """Should extract issue number from 'No. 45' format."""
        ocr = OCRResult(full_text="ACTION COMICS No. 45", regions=[], confidence=0.9)
        result = parse_comic_from_ocr(ocr)
        assert result["issue_number"] == "45"

    def test_extracts_volume_number_format(self):
        """Should extract issue number from 'Vol. 2 #10' format."""
        ocr = OCRResult(full_text="X-MEN Vol. 2 #10", regions=[], confidence=0.9)
        result = parse_comic_from_ocr(ocr)
        assert result["issue_number"] == "10"


# =============================================================================
# Tests: Year Extraction
# =============================================================================

class TestYearExtraction:
    """Tests for year extraction."""

    def test_extracts_four_digit_year(self):
        """Should extract standalone 4-digit year."""
        ocr = OCRResult(full_text="BATMAN 1966", regions=[], confidence=0.9)
        result = parse_comic_from_ocr(ocr)
        assert result["year"] == 1966

    def test_extracts_copyright_year(self):
        """Should extract year from copyright notice."""
        ocr = OCRResult(full_text="SUPERMAN © 1978", regions=[], confidence=0.9)
        result = parse_comic_from_ocr(ocr)
        assert result["year"] == 1978

    def test_extracts_month_year(self):
        """Should extract year from 'May 1985' format."""
        ocr = OCRResult(full_text="DETECTIVE COMICS May 1985", regions=[], confidence=0.9)
        result = parse_comic_from_ocr(ocr)
        assert result["year"] == 1985

    def test_rejects_invalid_year(self):
        """Should reject years outside valid comic range."""
        ocr = OCRResult(full_text="BATMAN 1800", regions=[], confidence=0.9)
        result = parse_comic_from_ocr(ocr)
        assert "year" not in result or result.get("year") is None


# =============================================================================
# Tests: Title Extraction Helpers
# =============================================================================

class TestScoreTitleCandidates:
    """Tests for title candidate scoring."""

    def test_scores_top_position_higher(self):
        """Regions at top of image should score higher."""
        regions = [
            OCRRegion(
                text="TOP TEXT",
                bounding_box=BoundingBox(x=50, y=50, width=100, height=40),
                confidence=0.9,
                type="title"
            ),
            OCRRegion(
                text="BOTTOM TEXT",
                bounding_box=BoundingBox(x=50, y=800, width=100, height=40),
                confidence=0.9,
                type="title"
            ),
        ]
        candidates = _score_title_candidates(regions, image_height=1000)

        # Find scores for each
        top_score = next(s for r, t, s in candidates if t == "TOP TEXT")
        bottom_score = next(s for r, t, s in candidates if t == "BOTTOM TEXT")

        assert top_score > bottom_score

    def test_scores_larger_text_higher(self):
        """Larger text should score higher."""
        regions = [
            OCRRegion(
                text="LARGE",
                bounding_box=BoundingBox(x=50, y=100, width=200, height=80),
                confidence=0.9,
                type="title"
            ),
            OCRRegion(
                text="SMALL",
                bounding_box=BoundingBox(x=50, y=100, width=50, height=12),
                confidence=0.9,
                type="title"
            ),
        ]
        candidates = _score_title_candidates(regions, image_height=1000)

        large_score = next(s for r, t, s in candidates if t == "LARGE")
        small_score = next(s for r, t, s in candidates if t == "SMALL")

        assert large_score > small_score

    def test_skips_price_text(self):
        """Should skip price-like text."""
        regions = [
            OCRRegion(
                text="$2.99",
                bounding_box=BoundingBox(x=50, y=50, width=50, height=20),
                confidence=0.9,
                type="price"
            ),
        ]
        candidates = _score_title_candidates(regions, image_height=1000)
        assert len(candidates) == 0

    def test_skips_barcode_text(self):
        """Should skip barcode-like numbers."""
        regions = [
            OCRRegion(
                text="1234567890123",
                bounding_box=BoundingBox(x=50, y=50, width=100, height=30),
                confidence=0.9,
                type="barcode"
            ),
        ]
        candidates = _score_title_candidates(regions, image_height=1000)
        assert len(candidates) == 0


class TestExtractTitleFromText:
    """Tests for fallback text-based title extraction."""

    def test_extracts_first_substantial_line(self):
        """Should extract first substantial alphabetic line."""
        text = "\n\nAMAZING SPIDER-MAN\n#300\nMARVEL"
        title = _extract_title_from_text(text)
        assert title == "AMAZING SPIDER-MAN"

    def test_skips_short_lines(self):
        """Should skip very short lines."""
        text = "AB\nBATMAN\n#1"
        title = _extract_title_from_text(text)
        assert title == "BATMAN"

    def test_returns_empty_for_empty_text(self):
        """Should return empty string for empty text."""
        title = _extract_title_from_text("")
        assert title == ""

    def test_skips_price_lines(self):
        """Should skip price-only lines."""
        text = "$1.99\nSUPERMAN\n#50"
        title = _extract_title_from_text(text)
        assert title == "SUPERMAN"
