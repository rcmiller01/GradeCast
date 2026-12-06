from app.core.bbox import bbox_to_normalized
from app.core.roi import RoiRegion, get_roi_slice, translate_roi_bbox_to_canvas


def test_roi_slices_no_overlap():
    # Top Left (0-0.5, 0-0.5)
    tl = get_roi_slice(RoiRegion.TL, overlap=0.0)
    assert tl == (0.0, 0.0, 0.5, 0.5)

    # Top Right (0.5-1.0, 0-0.5)
    tr = get_roi_slice(RoiRegion.TR, overlap=0.0)
    assert tr == (0.5, 0.0, 1.0, 0.5)

    # Bottom Left (0-0.5, 0.5-1.0)
    bl = get_roi_slice(RoiRegion.BL, overlap=0.0)
    assert bl == (0.0, 0.5, 0.5, 1.0)

    # Bottom Right (0.5-1.0, 0.5-1.0)
    br = get_roi_slice(RoiRegion.BR, overlap=0.0)
    assert br == (0.5, 0.5, 1.0, 1.0)


def test_roi_slices_with_overlap():
    overlap = 0.1
    # TL should extend to 0.6
    tl = get_roi_slice(RoiRegion.TL, overlap=overlap)
    assert tl[2] == 0.5 + overlap
    assert tl[3] == 0.5 + overlap

    # TR should start at 0.4
    tr = get_roi_slice(RoiRegion.TR, overlap=overlap)
    assert tr[0] == 0.5 - overlap


def test_full_slice():
    full = get_roi_slice(RoiRegion.FULL)
    assert full == (0.0, 0.0, 1.0, 1.0)


def test_bbox_translation():
    # Detect something in the center of TL quadrant
    # TL is 0-0.5. Center of TL is 0.25, 0.25.
    # If we have a bbox in TL-space at 0.5, 0.5 (center of crop),
    # it should map to 0.25, 0.25 in canvas space.

    # Let's verify math:
    # TL slice: 0,0 to 0.5,0.5 (w=0.5, h=0.5)
    # ROI bbox: 0.5, 0.5, 0.6, 0.6 (center-ish of crop)
    # Canvas x = 0 + (0.5 * 0.5) = 0.25

    roi_bbox = (0.5, 0.5, 0.6, 0.6)
    canvas_bbox = translate_roi_bbox_to_canvas(roi_bbox, RoiRegion.TL, overlap=0.0)

    assert canvas_bbox[0] == 0.25
    assert canvas_bbox[1] == 0.25
    assert canvas_bbox[2] == 0.3
    assert canvas_bbox[3] == 0.3


def test_bbox_translation_with_overlap():
    # TR with overlap 0.1
    # Slice: x=0.4 to 1.0 (w=0.6), y=0 to 0.6 (h=0.6)
    # If we find something at 0,0 in this crop, it should be at 0.4, 0 in canvas

    roi_bbox = (0.0, 0.0, 0.1, 0.1)
    canvas_bbox = translate_roi_bbox_to_canvas(roi_bbox, RoiRegion.TR, overlap=0.1)

    # Slice x1 = 0.4 (0.5 - 0.1)
    assert canvas_bbox[0] == 0.4
    assert canvas_bbox[1] == 0.0
