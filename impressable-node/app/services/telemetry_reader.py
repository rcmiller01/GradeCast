"""
Cold-start fallback: parse telemetry.jsonl when the in-memory
MetricsAccumulator is empty (server just restarted).

Cached with a 60-second TTL to avoid re-parsing on every request.
"""

import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


class TelemetryReader:
    """Parse telemetry JSONL files for historical metrics."""

    def __init__(self, log_path: Optional[Path] = None):
        self._log_path = log_path or Path("logs/telemetry.jsonl")
        self._cache: Optional[Tuple[float, List[Dict[str, Any]]]] = None
        self._cache_ttl = 60.0  # seconds

    def read_events(
        self,
        since_hours: float = 168,
        event_type: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Read events from JSONL file, filtered by time window and
        optionally by event type.
        """
        now = time.time()

        # Check cache
        if self._cache and now < self._cache[0]:
            all_events = self._cache[1]
        else:
            all_events = self._parse_all_jsonl()
            self._cache = (now + self._cache_ttl, all_events)

        # Time filter
        cutoff = datetime.utcnow() - timedelta(hours=since_hours)
        cutoff_str = cutoff.isoformat()
        filtered = [
            e
            for e in all_events
            if e.get("timestamp", "") >= cutoff_str
        ]

        # Event type filter
        if event_type:
            filtered = [e for e in filtered if e.get("event") == event_type]

        return filtered

    def _parse_all_jsonl(self) -> List[Dict[str, Any]]:
        """Parse main log file + all rotated backups."""
        events: List[Dict[str, Any]] = []
        paths = []

        # Include rotated files (.1 through .5) — oldest first
        for i in range(5, 0, -1):
            rotated = Path(f"{self._log_path}.{i}")
            if rotated.exists():
                paths.append(rotated)

        # Main file last (newest entries)
        if self._log_path.exists():
            paths.append(self._log_path)

        for path in paths:
            try:
                text = path.read_text(encoding="utf-8")
                for line in text.splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        events.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
            except OSError:
                continue

        # Sort by timestamp (already mostly sorted, but rotated
        # files may overlap slightly)
        events.sort(key=lambda e: e.get("timestamp", ""))
        return events

    def get_inference_events(self, since_hours: float = 168) -> List[Dict[str, Any]]:
        """Convenience: get only inference events."""
        return self.read_events(since_hours, event_type="inference")

    def get_bouncer_events(self, since_hours: float = 168) -> List[Dict[str, Any]]:
        """Convenience: get only bouncer_stats events."""
        return self.read_events(since_hours, event_type="bouncer_stats")

    def get_session_events(self, since_hours: float = 168) -> List[Dict[str, Any]]:
        """Convenience: get only session_summary events."""
        return self.read_events(since_hours, event_type="session_summary")

    def get_error_count(self, since_hours: float = 168) -> int:
        """Count error events in the window."""
        return len(self.read_events(since_hours, event_type="error"))
