"""Confidence and geometry sanity filters for detector proposals."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Dict, List

from app.services.defect_class_relationships import normalize_class_name


EDGE_BORDER_SANITY_POLICY = "edge_border_sanity"
LOCALIZED_FULL_COVER_REJECT_CLASSES = frozenset(
    {
        "corner_wear",
        "crease_bend",
        "missing_piece",
        "spine_issue",
        "spine_stress",
        "staple_detached",
        "staple_issue",
        "tape",
        "tear_chip",
        "writing_marking",
    }
)


@dataclass(frozen=True)
class ProposalSanityFilterConfig:
    """Class-aware filter settings calibrated from Stage 2 cached sweeps."""

    policy_name: str = EDGE_BORDER_SANITY_POLICY
    enabled: bool = True
    default_floor: float = 0.06
    class_floors: Mapping[str, float] = field(
        default_factory=lambda: {
            "corner_wear": 0.06,
            "crease_bend": 0.09,
            "detached_cover": 0.07,
            "spine_issue": 0.06,
            "spine_stress": 0.06,
            "staple_issue": 0.10,
            "tear_chip": 0.08,
        }
    )
    full_cover_area: float = 0.45
    full_cover_span: float = 0.88
    full_cover_reject_classes: frozenset[str] = LOCALIZED_FULL_COVER_REJECT_CLASSES
    unmasked_large_reject_classes: frozenset[str] = LOCALIZED_FULL_COVER_REJECT_CLASSES
    unmasked_large_area: float = 0.25
    edge_band: float = 0.08
    border_strip_min_width: float = 0.18
    border_strip_max_thickness: float = 0.05
    border_strip_min_conf_by_class: Mapping[str, float] = field(
        default_factory=lambda: {
            "crease_bend": 0.12,
            "tear_chip": 0.20,
        }
    )
    reject_border_strip_classes: frozenset[str] = frozenset({"corner_wear"})
    class_max_area_frac: Mapping[str, float] = field(
        default_factory=lambda: {
            "corner_wear": 0.015,
            "tear_chip": 0.018,
        }
    )


def current_harness_sanity_filter_config(
    *,
    enabled: bool,
) -> ProposalSanityFilterConfig:
    """Return a recall-safe policy for the current RF-DETR/YOLO harness stack.

    Cached Stage 2 sweeps showed tear_chip border-strip filtering was useful for
    Cascade/M2F candidates, but the current RF-DETR tear_chip specialist uses
    border-touching strips for real edge tears. Keep that stricter rule out of
    the live harness path until a larger audit review proves it is safe there.
    """

    return ProposalSanityFilterConfig(
        enabled=enabled,
        border_strip_min_conf_by_class={
            "crease_bend": 0.12,
        },
        class_max_area_frac={
            "corner_wear": 0.015,
        },
    )


@dataclass
class ProposalSanityFilterStats:
    enabled: bool = True
    policy_name: str = EDGE_BORDER_SANITY_POLICY
    raw_detections: int = 0
    kept_detections: int = 0
    rejected_detections: int = 0
    reason_counts: Counter[str] = field(default_factory=Counter)
    class_reason_counts: dict[str, Counter[str]] = field(
        default_factory=lambda: defaultdict(Counter)
    )

    def as_dict(self) -> Dict[str, Any]:
        reject_rate = self.rejected_detections / max(self.raw_detections, 1)
        return {
            "enabled": self.enabled,
            "policy_name": self.policy_name,
            "raw_detections": self.raw_detections,
            "kept_detections": self.kept_detections,
            "rejected_detections": self.rejected_detections,
            "reject_rate": round(reject_rate, 4),
            "reason_counts": dict(self.reason_counts.most_common()),
            "class_reason_counts": {
                class_name: dict(counter.most_common())
                for class_name, counter in sorted(self.class_reason_counts.items())
            },
        }


def apply_edge_border_sanity_filter(
    detections: Iterable[Mapping[str, Any]],
    *,
    image_size: tuple[int, int],
    config: ProposalSanityFilterConfig | None = None,
) -> tuple[List[Dict[str, Any]], ProposalSanityFilterStats]:
    """Reject off-book edge/border proposals without using proposal-count caps."""

    if config is None:
        config = ProposalSanityFilterConfig()

    stats = ProposalSanityFilterStats(
        enabled=config.enabled,
        policy_name=config.policy_name,
    )
    output: List[Dict[str, Any]] = []
    for raw in detections:
        detection = dict(raw)
        stats.raw_detections += 1
        if not config.enabled:
            output.append(detection)
            continue

        reasons = edge_border_sanity_reasons(
            detection,
            image_size=image_size,
            config=config,
        )
        class_name = normalize_class_name(str(detection.get("class_name") or "unknown"))
        if reasons:
            stats.rejected_detections += 1
            for reason in reasons:
                stats.reason_counts[reason] += 1
                stats.class_reason_counts[class_name][reason] += 1
            continue

        detection["proposal_sanity_filter"] = config.policy_name
        output.append(detection)

    stats.kept_detections = len(output)
    return output, stats


def edge_border_sanity_reasons(
    detection: Mapping[str, Any],
    *,
    image_size: tuple[int, int],
    config: ProposalSanityFilterConfig | None = None,
) -> list[str]:
    """Return rejection reasons for one detection under the sanity policy."""

    if config is None:
        config = ProposalSanityFilterConfig()

    class_name = normalize_class_name(str(detection.get("class_name") or ""))
    confidence = _float_value(detection.get("confidence"))
    features = _bbox_features(detection, image_size, config)
    reasons: list[str] = []

    floor = config.class_floors.get(class_name, config.default_floor)
    if confidence < floor:
        reasons.append("below_adjusted_floor")

    if (
        class_name in config.full_cover_reject_classes
        and features["full_cover_like"]
    ):
        reasons.append("full_cover_like")
    if (
        class_name in config.unmasked_large_reject_classes
        and not detection.get("mask_rle")
        and features["area_frac"] > config.unmasked_large_area
    ):
        reasons.append("unmasked_large_box")

    class_max_area = config.class_max_area_frac.get(class_name)
    if class_max_area is not None and features["area_frac"] > class_max_area:
        reasons.append("class_area_too_large")

    if features["border_strip"]:
        if class_name in config.reject_border_strip_classes:
            reasons.append("class_border_strip")
        else:
            strip_floor = config.border_strip_min_conf_by_class.get(class_name)
            if strip_floor is not None and confidence < strip_floor:
                reasons.append("low_conf_border_strip")

    if reasons:
        return ["geometry_reject", *reasons]
    return []


def aggregate_proposal_sanity_stats(
    by_view: Mapping[str, Mapping[str, Any]],
) -> Dict[str, Any]:
    """Aggregate per-view filter stats into a telemetry payload."""

    totals: Dict[str, Any] = {
        "enabled": any(bool(stats.get("enabled")) for stats in by_view.values()),
        "raw_detections": 0,
        "kept_detections": 0,
        "rejected_detections": 0,
        "reason_counts": Counter(),
        "class_reason_counts": defaultdict(Counter),
    }
    policy_names = set()
    for stats in by_view.values():
        if stats.get("policy_name"):
            policy_names.add(str(stats["policy_name"]))
        for key in ("raw_detections", "kept_detections", "rejected_detections"):
            totals[key] += int(stats.get(key) or 0)
        totals["reason_counts"].update(stats.get("reason_counts") or {})
        for class_name, reasons in (stats.get("class_reason_counts") or {}).items():
            totals["class_reason_counts"][class_name].update(reasons)

    raw_count = max(int(totals["raw_detections"]), 1)
    return {
        "by_view": {view: dict(stats) for view, stats in by_view.items()},
        "totals": {
            "enabled": bool(totals["enabled"]),
            "policy_names": sorted(policy_names),
            "raw_detections": int(totals["raw_detections"]),
            "kept_detections": int(totals["kept_detections"]),
            "rejected_detections": int(totals["rejected_detections"]),
            "reject_rate": round(int(totals["rejected_detections"]) / raw_count, 4),
            "reason_counts": dict(totals["reason_counts"].most_common()),
            "class_reason_counts": {
                class_name: dict(counter.most_common())
                for class_name, counter in sorted(totals["class_reason_counts"].items())
            },
        },
    }


def _bbox_features(
    detection: Mapping[str, Any],
    image_size: tuple[int, int],
    config: ProposalSanityFilterConfig,
) -> Dict[str, Any]:
    img_w, img_h = max(int(image_size[0]), 1), max(int(image_size[1]), 1)
    try:
        x, y, w, h = [float(value) for value in list(detection.get("bbox", []))[:4]]
    except (TypeError, ValueError):
        return {
            "area_frac": 0.0,
            "border_strip": False,
            "full_cover_like": False,
        }
    x2 = x + max(w, 0.0)
    y2 = y + max(h, 0.0)
    width_frac = max(w, 0.0) / img_w
    height_frac = max(h, 0.0) / img_h
    area_frac = width_frac * height_frac

    near_left = x <= img_w * config.edge_band
    near_right = x2 >= img_w * (1 - config.edge_band)
    near_top = y <= img_h * config.edge_band
    near_bottom = y2 >= img_h * (1 - config.edge_band)
    horizontal_strip = (
        (near_top or near_bottom)
        and width_frac >= config.border_strip_min_width
        and height_frac <= config.border_strip_max_thickness
    )
    vertical_strip = (
        (near_left or near_right)
        and height_frac >= config.border_strip_min_width
        and width_frac <= config.border_strip_max_thickness
    )

    return {
        "area_frac": area_frac,
        "border_strip": horizontal_strip or vertical_strip,
        "full_cover_like": (
            area_frac >= config.full_cover_area
            or (
                width_frac >= config.full_cover_span
                and height_frac >= config.full_cover_span
            )
        ),
    }


def _float_value(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0
