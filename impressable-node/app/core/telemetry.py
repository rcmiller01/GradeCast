import json
import logging
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict, List, Optional

# Configure logging path
LOG_DIR = Path("logs")
LOG_DIR.mkdir(exist_ok=True)
LOG_FILE = LOG_DIR / "telemetry.jsonl"


class TelemetryLogger:
    def __init__(self):
        self.logger = logging.getLogger("telemetry")
        self.logger.setLevel(logging.INFO)

        # Rotating File Handler (5 MB max, 5 backups)
        handler = RotatingFileHandler(
            LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter("%(message)s"))
        self.logger.addHandler(handler)

        # Prevent propagation to root logger (avoid console spam)
        self.logger.propagate = False

    def _get_accumulator(self):
        """Lazy-import to avoid circular dependency at module load time."""
        if not hasattr(self, "_accumulator"):
            try:
                from app.services.metrics_accumulator import metrics_accumulator
                self._accumulator = metrics_accumulator
            except Exception:
                self._accumulator = None
        return self._accumulator

    def _log(self, event_type: str, data: Dict[str, Any]):
        entry = {
            "timestamp": datetime.utcnow().isoformat(),
            "event": event_type,
            **data,
        }
        self.logger.info(json.dumps(entry))

        # Side-effect: feed MetricsAccumulator for live dashboard
        try:
            acc = self._get_accumulator()
            if acc is None:
                return
            if event_type == "inference":
                acc.record_inference(
                    comic_id=data.get("comic_id", ""),
                    view=data.get("view", ""),
                    model_version=data.get("model_version", ""),
                    duration_ms=data.get("duration_ms", 0),
                    defect_count=data.get("defect_count", 0),
                    avg_confidence=data.get("avg_confidence", 0),
                )
        except Exception:
            pass  # Never let dashboard metrics break telemetry

    def log_inference(
        self,
        comic_id: str,
        view: str,
        model_version: str,
        duration_ms: float,
        defect_count: int,
        avg_confidence: float,
    ):
        self._log(
            "inference",
            {
                "comic_id": comic_id,
                "view": view,
                "model_version": model_version,
                "duration_ms": duration_ms,
                "defect_count": defect_count,
                "avg_confidence": avg_confidence,
            },
        )

    def log_correction(
        self,
        comic_id: str,
        view: str,
        original_defect_count: Optional[int],
        final_defect_count: int,
        notes_length: int,
    ):
        self._log(
            "correction",
            {
                "comic_id": comic_id,
                "view": view,
                "original_defect_count": original_defect_count,
                "final_defect_count": final_defect_count,
                "notes_length": notes_length,
            },
        )

    def log_upload(self, comic_id: str, view: str, file_size: int):
        self._log(
            "upload", {"comic_id": comic_id, "view": view, "file_size": file_size}
        )

    def log_error(self, context: str, error_message: str):
        self._log("error", {"context": context, "error": error_message})

    def log_session_summary(
        self,
        comic_id: str,
        total_defects: int,
        final_grade: str,
        duration_total_ms: float,
        defect_distribution: Optional[Dict[str, int]] = None,
        correction_stats: Optional[Dict[str, Any]] = None,
    ):
        """
        Log summary of a finalized grading session.
        """
        self._log(
            "session_summary",
            {
                "comic_id": comic_id,
                "total_defects": total_defects,
                "final_grade": final_grade,
                "duration_total_ms": duration_total_ms,
                "defect_distribution": defect_distribution or {},
                "correction_stats": correction_stats or {},
            },
        )


    def log_job_metrics(
        self,
        job_id: str,
        defects: list,
        class_survival: "Optional[dict]" = None,
        rois_by_view: "Optional[dict]" = None,
        total_yolo_proposals: int = 0,
        m2f_kept: int = 0,
        m2f_rejected: int = 0,
        critical_overrides: int = 0,
        passthrough_count: int = 0,
        yolo_ms: float = 0.0,
        m2f_ms: float = 0.0,
        vlm_ms: float = 0.0,
        total_ms: float = 0.0,
        vlm_cost_usd: float = 0.0,
        vlm_call_count: int = 0,
    ):
        """Build a JobMetricsRecord and hand it to the MetricsCollector.

        Should be called once per completed grading job, after all stages
        have finished and DefectEvidence objects are finalised.
        """
        try:
            from app.services.pipeline_metrics import (
                build_job_metrics_record,
                metrics_collector,
            )
            record = build_job_metrics_record(
                job_id=job_id,
                defects=defects,
                class_survival=class_survival,
                rois_by_view=rois_by_view,
                total_yolo_proposals=total_yolo_proposals,
                m2f_kept=m2f_kept,
                m2f_rejected=m2f_rejected,
                critical_overrides=critical_overrides,
                passthrough_count=passthrough_count,
                yolo_ms=yolo_ms,
                m2f_ms=m2f_ms,
                vlm_ms=vlm_ms,
                total_ms=total_ms,
                vlm_cost_usd=vlm_cost_usd,
                vlm_call_count=vlm_call_count,
            )
            metrics_collector.record_job(record)
            # Also write a summary to the JSONL ledger for offline analysis
            self._log(
                "job_metrics",
                {
                    "job_id": job_id,
                    "total_defects_in": total_yolo_proposals,
                    "total_defects_out": len(defects),
                    "trust_tier_counts": record.trust_tier_counts,
                    "yolo_ms": round(yolo_ms, 1),
                    "m2f_ms": round(m2f_ms, 1),
                    "vlm_ms": round(vlm_ms, 1),
                    "total_ms": round(total_ms, 1),
                    "vlm_cost_usd": vlm_cost_usd,
                    "vlm_call_count": vlm_call_count,
                },
            )
        except Exception:
            pass  # Never let metrics collection break the pipeline

    def log_bouncer_stats(
        self,
        comic_id: str,
        m2f_selected: int,
        m2f_kept: int,
        m2f_rejected: int,
        m2f_no_detect: int,
        critical_overrides: int,
        passthrough_count: int = 0,
        class_survival: Optional[Dict] = None,
        # Enhanced telemetry fields (all optional, backward-compatible)
        preds_per_crop: Optional[List[int]] = None,
        budget_expanded: bool = False,
        budget_reason: str = "default",
        vlm_escalated: int = 0,
        vlm_pct: float = 0.0,
        yolo_ms: float = 0.0,
        m2f_ms: float = 0.0,
        vlm_ms: float = 0.0,
        vlm_call_count: int = 0,
    ):
        """Log bouncer gate statistics for dashboard metrics."""
        data = {
            "comic_id": comic_id,
            "m2f_selected": m2f_selected,
            "m2f_kept": m2f_kept,
            "m2f_rejected": m2f_rejected,
            "m2f_no_detect": m2f_no_detect,
            "critical_overrides": critical_overrides,
            "passthrough_count": passthrough_count,
            "class_survival": class_survival or {},
            # Enhanced fields
            "preds_per_crop": preds_per_crop or [],
            "budget_expanded": budget_expanded,
            "budget_reason": budget_reason,
            "vlm_escalated": vlm_escalated,
            "vlm_pct": round(vlm_pct, 2),
            "yolo_ms": round(yolo_ms, 1),
            "m2f_ms": round(m2f_ms, 1),
            "vlm_ms": round(vlm_ms, 1),
            "vlm_call_count": vlm_call_count,
        }
        self._log("bouncer_stats", data)

        # Also feed accumulator directly (bouncer events aren't
        # dispatched by the generic _log side-effect)
        try:
            acc = self._get_accumulator()
            if acc:
                acc.record_bouncer(
                    comic_id=comic_id,
                    m2f_selected=m2f_selected,
                    m2f_kept=m2f_kept,
                    m2f_rejected=m2f_rejected,
                    m2f_no_detect=m2f_no_detect,
                    critical_overrides=critical_overrides,
                    passthrough_count=passthrough_count,
                    class_survival=class_survival,
                    preds_per_crop=preds_per_crop,
                    budget_expanded=budget_expanded,
                    vlm_escalated=vlm_escalated,
                    vlm_pct=vlm_pct,
                    yolo_ms=yolo_ms,
                    m2f_ms=m2f_ms,
                    vlm_ms=vlm_ms,
                    vlm_call_count=vlm_call_count,
                )
        except Exception:
            pass


telemetry = TelemetryLogger()
