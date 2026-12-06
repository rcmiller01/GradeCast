"""Shadow of the same-photo merge rules (the same-photo box merging plan, 14 Nov 2026).

Robert, 14 Nov 2026: "Yes, shadow first". Measured on the live audits, the one merge that fits
today's reading (a spine box's band comes from the ticks counted in it, 13 Nov) is a spine box sitting
inside a longer spine run. A tear or any other kind inside a run is usually its own defect, so it is
only suggested as "same as" the run.

This module only *records* what the rules would do. It never changes a defect: nothing is hidden,
marked duplicate, regrown or regraded. ``merge_locked_same_view`` and its owner rule of 2026-10-11 ("a
tick never joins a run") are untouched.

Rule 1 (fold): a spine box with at least ``FOLD_MIN_INSIDE_SHARE`` of its area inside a spine run on
the same photo, the run at least as large. It folds into the outermost such run, so a fold never
points at a box that is itself folded.
Rule 2 (suggest): a box of any other kind with that share inside a spine run; the suggested "same as"
is the outermost run containing it.
"""

from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.models.premium import DefectEvidence, ViewSlot
from app.services.premium_pipeline import _spine_shape

SAME_PHOTO_MERGE_SHADOW_POLICY = "same_photo_merge_shadow.v1"
FOLD_MIN_INSIDE_SHARE = 0.8
_SPINE_FAMILIES = {"spine_issue", "spine_stress", "spine_split"}


def _family(defect: DefectEvidence) -> str:
    return str(getattr(defect.defect_type, "value", defect.defect_type) or "").strip().lower()


def _area(box: Sequence[float]) -> float:
    return max(0.0, float(box[2])) * max(0.0, float(box[3]))


def _inside_share(inner: Sequence[float], outer: Sequence[float]) -> float:
    """Share of ``inner``'s area (x, y, w, h) that lies inside ``outer``."""
    area = _area(inner)
    if area <= 0:
        return 0.0
    ix = max(0.0, min(inner[0] + inner[2], outer[0] + outer[2]) - max(inner[0], outer[0]))
    iy = max(0.0, min(inner[1] + inner[3], outer[1] + outer[3]) - max(inner[1], outer[1]))
    return (ix * iy) / area


def _outermost_run(
    defect: DefectEvidence,
    runs: List[DefectEvidence],
) -> Optional[Tuple[DefectEvidence, float]]:
    """The largest run on the same photo that holds enough of ``defect``, with that share."""
    best: Optional[Tuple[DefectEvidence, float]] = None
    for run in runs:
        if run.id == defect.id or run.view != defect.view:
            continue
        if _area(run.bbox) < _area(defect.bbox):
            continue
        share = _inside_share(defect.bbox, run.bbox)
        if share < FOLD_MIN_INSIDE_SHARE:
            continue
        if best is None or _area(run.bbox) > _area(best[0].bbox):
            best = (run, share)
    return best


def same_photo_merge_shadow(
    all_defects: Sequence[DefectEvidence],
    view_sizes: Optional[Dict[ViewSlot, Tuple[int, int]]] = None,
) -> Dict[str, Any]:
    """What the fold (rule 1) and the suggested links (rule 2) would do. Changes nothing."""
    active = [d for d in all_defects if not d.is_duplicate and len(d.bbox) >= 4]

    def size_of(defect: DefectEvidence) -> Optional[Tuple[float, float]]:
        size = (view_sizes or {}).get(defect.view)
        if size and size[0] > 0 and size[1] > 0:
            return float(size[0]), float(size[1])
        return None

    runs = [
        d for d in active
        if _family(d) in _SPINE_FAMILIES and _spine_shape(d, size_of(d)) == "run"
    ]
    # Only runs that do not themselves sit inside a larger run are targets, so nothing chains.
    roots = [run for run in runs if _outermost_run(run, runs) is None]

    folds: List[Dict[str, Any]] = []
    suggestions: List[Dict[str, Any]] = []
    for defect in active:
        found = _outermost_run(defect, roots)
        if found is None:
            continue
        run, share = found
        if _family(defect) in _SPINE_FAMILIES:
            folds.append({
                "view": defect.view.value,
                "folded_id": defect.id,
                "into_id": run.id,
                "inside_share": round(share, 4),
            })
        else:
            suggestions.append({
                "view": defect.view.value,
                "defect_id": defect.id,
                "defect_type": _family(defect),
                "suggested_same_as_id": run.id,
                "inside_share": round(share, 4),
            })
    return {
        "policy": SAME_PHOTO_MERGE_SHADOW_POLICY,
        "mode": "shadow",
        "min_inside_share": FOLD_MIN_INSIDE_SHARE,
        "spine_fold_count": len(folds),
        "same_as_suggestion_count": len(suggestions),
        "spine_folds": folds,
        "same_as_suggestions": suggestions,
    }
