"""Edge-snap correction of the dominant cover quadrilateral."""

import asyncio

import numpy as np
import pytest
from PIL import Image, ImageDraw

from app.models.premium import ViewSlot
from app.services import cover_footprint as cf

TRUE = [(150, 100), (850, 120), (880, 1150), (120, 1130)]


def _photo():
    img = Image.new("RGB", (1000, 1300), (60, 40, 30))
    draw = ImageDraw.Draw(img)
    draw.polygon(TRUE, fill=(225, 220, 205))
    return img


def test_edge_snap_moves_a_swallowed_corner_back_and_keeps_good_ones():
    wrong = [list(TRUE[0]), list(TRUE[1]), [990, 1250], list(TRUE[3])]
    fixed = cf._edge_snapped_polygon(_photo(), wrong)
    errors = [float(np.linalg.norm(np.float32(a) - np.float32(b))) for a, b in zip(fixed, TRUE)]
    assert errors[2] < 6
    assert errors[0] == 0 and errors[1] == 0 and errors[3] == 0


def test_resolve_uses_edge_snap_only_when_enabled(monkeypatch):
    wrong = [list(TRUE[0]), list(TRUE[1]), [990, 1250], list(TRUE[3])]
    monkeypatch.setattr(cf, "_dominant_image_quadrilateral", lambda image: (wrong, "dominant_outer_quadrilateral"))
    service = cf.CoverFootprintService()

    def resolve():
        return asyncio.run(service.resolve(image=_photo(), image_path=None, view=ViewSlot.FRONT_FLAT))

    monkeypatch.delenv("PREMIUM_COVER_EDGE_SNAP", raising=False)
    off = resolve()
    monkeypatch.setenv("PREMIUM_COVER_EDGE_SNAP", "true")
    on = resolve()
    assert off.polygon_xy[2] == pytest.approx([990, 1250])
    assert on.reason.endswith("+edge_snap")
    assert np.linalg.norm(np.float32(on.polygon_xy[2]) - np.float32(TRUE[2])) < 6


def test_edge_snap_gives_the_same_corners_at_a_quarter_of_the_resolution():
    wrong = [list(TRUE[0]), list(TRUE[1]), [990, 1250], list(TRUE[3])]
    full = cf._edge_snapped_polygon(_photo(), wrong)
    small_photo = _photo().resize((250, 325))
    small = cf._edge_snapped_polygon(small_photo, [[v / 4 for v in point] for point in wrong])
    # Same tolerance at both sizes: 2.5% of the cover height (~1030 px full-size).
    tolerance = 0.025 * 1030
    for corrected in (np.float32(full), np.float32(small) * 4):
        errors = np.linalg.norm(corrected - np.float32(TRUE), axis=1)
        assert errors.max() < tolerance


def test_outline_trusted_on_a_cover_lying_on_a_plain_background():
    assert cf.outline_trusted(_photo(), [list(p) for p in TRUE])


def test_outline_not_trusted_on_a_full_bleed_cover():
    rng = np.random.default_rng(3)
    art = Image.fromarray(rng.integers(0, 255, (1300, 1000, 3), dtype=np.uint8))
    inner = [[250, 200], [760, 230], [790, 1050], [220, 1020]]
    assert not cf.outline_trusted(art, inner)


def test_outline_not_trusted_when_it_sits_inside_the_cover():
    inner_frame = [[260, 230], [740, 245], [770, 1030], [240, 1015]]
    assert not cf.outline_trusted(_photo(), inner_frame)
