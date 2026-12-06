"""
Training status service: compute RL trigger distance, find last
training run metadata.
"""

import json
import time
from pathlib import Path
from typing import Any, Dict, Optional


class TrainingStatusService:
    """Reads RL correction count and training run metadata."""

    RL_THRESHOLD = 100  # Snapshot cadence: every 100 verified comics

    def __init__(self):
        self.corrections_dir = Path("data/rl")
        self.corrections_file = self.corrections_dir / "corrections.json"
        self.runs_dir = Path("runs")
        self.evidence_dir = Path("evidence_bundles")

    def get_status(self) -> Dict[str, Any]:
        corrections_total, corrections_untrained = self._count_corrections()
        distance = max(0, self.RL_THRESHOLD - corrections_untrained)
        progress_pct = min(100.0, (corrections_untrained / self.RL_THRESHOLD) * 100)

        last_run = self._get_last_training_run()
        evidence_count = self._count_evidence_bundles()

        return {
            "corrections_total": corrections_total,
            "corrections_untrained": corrections_untrained,
            "rl_threshold": self.RL_THRESHOLD,
            "distance_to_trigger": distance,
            "progress_pct": round(progress_pct, 1),
            "last_training_run": last_run,
            "evidence_bundles_on_disk": evidence_count,
        }

    def _count_corrections(self) -> tuple:
        """Return (total_corrections, untrained_corrections)."""
        if not self.corrections_file.exists():
            return 0, 0
        try:
            data = json.loads(self.corrections_file.read_text(encoding="utf-8"))
            total = len(data.get("corrections", []))
            trained = data.get("trained_count", 0)
            return total, max(0, total - trained)
        except (json.JSONDecodeError, OSError):
            return 0, 0

    def _get_last_training_run(self) -> Optional[Dict[str, Any]]:
        """Find the most recent training run from local filesystem."""
        # Check for a status marker first
        status_file = Path("TRAINING_STATUS.md")
        if status_file.exists():
            try:
                content = status_file.read_text(encoding="utf-8")[:500]
                return {
                    "source": "status_file",
                    "content": content,
                    "modified": status_file.stat().st_mtime,
                }
            except OSError:
                pass

        # Look for training results in runs/ directory
        if self.runs_dir.exists():
            # Find the most recent results.csv (Ultralytics output)
            results_files = sorted(
                self.runs_dir.glob("**/results.csv"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if results_files:
                latest = results_files[0]
                run_dir = latest.parent
                # Try to read final metrics
                metrics = self._read_training_metrics(run_dir)
                return {
                    "source": "local_run",
                    "path": str(run_dir),
                    "modified": latest.stat().st_mtime,
                    "modified_human": time.strftime(
                        "%Y-%m-%d %H:%M", time.localtime(latest.stat().st_mtime)
                    ),
                    "metrics": metrics,
                }

        return None

    def _read_training_metrics(self, run_dir: Path) -> Optional[Dict[str, Any]]:
        """Try to read final training metrics from a run directory."""
        # Look for a JSON metrics file
        for name in ["metrics.json", "final_metrics.json", "eval_results.json"]:
            metrics_file = run_dir / name
            if metrics_file.exists():
                try:
                    return json.loads(metrics_file.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    pass

        # Fallback: parse last line of results.csv for mAP
        results_csv = run_dir / "results.csv"
        if results_csv.exists():
            try:
                lines = results_csv.read_text(encoding="utf-8").strip().splitlines()
                if len(lines) >= 2:
                    headers = [h.strip() for h in lines[0].split(",")]
                    values = [v.strip() for v in lines[-1].split(",")]
                    if len(headers) == len(values):
                        row = dict(zip(headers, values))
                        # Extract mAP columns if present
                        metrics = {}
                        for key in row:
                            if "map" in key.lower() or "precision" in key.lower() or "recall" in key.lower():
                                try:
                                    metrics[key.strip()] = float(row[key])
                                except ValueError:
                                    pass
                        if metrics:
                            return metrics
            except OSError:
                pass

        return None

    def _count_evidence_bundles(self) -> int:
        """Count evidence bundles on disk."""
        if not self.evidence_dir.exists():
            return 0
        try:
            return len([d for d in self.evidence_dir.iterdir() if d.is_dir()])
        except OSError:
            return 0
