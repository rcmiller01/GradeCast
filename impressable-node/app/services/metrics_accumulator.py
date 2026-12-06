"""
In-memory ring buffer for live dashboard metrics.

Fed as a side-effect of telemetry logging.  Provides O(1) rolling
aggregate queries without re-parsing the JSONL file.

Thread-safe — YOLO inference can run in threadpool workers while
FastAPI handles async requests.
"""

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# SLO thresholds — must match POS.md Section 7.3
# ---------------------------------------------------------------------------

SLO = {
    "override_share": {"healthy": 0.20, "warn": 0.25, "alert": 0.35},
    "rejection_rate_low": 0.10,
    "rejection_rate_high": 0.30,
    "rejection_rate_warn": 0.40,
    "rejection_rate_alert": 0.60,
    "p95_latency_cpu_healthy": 8_000,
    "p95_latency_cpu_warn": 12_000,
    "p95_latency_cpu_alert": 20_000,
    "p95_latency_gpu_healthy": 3_000,
    "p95_latency_gpu_warn": 5_000,
    "p95_latency_gpu_alert": 8_000,
    "class_survival_healthy": 0.50,
    "class_survival_warn": 0.40,
    "class_survival_alert": 0.25,
    "m2f_empty_healthy": 0.30,
    "m2f_empty_warn": 0.40,
    "m2f_empty_alert": 0.60,
}

ALL_CLASSES = [
    "spine_stress",
    "corner_wear",
    "crease_bend",
    "tear_chip",
    "stain",
    "foxing",
    "surface_wear",
    "writing_marking",
    "tape",
    "spine_issue",
    "staple_detached",
    "detached_cover",
    "missing_piece",
    "water_damage",
    "color_fading",
    "staple_issue",
]


# ---------------------------------------------------------------------------
# Event dataclasses
# ---------------------------------------------------------------------------


@dataclass
class InferenceEvent:
    timestamp: float
    comic_id: str
    view: str
    model_version: str
    duration_ms: float
    defect_count: int
    avg_confidence: float


@dataclass
class BouncerEvent:
    timestamp: float
    comic_id: str
    m2f_selected: int = 0
    m2f_kept: int = 0
    m2f_rejected: int = 0
    m2f_no_detect: int = 0
    critical_overrides: int = 0
    passthrough_count: int = 0
    override_share: float = 0.0
    rejection_rate: float = 0.0
    class_survival: Dict[str, Tuple[int, int]] = field(default_factory=dict)
    # Enhanced telemetry fields
    preds_per_crop: List[int] = field(default_factory=list)
    budget_expanded: bool = False
    vlm_escalated: int = 0
    vlm_pct: float = 0.0
    yolo_ms: float = 0.0
    m2f_ms: float = 0.0
    vlm_ms: float = 0.0
    vlm_call_count: int = 0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _status(value: float, healthy: float, warn: float, alert: float) -> str:
    if value <= healthy:
        return "healthy"
    if value <= warn:
        return "warn" if value > healthy else "healthy"
    if value > alert:
        return "alert"
    return "warn"


def _override_status(value: float) -> str:
    s = SLO["override_share"]
    return _status(value, s["healthy"], s["warn"], s["alert"])


def _rejection_status(value: float) -> str:
    if SLO["rejection_rate_low"] <= value <= SLO["rejection_rate_high"]:
        return "healthy"
    if value > SLO["rejection_rate_alert"]:
        return "alert"
    if value > SLO["rejection_rate_warn"]:
        return "warn"
    # Below low bound is actually fine (very few rejections)
    return "healthy"


def _latency_status(value_ms: float) -> str:
    # Use CPU thresholds (conservative)
    return _status(
        value_ms,
        SLO["p95_latency_cpu_healthy"],
        SLO["p95_latency_cpu_warn"],
        SLO["p95_latency_cpu_alert"],
    )


def _class_survival_status(rate: float) -> str:
    if rate >= SLO["class_survival_healthy"]:
        return "healthy"
    if rate >= SLO["class_survival_warn"]:
        return "warn"
    return "alert"


def _percentile(sorted_values: List[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    idx = int(len(sorted_values) * pct)
    idx = min(idx, len(sorted_values) - 1)
    return sorted_values[idx]


def _downsample(events: list, max_points: int = 100) -> list:
    """Downsample a list to at most max_points entries."""
    if len(events) <= max_points:
        return events
    step = max(1, len(events) // max_points)
    return events[::step]


# ---------------------------------------------------------------------------
# MetricsAccumulator — the singleton
# ---------------------------------------------------------------------------


class MetricsAccumulator:
    """
    In-memory ring buffer for live metrics.

    Populated as a side-effect of telemetry._log().
    Queried by /admin/metrics/* endpoints.
    """

    def __init__(self, max_events: int = 10_000):
        self._inference_events: deque = deque(maxlen=max_events)
        self._bouncer_events: deque = deque(maxlen=max_events)
        self._lock = threading.Lock()
        self._cache: Dict[str, Tuple[float, Any]] = {}
        self._cache_ttl = 5.0  # seconds

    # -- Recording (called by telemetry side-effect) -----------------------

    def record_inference(
        self,
        comic_id: str,
        view: str,
        model_version: str,
        duration_ms: float,
        defect_count: int,
        avg_confidence: float,
    ):
        event = InferenceEvent(
            timestamp=time.time(),
            comic_id=comic_id,
            view=view,
            model_version=model_version,
            duration_ms=duration_ms,
            defect_count=defect_count,
            avg_confidence=avg_confidence,
        )
        with self._lock:
            self._inference_events.append(event)

    def record_bouncer(
        self,
        comic_id: str,
        m2f_selected: int = 0,
        m2f_kept: int = 0,
        m2f_rejected: int = 0,
        m2f_no_detect: int = 0,
        critical_overrides: int = 0,
        passthrough_count: int = 0,
        class_survival: Optional[Dict[str, Tuple[int, int]]] = None,
        # Enhanced telemetry fields
        preds_per_crop: Optional[List[int]] = None,
        budget_expanded: bool = False,
        vlm_escalated: int = 0,
        vlm_pct: float = 0.0,
        yolo_ms: float = 0.0,
        m2f_ms: float = 0.0,
        vlm_ms: float = 0.0,
        vlm_call_count: int = 0,
    ):
        kept_plus_overrides = m2f_kept + critical_overrides
        override_share = (
            critical_overrides / kept_plus_overrides if kept_plus_overrides > 0 else 0.0
        )
        rejection_rate = (
            m2f_rejected / m2f_selected if m2f_selected > 0 else 0.0
        )

        event = BouncerEvent(
            timestamp=time.time(),
            comic_id=comic_id,
            m2f_selected=m2f_selected,
            m2f_kept=m2f_kept,
            m2f_rejected=m2f_rejected,
            m2f_no_detect=m2f_no_detect,
            critical_overrides=critical_overrides,
            passthrough_count=passthrough_count,
            override_share=round(override_share, 4),
            rejection_rate=round(rejection_rate, 4),
            class_survival=class_survival or {},
            preds_per_crop=preds_per_crop or [],
            budget_expanded=budget_expanded,
            vlm_escalated=vlm_escalated,
            vlm_pct=round(vlm_pct, 2),
            yolo_ms=round(yolo_ms, 1),
            m2f_ms=round(m2f_ms, 1),
            vlm_ms=round(vlm_ms, 1),
            vlm_call_count=vlm_call_count,
        )
        with self._lock:
            self._bouncer_events.append(event)

    # -- Cached query helper -----------------------------------------------

    def _cached(self, key: str):
        entry = self._cache.get(key)
        if entry and time.time() < entry[0]:
            return entry[1]
        return None

    def _set_cache(self, key: str, value: Any):
        self._cache[key] = (time.time() + self._cache_ttl, value)

    # -- Filtering ---------------------------------------------------------

    def _filter_by_window(self, events: deque, window_hours: float) -> list:
        cutoff = time.time() - (window_hours * 3600)
        with self._lock:
            return [e for e in events if e.timestamp >= cutoff]

    # -- Aggregate queries -------------------------------------------------

    def get_bouncer_health(self, window_hours: float = 168) -> dict:
        cache_key = f"bouncer_{window_hours}"
        cached = self._cached(cache_key)
        if cached is not None:
            return cached

        events = self._filter_by_window(self._bouncer_events, window_hours)
        if not events:
            result = {"status": "no_data", "total_jobs": 0}
            self._set_cache(cache_key, result)
            return result

        os_values = [e.override_share for e in events]
        rr_values = [e.rejection_rate for e in events]
        empty_rates = [
            e.m2f_no_detect / max(e.m2f_selected, 1) for e in events
        ]

        os_current = os_values[-1]
        rr_current = rr_values[-1]
        er_current = empty_rates[-1]

        result = {
            "override_share": {
                "current": round(os_current, 4),
                "mean_7d": round(sum(os_values) / len(os_values), 4),
                "max_7d": round(max(os_values), 4),
                "trend": round(os_current - os_values[0], 4),
                "status": _override_status(os_current),
                "alarm": any(e.override_share > SLO["override_share"]["alert"] for e in events[-50:]),
                "time_series": [
                    {"t": e.timestamp, "override_share": e.override_share, "rejection_rate": e.rejection_rate}
                    for e in _downsample(events)
                ],
            },
            "rejection_rate": {
                "current": round(rr_current, 4),
                "mean_7d": round(sum(rr_values) / len(rr_values), 4),
                "max_7d": round(max(rr_values), 4),
                "trend": round(rr_current - rr_values[0], 4),
                "status": _rejection_status(rr_current),
                "time_series": [],  # shared with override_share above
            },
            "m2f_empty_rate": {
                "current": round(er_current, 4),
                "mean_7d": round(sum(empty_rates) / len(empty_rates), 4),
                "status": _status(er_current, SLO["m2f_empty_healthy"], SLO["m2f_empty_warn"], SLO["m2f_empty_alert"]),
            },
            "totals": {
                "m2f_selected": sum(e.m2f_selected for e in events),
                "m2f_kept": sum(e.m2f_kept for e in events),
                "m2f_rejected": sum(e.m2f_rejected for e in events),
                "critical_overrides": sum(e.critical_overrides for e in events),
                "passthrough": sum(e.passthrough_count for e in events),
            },
            "total_jobs": len(events),
        }
        self._set_cache(cache_key, result)
        return result

    def get_latency_stats(self, window_hours: float = 168, pipeline: str = "all") -> dict:
        cache_key = f"latency_{window_hours}_{pipeline}"
        cached = self._cached(cache_key)
        if cached is not None:
            return cached

        events = self._filter_by_window(self._inference_events, window_hours)
        if not events:
            result = {"status": "no_data", "count": 0}
            self._set_cache(cache_key, result)
            return result

        durations = sorted(e.duration_ms for e in events)
        p50 = _percentile(durations, 0.50)
        p95 = _percentile(durations, 0.95)
        p99 = _percentile(durations, 0.99)

        result = {
            "p50": round(p50, 1),
            "p95": round(p95, 1),
            "p99": round(p99, 1),
            "mean": round(sum(durations) / len(durations), 1),
            "count": len(durations),
            "status": _latency_status(p95),
            "time_series": [
                {"t": e.timestamp, "duration_ms": e.duration_ms}
                for e in _downsample(events)
            ],
        }
        self._set_cache(cache_key, result)
        return result

    def get_class_survival(self, window_hours: float = 168) -> dict:
        cache_key = f"class_survival_{window_hours}"
        cached = self._cached(cache_key)
        if cached is not None:
            return cached

        events = self._filter_by_window(self._bouncer_events, window_hours)

        # Aggregate class survival across all events
        totals: Dict[str, List[int]] = {c: [0, 0] for c in ALL_CLASSES}
        for e in events:
            for cls, (kept, total) in e.class_survival.items():
                if cls in totals:
                    totals[cls][0] += kept
                    totals[cls][1] += total

        classes = {}
        worst_class = ""
        worst_rate = 1.0
        for cls in ALL_CLASSES:
            kept, total = totals[cls]
            rate = kept / max(total, 1) if total > 0 else 1.0
            status = _class_survival_status(rate) if total > 0 else "no_data"
            classes[cls] = {
                "kept": kept,
                "total": total,
                "rate": round(rate, 4),
                "status": status,
            }
            if total > 0 and rate < worst_rate:
                worst_rate = rate
                worst_class = cls

        all_healthy = all(
            c["status"] in ("healthy", "no_data") for c in classes.values()
        )
        result = {
            "classes": classes,
            "all_classes_healthy": all_healthy,
            "worst_class": worst_class,
            "worst_rate": round(worst_rate, 4),
        }
        self._set_cache(cache_key, result)
        return result

    def get_pipeline_funnel(self, window_hours: float = 168) -> dict:
        cache_key = f"funnel_{window_hours}"
        cached = self._cached(cache_key)
        if cached is not None:
            return cached

        bouncer_events = self._filter_by_window(self._bouncer_events, window_hours)
        inference_events = self._filter_by_window(self._inference_events, window_hours)

        # Aggregate bouncer funnel
        total_selected = sum(e.m2f_selected for e in bouncer_events)
        total_kept = sum(e.m2f_kept for e in bouncer_events)
        total_rejected = sum(e.m2f_rejected for e in bouncer_events)
        total_override = sum(e.critical_overrides for e in bouncer_events)
        total_passthrough = sum(e.passthrough_count for e in bouncer_events)
        total_no_detect = sum(e.m2f_no_detect for e in bouncer_events)

        # Estimate YOLO proposals = selected + passthrough
        yolo_total = total_selected + total_passthrough
        # Final = kept + override + passthrough (rough estimate)
        final = total_kept + total_override + total_passthrough

        stages = [
            {"name": "YOLO Proposals", "count": yolo_total, "pct": 100},
            {"name": "M2F Selected", "count": total_selected, "pct": round(total_selected / max(yolo_total, 1) * 100)},
            {"name": "M2F Kept", "count": total_kept, "pct": round(total_kept / max(yolo_total, 1) * 100)},
            {"name": "Critical Override", "count": total_override, "pct": round(total_override / max(yolo_total, 1) * 100)},
            {"name": "Passthrough", "count": total_passthrough, "pct": round(total_passthrough / max(yolo_total, 1) * 100)},
            {"name": "Final Accepted", "count": final, "pct": round(final / max(yolo_total, 1) * 100)},
        ]

        # VLM calls per comic — count inference events with VLM model versions
        vlm_comics: Dict[str, int] = {}
        for e in inference_events:
            if "vlm" in e.model_version.lower():
                vlm_comics[e.comic_id] = vlm_comics.get(e.comic_id, 0) + 1
        vlm_counts = sorted(vlm_comics.values()) if vlm_comics else [0]

        # Enhanced metrics: preds_per_crop, budget expansion, VLM escalation, latency
        all_preds = []
        for e in bouncer_events:
            all_preds.extend(e.preds_per_crop)
        preds_sorted = sorted(all_preds) if all_preds else [0]

        expanded_count = sum(1 for e in bouncer_events if e.budget_expanded)
        expanded_rate = expanded_count / max(len(bouncer_events), 1)

        total_output = total_kept + total_override + total_passthrough
        vlm_esc_total = sum(e.vlm_escalated for e in bouncer_events)
        vlm_esc_rate = vlm_esc_total / max(total_output, 1)

        yolo_ms_vals = sorted(e.yolo_ms for e in bouncer_events if e.yolo_ms > 0)
        m2f_ms_vals = sorted(e.m2f_ms for e in bouncer_events if e.m2f_ms > 0)
        vlm_ms_vals = sorted(e.vlm_ms for e in bouncer_events if e.vlm_ms > 0)

        vlm_call_vals = sorted(e.vlm_call_count for e in bouncer_events)

        result = {
            "stages": stages,
            "vlm_calls_per_comic": {
                "mean": round(sum(vlm_counts) / max(len(vlm_counts), 1), 2),
                "p95": round(_percentile(vlm_counts, 0.95), 1),
                "total_vlm_comics": len(vlm_comics),
            },
            "total_jobs": len(bouncer_events),
            # Enhanced metrics
            "preds_per_crop": {
                "avg": round(sum(all_preds) / max(len(all_preds), 1), 2),
                "p95": round(_percentile(preds_sorted, 0.95), 1),
            },
            "expanded_topk_rate": round(expanded_rate, 4),
            "vlm_escalation_rate": round(vlm_esc_rate, 4),
            "vlm_calls_per_image": {
                "median": round(_percentile(vlm_call_vals, 0.50) if vlm_call_vals else 0, 1),
                "p95": round(_percentile(vlm_call_vals, 0.95) if vlm_call_vals else 0, 1),
            },
            "stage_latency_ms": {
                "yolo": {
                    "median": round(_percentile(yolo_ms_vals, 0.50) if yolo_ms_vals else 0, 1),
                    "p95": round(_percentile(yolo_ms_vals, 0.95) if yolo_ms_vals else 0, 1),
                },
                "m2f": {
                    "median": round(_percentile(m2f_ms_vals, 0.50) if m2f_ms_vals else 0, 1),
                    "p95": round(_percentile(m2f_ms_vals, 0.95) if m2f_ms_vals else 0, 1),
                },
                "vlm": {
                    "median": round(_percentile(vlm_ms_vals, 0.50) if vlm_ms_vals else 0, 1),
                    "p95": round(_percentile(vlm_ms_vals, 0.95) if vlm_ms_vals else 0, 1),
                },
            },
        }

        # SLO status checks (provisional operating targets)
        try:
            from app.services.premium_pipeline import (
                SLO_VLM_CALLS_P95,
                SLO_VLM_MS_P95,
                SLO_BUDGET_EXPANDED_PCT,
                SLO_PREDS_PER_CROP_P95,
            )
            vlm_call_p95 = result["vlm_calls_per_image"]["p95"]
            vlm_ms_p95 = result["stage_latency_ms"]["vlm"]["p95"]
            exp_pct = result["expanded_topk_rate"] * 100
            ppc_p95 = result["preds_per_crop"]["p95"]

            slo_checks = {
                "vlm_calls_p95": {
                    "target": SLO_VLM_CALLS_P95,
                    "actual": vlm_call_p95,
                    "status": "healthy" if vlm_call_p95 <= SLO_VLM_CALLS_P95 else (
                        "warn" if vlm_call_p95 <= SLO_VLM_CALLS_P95 * 1.2 else "alert"
                    ),
                },
                "vlm_latency_p95_ms": {
                    "target": SLO_VLM_MS_P95,
                    "actual": vlm_ms_p95,
                    "status": "healthy" if vlm_ms_p95 <= SLO_VLM_MS_P95 else (
                        "warn" if vlm_ms_p95 <= SLO_VLM_MS_P95 * 1.2 else "alert"
                    ),
                },
                "budget_expanded_pct": {
                    "target": SLO_BUDGET_EXPANDED_PCT,
                    "actual": round(exp_pct, 1),
                    "status": "healthy" if exp_pct <= SLO_BUDGET_EXPANDED_PCT else (
                        "warn" if exp_pct <= SLO_BUDGET_EXPANDED_PCT * 1.3 else "alert"
                    ),
                },
                "preds_per_crop_p95": {
                    "target": SLO_PREDS_PER_CROP_P95,
                    "actual": ppc_p95,
                    "status": "healthy" if ppc_p95 <= SLO_PREDS_PER_CROP_P95 else (
                        "warn" if ppc_p95 <= SLO_PREDS_PER_CROP_P95 * 1.2 else "alert"
                    ),
                },
            }
            result["slo_status"] = slo_checks
        except ImportError:
            pass

        self._set_cache(cache_key, result)
        return result

    def get_overview(self) -> dict:
        """Top-line SLO indicators for the 4 dashboard cards."""
        cache_key = "overview"
        cached = self._cached(cache_key)
        if cached is not None:
            return cached

        bouncer = self.get_bouncer_health(168)
        latency = self.get_latency_stats(168)
        survival = self.get_class_survival(168)

        inference_events = self._filter_by_window(self._inference_events, 168)
        bouncer_events = self._filter_by_window(self._bouncer_events, 168)

        result = {
            "override_share": (
                {
                    "current": bouncer["override_share"]["current"],
                    "mean_7d": bouncer["override_share"]["mean_7d"],
                    "status": bouncer["override_share"]["status"],
                }
                if bouncer.get("total_jobs", 0) > 0
                else {"current": 0, "mean_7d": 0, "status": "no_data"}
            ),
            "rejection_rate": (
                {
                    "current": bouncer["rejection_rate"]["current"],
                    "mean_7d": bouncer["rejection_rate"]["mean_7d"],
                    "status": bouncer["rejection_rate"]["status"],
                }
                if bouncer.get("total_jobs", 0) > 0
                else {"current": 0, "mean_7d": 0, "status": "no_data"}
            ),
            "p95_latency_ms": (
                {
                    "current": latency["p95"],
                    "mean_7d": latency["mean"],
                    "status": latency["status"],
                }
                if latency.get("count", 0) > 0
                else {"current": 0, "mean_7d": 0, "status": "no_data"}
            ),
            "class_survival_min": (
                {
                    "class": survival["worst_class"],
                    "rate": survival["worst_rate"],
                    "status": _class_survival_status(survival["worst_rate"]),
                }
                if survival.get("worst_class")
                else {"class": "", "rate": 1.0, "status": "no_data"}
            ),
            "total_inferences_7d": len(inference_events),
            "total_bouncer_jobs_7d": len(bouncer_events),
            "last_updated": time.time(),
        }
        self._set_cache(cache_key, result)
        return result


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

metrics_accumulator = MetricsAccumulator()
