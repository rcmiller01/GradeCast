"""Spine side for back_flat from the v2 text-orientation gate.

Behind ``SPINE_SIDE_FROM_GATE`` (default off). Today back_flat assumes the binding is
on image-right, which is right for an upright back cover and wrong for one captured
upside down (binding on image-left). With the flag on, the v2 gate (RapidOCR
detection + recognition, direction classifier off; ported unchanged from the
2026-11-06 gate replay) reads the back as captured: rotated_180 puts the spine zone
on image-left; upright or abstain keeps image-right. The image is never rotated and
no other view or detector changes.
"""

from __future__ import annotations

import io
import os
import re
import threading
import time
from typing import Any, Dict

import numpy as np
from PIL import Image

SPINE_SIDE_FROM_GATE_ENV = "SPINE_SIDE_FROM_GATE"
POLICY_VERSION = "spine_side_gate.v1"

# v2 gate constants (unchanged)
_REC_SCORE_MIN = 0.90
_LINE_ASPECT = 1.5
_MIN_CHARS = 30
_MIN_MARGIN = 0.5

_engine = None
_engine_lock = threading.Lock()


def spine_side_from_gate_enabled() -> bool:
    return os.getenv(SPINE_SIDE_FROM_GATE_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def _ocr():
    global _engine
    with _engine_lock:
        if _engine is None:
            from rapidocr import RapidOCR

            _engine = RapidOCR(params={"Global.use_cls": False})
    return _engine


def _gate_input(image: Image.Image) -> Image.Image:
    """The v2 gate's own input: detector working copy, JPEG q95 round trip."""
    from app.services.premium_pipeline import PhotoValidator

    working, _ = PhotoValidator.detector_working_copy(image.convert("RGB"))
    buf = io.BytesIO()
    working.save(buf, "JPEG", quality=95)
    buf.seek(0)
    with Image.open(buf) as decoded:
        return decoded.convert("RGB")


def _evidence(arr: np.ndarray) -> tuple[int, int]:
    result = _ocr()(arr, use_cls=False)
    horizontal = vertical = 0
    boxes = result.boxes if result.boxes is not None else []
    for box, text, score in zip(boxes, result.txts or [], result.scores or []):
        if score < _REC_SCORE_MIN:
            continue
        box = np.asarray(box, dtype=float)
        width = float(np.linalg.norm(box[1] - box[0]))
        height = float(np.linalg.norm(box[2] - box[1]))
        chars = len(re.sub(r"[^0-9A-Za-z]", "", text))
        if width >= _LINE_ASPECT * height:
            horizontal += chars
        elif height >= _LINE_ASPECT * width:
            vertical += chars
    return horizontal, vertical


def read_gate(image: Image.Image) -> Dict[str, Any]:
    """v2 gate on the image as captured: upright / rotated_180 / abstain and its evidence."""
    started = time.perf_counter()
    arr = np.array(_gate_input(image))
    e0, v0 = _evidence(arr)
    e180, v180 = _evidence(np.ascontiguousarray(arr[::-1, ::-1]))
    total = e0 + e180
    margin = (e180 - e0) / total if total else 0.0
    if max(v0, v180) >= total:
        decision = "abstain"
    elif total >= _MIN_CHARS and margin >= _MIN_MARGIN:
        decision = "rotated_180"
    elif total >= _MIN_CHARS and margin <= -_MIN_MARGIN:
        decision = "upright"
    else:
        decision = "abstain"
    return {"e0": e0, "e180": e180, "v0": v0, "v180": v180, "total": total,
            "margin": round(margin, 4), "decision": decision,
            "elapsed_s": round(time.perf_counter() - started, 3), "policy": POLICY_VERSION}


def spine_edge_for(read: Dict[str, Any], default_edge: str) -> tuple[str, str]:
    """(edge, source): image-left only on a rotated_180 read; otherwise today's edge."""
    if read.get("decision") == "rotated_180":
        return "left", "gate"
    return default_edge, "default"
