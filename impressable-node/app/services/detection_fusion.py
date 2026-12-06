"""
Three-Way Detection Fusion Engine.

Merges detections from the three pipeline stages:
  Stage 1: YOLO + SAHI (backbone detector, high recall)
  Stage 2: VLM (verification + discovery)
  Stage 3: Clean cover diff (pixel-level ground truth)

Each detection gets a consensus score based on how many stages confirm it.
Consensus improves confidence and helps filter false positives.

The fusion process:
  1. Start with YOLO+VLM detections (already merged by premium_vlm.py)
  2. Match diff regions against existing detections (IoU-based)
  3. Add unmatched diff regions as new detections
  4. Apply consensus-based confidence adjustments
  5. Remove detections explicitly rejected by VLM
"""

import logging
import math
from typing import Any, Dict, List, Optional

from app.services.defect_class_relationships import (
    ADJACENT_CLASSES as SHARED_ADJACENT_CLASSES,
    family_key_for_class,
)
from app.services.trust_engine import AcceptanceConfig
from app.core.type_guards import is_strict_number

logger = logging.getLogger(__name__)


def _family_key(class_name: str) -> str:
    return family_key_for_class(class_name)


def _clean_diff_class_name(value: Any) -> str:
    normalized = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "edge_wear": "corner_wear",
        "edgewear": "corner_wear",
        "spine_tick": "spine_stress",
        "spine_ticks": "spine_stress",
    }
    normalized = aliases.get(normalized, normalized)
    return normalized or "surface_wear"


def _iou_xyxy(box_a: List[float], box_b: List[float]) -> float:
    """Compute IoU between two [x1, y1, x2, y2] bboxes."""
    xa = max(box_a[0], box_b[0])
    ya = max(box_a[1], box_b[1])
    xb = min(box_a[2], box_b[2])
    yb = min(box_a[3], box_b[3])

    inter = max(0, xb - xa) * max(0, yb - ya)
    area_a = max(0, box_a[2] - box_a[0]) * max(0, box_a[3] - box_a[1])
    area_b = max(0, box_b[2] - box_b[0]) * max(0, box_b[3] - box_b[1])
    union = area_a + area_b - inter

    return inter / max(union, 1e-6)


def _iou_xywh(box_a: List[float], box_b: List[float]) -> float:
    """Compute IoU between two [x, y, w, h] COCO-format bboxes."""
    a = [box_a[0], box_a[1], box_a[0] + box_a[2], box_a[1] + box_a[3]]
    b = [box_b[0], box_b[1], box_b[0] + box_b[2], box_b[1] + box_b[3]]
    return _iou_xyxy(a, b)


def _bbox_values(bbox: Any) -> List[float]:
    try:
        raw_values = list(bbox)[:4]
    except TypeError as exc:
        raise ValueError("bbox must be iterable") from exc
    if len(raw_values) != 4:
        raise ValueError("bbox must have four values")
    values = [float(value) for value in raw_values]
    if not all(math.isfinite(value) for value in values):
        raise ValueError("bbox values must be finite")
    return values


def _to_xywh(bbox: List[float], fmt: str = "auto") -> List[float]:
    """Normalize bbox to [x, y, w, h] COCO format.

    Handles both [x1, y1, x2, y2] and [x, y, w, h] inputs.
    Uses heuristic: if 3rd value > 1st, it's xyxy format.
    """
    values = _bbox_values(bbox)
    if fmt == "xyxy" or (fmt == "auto" and values[2] > values[0] * 2):
        # [x1, y1, x2, y2] → [x, y, w, h]
        return [values[0], values[1], values[2] - values[0], values[3] - values[1]]
    # Already xywh
    return list(values)


def _to_xyxy(bbox: List[float], fmt: str = "auto") -> List[float]:
    """Normalize bbox to [x1, y1, x2, y2] format.

    YOLO detections use [x, y, w, h]. Diff regions use [x1, y1, x2, y2].
    """
    values = _bbox_values(bbox)
    if fmt == "xywh":
        return [values[0], values[1], values[0] + values[2], values[1] + values[3]]
    if fmt == "auto":
        # Heuristic: if box[2] < box[0] or box[3] < box[1], it's width/height not coords
        if values[2] < values[0] or values[3] < values[1]:
            return [values[0], values[1], values[0] + values[2], values[1] + values[3]]
    return list(values)


class ThreeWayFusion:
    """Fuse detections from YOLO, VLM, and clean cover diff.

    Produces a consensus-scored defect inventory where each detection
    is annotated with which stages confirmed it.

    Thresholds are read from an :class:`AcceptanceConfig` instance so that
    the entire pipeline shares a single source of truth.  Pass a custom
    config to vary thresholds without editing constants.
    """

    # Confidence adjustments by consensus (not in AcceptanceConfig — these are
    # signal-combination logic, not acceptance policy).
    CONSENSUS_3_BOOST = 0.15    # All 3 stages agree
    CONSENSUS_2_BOOST = 0.10    # 2 stages agree
    LOW_CONF_PENALTY = 0.80     # Multiply for YOLO-only low-conf detections

    def __init__(self, config: Optional[AcceptanceConfig] = None) -> None:
        self._cfg = config or AcceptanceConfig()

    # Convenience properties so callers that read the old class-level names
    # still work without modification.
    @property
    def IOU_YOLO_DIFF(self) -> float:
        return self._cfg.iou_yolo_diff_match

    @property
    def IOU_YOLO_VLM(self) -> float:
        return self._cfg.iou_yolo_vlm_match

    @property
    def MIN_YOLO_ONLY_CONF(self) -> float:
        return self._cfg.min_yolo_only_conf

    @property
    def MIN_DIFF_ONLY_CONF(self) -> float:
        return self._cfg.min_diff_only_conf

    @property
    def VLM_NEGATIVE_ADJ_THRESHOLD(self) -> float:
        return self._cfg.vlm_negative_adj_threshold

    @property
    def STRONG_YOLO_CONF(self) -> float:
        return self._cfg.strong_yolo_conf

    @property
    def STRONG_M2F_QUALITY(self) -> float:
        return self._cfg.m2f_strong_quality

    # Adjacent plausible classes for VLM reclassification.
    # If VLM assigns a neighboring class, keep and relabel rather than reject.
    # Phase 0.5.3: keys/values are canonical 14-class names (see
    # app/core/taxonomy.py). The legacy `spine_split` / `staple_detached`
    # entries are gone — they're folded into spine_stress / staple_issue
    # via Taxonomy.from_legacy at any ingress that still receives those names.
    ADJACENT_CLASSES = SHARED_ADJACENT_CLASSES

    def fuse(
        self,
        yolo_vlm_detections: List[Dict[str, Any]],
        diff_detections: List[Dict[str, Any]],
        yolo_bbox_fmt: str = "xywh",
        diff_bbox_fmt: str = "xyxy",
    ) -> List[Dict[str, Any]]:
        """Merge detections from all stages with consensus scoring.

        Args:
            yolo_vlm_detections: Detections from Stage 1 (YOLO) already
                processed by Stage 2 (VLM). Each has 'source', 'confidence',
                'class_name', 'bbox', and optionally 'vlm_*' fields.
            diff_detections: Detections from Stage 3 (clean cover diff).
                Each has 'label', 'confidence', 'bbox', 'source'='clean_diff',
                and 'diff_stats'.
            yolo_bbox_fmt: Bbox format for YOLO detections ('xywh' or 'xyxy').
            diff_bbox_fmt: Bbox format for diff detections ('xyxy' or 'xywh').

        Returns:
            Unified detection list. Each detection has:
              - consensus_sources: list of confirming stages
              - consensus_count: number of confirming stages (0-3)
              - Original fields preserved
        """
        if not diff_detections:
            # No diff data — just annotate YOLO+VLM with source info
            annotated = self._annotate_yolo_vlm_only(yolo_vlm_detections)
            result, _, _ = self._filter_yolo_vlm_detections(annotated)
            return result

        if not yolo_vlm_detections:
            # No YOLO data — just return diff detections
            return self._annotate_diff_only(diff_detections, diff_bbox_fmt=diff_bbox_fmt)

        # Normalize diff bboxes to xyxy for matching
        diff_xyxy = []
        for dd in diff_detections:
            dd_copy = dict(dd)
            try:
                dd_copy["_bbox_xyxy"] = _to_xyxy(dd["bbox"], diff_bbox_fmt)
            except (KeyError, ValueError):
                logger.warning("Skipping malformed clean-diff bbox during fusion")
                continue
            diff_xyxy.append(dd_copy)

        # Normalize YOLO bboxes to xyxy for matching
        yolo_xyxy = []
        for yd in yolo_vlm_detections:
            yd_copy = dict(yd)
            try:
                yd_copy["_bbox_xyxy"] = _to_xyxy(yd["bbox"], yolo_bbox_fmt)
            except (KeyError, ValueError):
                logger.warning("Skipping malformed detector bbox during fusion")
                continue
            yolo_xyxy.append(yd_copy)

        # Track which diff regions matched a YOLO/VLM detection
        diff_matched = [False] * len(diff_xyxy)

        # ── Match YOLO/VLM detections against diff regions ──
        for yd in yolo_xyxy:
            sources = set()

            # Determine YOLO vs VLM source
            src = yd.get("source", "yolo")
            if src in (
                "yolo",
                "fused",
                "mask2former",
                # Premium pipeline Stage 1/1.5 source tags
                "bouncer",
                "classifier",
                "critical_override",
                "passthrough",
                "bouncer_no_gate",
            ):
                sources.add("yolo")
            if src == "vlm":
                sources.add("vlm")

            # Check VLM verification status
            if yd.get("vlm_verified") or yd.get("vlm_severity"):
                sources.add("vlm")

            # Match against diff regions
            best_diff_iou = 0.0
            best_diff_idx = -1
            best_any_iou = 0.0
            best_any_idx = -1
            yolo_family = _family_key(str(yd.get("class_name", "")))
            for j, dd in enumerate(diff_xyxy):
                if diff_matched[j]:
                    continue
                overlap = _iou_xyxy(yd["_bbox_xyxy"], dd["_bbox_xyxy"])
                if overlap > best_any_iou:
                    best_any_iou = overlap
                    best_any_idx = j
                diff_family = _family_key(
                    _clean_diff_class_name(dd.get("label") or dd.get("class_name"))
                )
                if diff_family != yolo_family:
                    continue
                if overlap > best_diff_iou:
                    best_diff_iou = overlap
                    best_diff_idx = j

            cross_family_match = False
            if best_diff_iou >= self.IOU_YOLO_DIFF and best_diff_idx >= 0:
                matched_idx = best_diff_idx
                matched_iou = best_diff_iou
            elif best_any_iou >= 0.60 and best_any_idx >= 0:
                matched_idx = best_any_idx
                matched_iou = best_any_iou
                cross_family_match = True
            else:
                matched_idx = -1
                matched_iou = 0.0

            if matched_idx >= 0:
                # Attach diff stats and matched IoU to the detection.
                # matched_diff_iou is read by TrustAssigner.compute_localization_agreement()
                # to assess cross-stage localization stability.
                diff_matched[matched_idx] = True
                dd = diff_xyxy[matched_idx]
                sources.add("clean_diff")
                yd["clean_diff_evidence"] = True
                yd["diff_stats"] = dd.get("diff_stats")
                yd["matched_diff_iou"] = round(matched_iou, 4)
                yd["matched_diff_class_name"] = _clean_diff_class_name(
                    dd.get("label") or dd.get("class_name")
                )
                if cross_family_match:
                    yd["clean_diff_cross_family_match"] = True

            source_order = ("yolo", "vlm", "clean_diff")
            yd["consensus_sources"] = [
                source for source in source_order if source in sources
            ] + sorted(sources - set(source_order))
            yd["consensus_count"] = len(sources)

            # Adjust confidence based on consensus
            yd["confidence"] = self._adjust_confidence(
                base_conf=yd.get("confidence", 0.5),
                consensus_count=len(sources),
                sources=sources,
            )

        # ── Add unmatched diff regions as new detections ──
        new_from_diff = []
        for j, dd in enumerate(diff_xyxy):
            if diff_matched[j]:
                continue

            # This diff region was not matched by any YOLO/VLM detection
            # → new defect discovered only by clean cover diff
            new_det = {
                "bbox": _to_xywh(dd["bbox"], diff_bbox_fmt),
                "confidence": dd.get("confidence", 0.5),
                "class_name": _clean_diff_class_name(dd.get("label") or dd.get("class_name")),
                "class_id": self._class_name_to_id(
                    _clean_diff_class_name(dd.get("label") or dd.get("class_name"))
                ),
                "source": "clean_diff",
                "consensus_sources": ["clean_diff"],
                "consensus_count": 1,
                "diff_stats": dd.get("diff_stats"),
                "severity": dd.get("severity"),
            }
            for key in ("view", "img_w", "img_h"):
                if dd.get(key) is not None:
                    new_det[key] = dd[key]
            if dd.get("bbox_space") is not None:
                new_det["bbox_space"] = "image_xywh"

            # Only keep diff-only detections above minimum confidence
            if new_det["confidence"] >= self.MIN_DIFF_ONLY_CONF:
                new_from_diff.append(new_det)

        # ── Apply consensus-based VLM fusion policy ──
        # Key rule: VLM alone should NOT override strong YOLO+M2F evidence.
        # Only reject when both VLM disagrees AND YOLO/M2F signals are weak.
        result, dropped, vlm_overruled = self._filter_yolo_vlm_detections(yolo_xyxy)

        # Add diff-only detections
        for dd in new_from_diff:
            dd.pop("_bbox_xyxy", None)
            result.append(dd)

        logger.info(
            "Three-way fusion: %d YOLO/VLM + %d diff -> %d fused "
            "(%d new from diff, %d dropped, %d vlm_overruled)",
            len(yolo_vlm_detections),
            len(diff_detections),
            len(result),
            len(new_from_diff),
            dropped,
            vlm_overruled,
        )

        return result

    def _adjust_confidence(
        self,
        base_conf: float,
        consensus_count: int,
        sources: set,
    ) -> float:
        """Adjust detection confidence based on consensus level."""
        if consensus_count >= 3:
            return max(base_conf, min(0.95, base_conf + self.CONSENSUS_3_BOOST))
        elif consensus_count == 2:
            return max(base_conf, min(0.90, base_conf + self.CONSENSUS_2_BOOST))
        elif consensus_count == 1:
            if "yolo" in sources and base_conf < 0.60:
                return base_conf * self.LOW_CONF_PENALTY
            return base_conf
        return base_conf

    def _annotate_yolo_vlm_only(
        self, detections: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Annotate YOLO+VLM detections when no diff data is available."""
        for d in detections:
            sources = set()
            src = d.get("source", "yolo")
            if src in (
                "yolo",
                "yolo_sahi",
                "detector",
                "rfdetr",
                "fused",
                "mask2former",
                # Premium pipeline Stage 1/1.5 source tags
                "bouncer",
                "classifier",
                "critical_override",
                "passthrough",
                "bouncer_no_gate",
            ):
                sources.add("yolo")
            if src == "vlm" or d.get("vlm_severity"):
                sources.add("vlm")

            d["consensus_sources"] = sorted(sources)
            d["consensus_count"] = len(sources)
            d["confidence"] = self._adjust_confidence(
                base_conf=d.get("confidence", 0.5),
                consensus_count=len(sources),
                sources=sources,
            )
        return detections

    def _filter_yolo_vlm_detections(
        self,
        detections: List[Dict[str, Any]],
    ) -> tuple[List[Dict[str, Any]], int, int]:
        result: List[Dict[str, Any]] = []
        dropped = 0
        vlm_overruled = 0
        for yd in detections:
            vlm_adj = yd.get(
                "vlm_confidence_adjustment",
                yd.get("confidence_adjustment", 0.0),
            )
            vlm_says_no = (
                yd.get("vlm_rejected")
                or (
                    is_strict_number(vlm_adj)
                    and vlm_adj < self.VLM_NEGATIVE_ADJ_THRESHOLD
                )
            )

            if vlm_says_no:
                yolo_conf_orig = yd.get("yolo_confidence", yd.get("confidence", 0.0))
                m2f_quality = yd.get("mask_quality_score", 0.0) or 0.0
                yolo_strong = yolo_conf_orig >= self.STRONG_YOLO_CONF
                m2f_strong = m2f_quality >= self.STRONG_M2F_QUALITY

                if yolo_strong or m2f_strong:
                    yd["vlm_disagreement"] = True
                    yd["priority"] = "medium"
                    vlm_overruled += 1
                    logger.debug(
                        "VLM overruled by consensus: %s conf=%.2f m2f_q=%.2f adj=%.2f",
                        yd.get("class_name"),
                        yolo_conf_orig,
                        m2f_quality,
                        vlm_adj if is_strict_number(vlm_adj) else 0.0,
                    )
                else:
                    dropped += 1
                    continue

            if (
                yd.get("consensus_count") == 1
                and "yolo" in yd.get("consensus_sources", [])
                and yd.get("confidence", 0.0) < self.MIN_YOLO_ONLY_CONF
            ):
                dropped += 1
                continue

            yd.pop("_bbox_xyxy", None)
            result.append(yd)
        return result, dropped, vlm_overruled

    def _annotate_diff_only(
        self,
        detections: List[Dict[str, Any]],
        *,
        diff_bbox_fmt: str = "xyxy",
    ) -> List[Dict[str, Any]]:
        """Convert diff detections to unified format when no YOLO data."""
        result = []
        for dd in detections:
            try:
                bbox = _to_xywh(dd["bbox"], diff_bbox_fmt)
            except (KeyError, ValueError):
                logger.warning("Skipping malformed diff-only bbox during fusion")
                continue
            det = {
                "bbox": bbox,
                "confidence": dd.get("confidence", 0.5),
                "class_name": _clean_diff_class_name(dd.get("label") or dd.get("class_name")),
                "class_id": self._class_name_to_id(
                    _clean_diff_class_name(dd.get("label") or dd.get("class_name"))
                ),
                "source": "clean_diff",
                "consensus_sources": ["clean_diff"],
                "consensus_count": 1,
                "diff_stats": dd.get("diff_stats"),
                "severity": dd.get("severity"),
            }
            for key in ("view", "img_w", "img_h"):
                if dd.get(key) is not None:
                    det[key] = dd[key]
            if dd.get("bbox_space") is not None:
                det["bbox_space"] = "image_xywh"
            if det["confidence"] >= self.MIN_DIFF_ONLY_CONF:
                result.append(det)
        return result

    @staticmethod
    def _class_name_to_id(class_name: str) -> int:
        """Map class name to canonical class_id (14-class taxonomy).

        Phase 0.5.3 refactor: was a 16-class hardcoded map with inline
        aliases; now layers responsibility:

          1. Already canonical → `Taxonomy.id_for(name)`.
          2. Documented legacy fold (`spine_split`, `staple_detached`) →
             `Taxonomy.from_legacy(name)` → canonical id.
          3. VLM-output synonym / subtype (`spine_tick`, `water_stain`,
             `edge_wear`, etc.) → `defect_normalization.normalize_defect_type`
             → canonical id.
          4. Unknown → fallback to `surface_wear` (id 6) with a warning.
             Matches pre-refactor default behavior; fusion is a runtime
             hot path that shouldn't crash on unexpected labels.
        """
        from app.core.taxonomy import Taxonomy, TaxonomyError
        from app.core.defect_normalization import normalize_defect_type

        # 1) Already canonical
        try:
            return Taxonomy.id_for(class_name)
        except TaxonomyError:
            pass

        # 2) Documented legacy fold (spine_split, staple_detached)
        try:
            canonical = Taxonomy.from_legacy(class_name)
            return Taxonomy.id_for(canonical)
        except TaxonomyError:
            pass

        # 3) VLM-output synonym / subtype normalization
        normalized = normalize_defect_type(class_name)
        if normalized != class_name.lower():
            try:
                return Taxonomy.id_for(normalized)
            except TaxonomyError:
                pass

        # 4) Unknown — fallback with warning
        logger.warning(
            "_class_name_to_id: unknown class %r, defaulting to surface_wear (id=6). "
            "If this is a real class, add it to Taxonomy or defect_normalization.",
            class_name,
        )
        return Taxonomy.id_for("surface_wear")
