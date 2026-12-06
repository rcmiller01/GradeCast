"""
Admin metrics endpoints for the Ops Dashboard.

Internal-only — no auth, no rate limiting.
All data is read-only: no mutations to system state.
"""

from fastapi import APIRouter, Query

router = APIRouter(prefix="/admin/metrics", tags=["Admin Metrics"])


# ---------------------------------------------------------------------------
# Lazy service accessors (avoid import-time side effects)
# ---------------------------------------------------------------------------


def _accumulator():
    from app.services.metrics_accumulator import metrics_accumulator
    return metrics_accumulator


def _reader():
    from app.services.telemetry_reader import TelemetryReader
    return TelemetryReader()


def _training():
    from app.services.training_status import TrainingStatusService
    return TrainingStatusService()


# ---------------------------------------------------------------------------
# Helper: fallback to JSONL reader when accumulator has no data
# ---------------------------------------------------------------------------


def _overview_from_jsonl(reader, window_hours: int) -> dict:
    """Build a minimal overview from raw JSONL when accumulator is cold."""
    inference = reader.get_inference_events(window_hours)
    bouncer = reader.get_bouncer_events(window_hours)
    errors = reader.get_error_count(window_hours)

    # Latency
    durations = sorted(e.get("duration_ms", 0) for e in inference if "duration_ms" in e)
    p95 = durations[int(len(durations) * 0.95)] if durations else 0

    # Bouncer aggregates
    os_values = []
    rr_values = []
    for e in bouncer:
        selected = e.get("m2f_selected", 0)
        kept = e.get("m2f_kept", 0)
        overrides = e.get("critical_overrides", 0)
        rejected = e.get("m2f_rejected", 0)
        kp = kept + overrides
        os_values.append(overrides / kp if kp > 0 else 0)
        rr_values.append(rejected / selected if selected > 0 else 0)

    return {
        "override_share": {
            "current": round(os_values[-1], 4) if os_values else 0,
            "mean_7d": round(sum(os_values) / len(os_values), 4) if os_values else 0,
            "status": "no_data" if not os_values else "healthy",
        },
        "rejection_rate": {
            "current": round(rr_values[-1], 4) if rr_values else 0,
            "mean_7d": round(sum(rr_values) / len(rr_values), 4) if rr_values else 0,
            "status": "no_data" if not rr_values else "healthy",
        },
        "p95_latency_ms": {
            "current": round(p95, 1),
            "mean_7d": round(sum(durations) / len(durations), 1) if durations else 0,
            "status": "no_data" if not durations else "healthy",
        },
        "class_survival_min": {
            "class": "",
            "rate": 1.0,
            "status": "no_data",
        },
        "total_inferences_7d": len(inference),
        "total_bouncer_jobs_7d": len(bouncer),
        "error_count_7d": errors,
        "last_updated": None,
        "source": "jsonl_fallback",
    }


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("/overview")
def get_overview(
    window_hours: int = Query(168, ge=1, le=720, description="Rolling window in hours (default 7 days)"),
):
    """
    Top-line SLO indicators for the 4 dashboard cards.

    Returns override_share, rejection_rate, p95_latency, and
    worst-class survival — each with current value, 7d mean, and
    healthy/warn/alert status.
    """
    acc = _accumulator()
    data = acc.get_overview()

    # If accumulator is empty (cold start), fall back to JSONL
    if data.get("total_inferences_7d", 0) == 0 and data.get("total_bouncer_jobs_7d", 0) == 0:
        try:
            reader = _reader()
            data = _overview_from_jsonl(reader, window_hours)
        except Exception:
            pass  # Return the empty accumulator data

    return data


@router.get("/bouncer-health")
def get_bouncer_health(
    window_hours: int = Query(168, ge=1, le=720),
):
    """
    Full bouncer health with time-series data for charting.

    Returns override_share, rejection_rate, and m2f_empty_rate
    each with current/mean/max/trend plus a time_series array.
    """
    acc = _accumulator()
    return acc.get_bouncer_health(window_hours)


@router.get("/latency")
def get_latency(
    window_hours: int = Query(168, ge=1, le=720),
    pipeline: str = Query("all", description="Filter: 'quick', 'premium', or 'all'"),
):
    """
    Latency percentiles (p50/p95/p99) with time-series.
    """
    acc = _accumulator()
    return acc.get_latency_stats(window_hours, pipeline)


@router.get("/class-survival")
def get_class_survival(
    window_hours: int = Query(168, ge=1, le=720),
):
    """
    Per-class survival rates through the M2F bouncer.

    Returns all 8 defect classes with kept/total/rate/status,
    identifies the worst-performing class.
    """
    acc = _accumulator()
    return acc.get_class_survival(window_hours)


@router.get("/pipeline-funnel")
def get_pipeline_funnel(
    window_hours: int = Query(168, ge=1, le=720),
):
    """
    Stage-by-stage detection counts through the pipeline.

    YOLO Proposals → M2F Selected → M2F Kept → Critical Override
    → Passthrough → Final Accepted.
    """
    acc = _accumulator()
    return acc.get_pipeline_funnel(window_hours)


@router.get("/training-status")
def get_training_status():
    """
    RL trigger distance and last training run metadata.

    Returns corrections count, distance to 100-comic snapshot
    threshold, progress percentage, and last training run info.
    """
    svc = _training()
    return svc.get_status()
