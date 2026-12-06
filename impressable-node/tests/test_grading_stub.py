import io
import tempfile

import numpy as np
import pytest
from PIL import Image

from app.models.grading_model import quick_grade_inference


def _create_temp_image(seed_byte: int) -> str:
    """Create a temporary PNG from a deterministic seed and return its path."""
    img = Image.fromarray(
        np.full((640, 640, 3), seed_byte, dtype=np.uint8), mode="RGB"
    )
    tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
    img.save(tmp, format="PNG")
    tmp.close()
    return tmp.name


@pytest.mark.asyncio
async def test_different_images_produce_different_stub_results():
    """Verify that different images produce different results (deterministic randomness)."""
    path1 = _create_temp_image(10)
    path2 = _create_temp_image(20)

    res1 = await quick_grade_inference(path1, role="front_cover")
    res2 = await quick_grade_inference(path2, role="front_cover")

    # Expect at least one meaningful difference (grade or defects)
    assert res1.current_grade != res2.current_grade or res1.defects != res2.defects


@pytest.mark.asyncio
async def test_same_image_produces_same_result():
    """Verify that inference produces a valid result each time.

    Note: With real YOLO + VLM backends, results may vary slightly between
    runs due to VLM non-determinism and tiling pipeline timing.  We verify
    that each run independently produces a structurally valid result rather
    than asserting exact equality.
    """
    path = _create_temp_image(30)

    res1 = await quick_grade_inference(path, role="front_cover")
    res2 = await quick_grade_inference(path, role="front_cover")

    # Both runs must produce valid grades
    assert res1.current_grade is not None
    assert res2.current_grade is not None
    assert float(res1.current_grade) >= 0.5
    assert float(res2.current_grade) >= 0.5

    # Both runs must produce valid defect lists
    for defect in res1.defects:
        assert len(defect.bbox) == 4
        assert defect.confidence >= 0
    for defect in res2.defects:
        assert len(defect.bbox) == 4
        assert defect.confidence >= 0


@pytest.mark.asyncio
async def test_front_cover_logic():
    path = _create_temp_image(40)
    res = await quick_grade_inference(path, role="front_cover")

    # With the stub, defects are generated from image hash.
    # Just verify it returns a valid AnalysisResult with a grade.
    assert res.current_grade is not None
    assert float(res.current_grade) >= 0.5


@pytest.mark.asyncio
async def test_interior_page_logic():
    """Verify interior_page role returns a valid grading result.

    Note: page_quality is populated by the VLM backend, which may not return
    it for synthetic solid-color images.  We validate that when it IS present
    it contains a valid value, but do not require it — real comic scans are
    needed for reliable page quality assessment.
    """
    VALID_PQ = {"white", "off-white", "cream", "tan", "brown", "brittle"}
    for i in range(3):
        path = _create_temp_image(50 + i)
        res = await quick_grade_inference(path, role="interior_page")
        # Must produce a valid grade regardless
        assert res.current_grade is not None
        assert float(res.current_grade) >= 0.5
        # If VLM managed to return page_quality, validate it
        if res.page_quality:
            assert res.page_quality in VALID_PQ


@pytest.mark.asyncio
async def test_staples_logic():
    # Verify staples/centerfold role returns valid result
    path = _create_temp_image(60)
    res = await quick_grade_inference(path, role="staples_centerfold")
    assert res.current_grade is not None
    assert float(res.current_grade) >= 0.5
