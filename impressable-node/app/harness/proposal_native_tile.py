"""Deterministic proposal-anchored native source tiles.

This module is deliberately independent of detector implementation. Training
and harness inference both call these functions so a resolver sees identical
384x384 source windows for the same canonical image bytes and absolute proposal
box. Source pixels are copied 1:1; only unavailable border pixels are padded.
"""

from __future__ import annotations

import math
from typing import Any, Sequence


NATIVE_TILE_SIZE = 384
NATIVE_TILE_FILL_RGB = (124, 116, 104)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def proposal_native_tile_geometry(
    image_size: Sequence[int],
    bbox_xywh: Sequence[float],
    *,
    tile_size: int = NATIVE_TILE_SIZE,
) -> dict[str, Any]:
    """Return the exact proposal-anchored tile geometry.

    Args:
        image_size: ``(width, height)`` of the canonical source image.
        bbox_xywh: Absolute-pixel COCO proposal box ``[x, y, width, height]``.
        tile_size: Square output size. The Stage 6 contract fixes this at 384.

    Axes large enough for the tile are shifted to remain fully inside the
    source. Smaller axes retain the entire source and neutral-pad only the
    unavailable border area.
    """

    _require(len(image_size) == 2, "native tile image size must have two values")
    _require(len(bbox_xywh) == 4, "native tile proposal must have four values")
    width, height = (int(image_size[0]), int(image_size[1]))
    _require(width > 0 and height > 0, "native tile source dimensions must be positive")
    _require(tile_size > 0, "native tile size must be positive")
    x, y, box_width, box_height = map(float, bbox_xywh)
    _require(
        all(math.isfinite(value) for value in (x, y, box_width, box_height)),
        "native tile proposal contains a non-finite value",
    )
    _require(box_width > 0.0 and box_height > 0.0, "native tile proposal is degenerate")
    center_x = max(0.0, min(float(width), x + box_width / 2.0))
    center_y = max(0.0, min(float(height), y + box_height / 2.0))

    def axis_window(center: float, extent: int) -> tuple[int, int]:
        start = int(math.floor(center - tile_size / 2.0))
        if extent >= tile_size:
            start = max(0, min(extent - tile_size, start))
        else:
            start = max(extent - tile_size, min(0, start))
        return start, start + tile_size

    left, right = axis_window(center_x, width)
    top, bottom = axis_window(center_y, height)
    source_left = max(0, left)
    source_top = max(0, top)
    source_right = min(width, right)
    source_bottom = min(height, bottom)
    padding = {
        "left": source_left - left,
        "top": source_top - top,
        "right": right - source_right,
        "bottom": bottom - source_bottom,
    }
    raw_proposal_xyxy = [x, y, x + box_width, y + box_height]
    source_clipped_proposal_xyxy = [
        max(0.0, min(float(width), raw_proposal_xyxy[0])),
        max(0.0, min(float(height), raw_proposal_xyxy[1])),
        max(0.0, min(float(width), raw_proposal_xyxy[2])),
        max(0.0, min(float(height), raw_proposal_xyxy[3])),
    ]
    _require(
        source_clipped_proposal_xyxy[2] > source_clipped_proposal_xyxy[0]
        and source_clipped_proposal_xyxy[3] > source_clipped_proposal_xyxy[1],
        "native tile proposal does not overlap the source image",
    )
    raw_proposal_in_tile = [
        x - left,
        y - top,
        x + box_width - left,
        y + box_height - top,
    ]
    proposal_in_tile = [
        source_clipped_proposal_xyxy[0] - left,
        source_clipped_proposal_xyxy[1] - top,
        source_clipped_proposal_xyxy[2] - left,
        source_clipped_proposal_xyxy[3] - top,
    ]
    proposal_fully_contained = (
        proposal_in_tile[0] >= 0.0
        and proposal_in_tile[1] >= 0.0
        and proposal_in_tile[2] <= tile_size
        and proposal_in_tile[3] <= tile_size
    )
    _require(right - left == tile_size and bottom - top == tile_size, "native tile geometry drifted")
    _require(
        (source_right - source_left) + padding["left"] + padding["right"] == tile_size,
        "native tile horizontal coverage drifted",
    )
    _require(
        (source_bottom - source_top) + padding["top"] + padding["bottom"] == tile_size,
        "native tile vertical coverage drifted",
    )
    _require(
        proposal_in_tile[2] > 0
        and proposal_in_tile[3] > 0
        and proposal_in_tile[0] < tile_size
        and proposal_in_tile[1] < tile_size,
        "native tile does not contain the proposal",
    )
    return {
        "requested_xyxy_pixels": [left, top, right, bottom],
        "source_intersection_xyxy_pixels": [
            source_left,
            source_top,
            source_right,
            source_bottom,
        ],
        "padding_pixels": padding,
        "proposal_raw_xyxy_pixels_in_source": raw_proposal_xyxy,
        "proposal_source_clipped_xyxy_pixels": source_clipped_proposal_xyxy,
        "proposal_clipped_by_source": raw_proposal_xyxy != source_clipped_proposal_xyxy,
        "proposal_raw_xyxy_pixels_in_tile": raw_proposal_in_tile,
        "proposal_xyxy_pixels_in_tile": proposal_in_tile,
        "proposal_xyxy_normalized_in_tile": [value / tile_size for value in proposal_in_tile],
        "proposal_fully_contained": proposal_fully_contained,
        "proposal_truncated_by_tile": not proposal_fully_contained,
        "output_width": tile_size,
        "output_height": tile_size,
        "neutral_fill_rgb": list(NATIVE_TILE_FILL_RGB),
        "geometric_resampling": "none",
    }


def extract_proposal_native_tile(
    image: Any,
    bbox_xywh: Sequence[float],
    *,
    tile_size: int = NATIVE_TILE_SIZE,
) -> tuple[Any, dict[str, Any]]:
    """Copy a proposal-anchored native tile from a PIL image without resize."""

    from PIL import Image

    geometry = proposal_native_tile_geometry(image.size, bbox_xywh, tile_size=tile_size)
    source_box = tuple(geometry["source_intersection_xyxy_pixels"])
    padding = geometry["padding_pixels"]
    tile = Image.new("RGB", (tile_size, tile_size), NATIVE_TILE_FILL_RGB)
    tile.paste(image.crop(source_box), (int(padding["left"]), int(padding["top"])))
    _require(tile.size == (tile_size, tile_size), "native tile output size drifted")
    return tile, geometry
