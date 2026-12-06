"""
Append-only provenance change log for the golden/replay test harness.

Written when ``--update-golden`` regenerates a golden file so the history of
*why* a golden changed is preserved for auditing and forensics.

Each entry records:
  - Which fixture was updated
  - The old and new provenance dicts
  - Which version components changed (from ``ProvenanceDiff.changed_components``)
  - An ISO-8601 UTC timestamp

Storage
-------
  A single JSON array on disk.  New entries are appended in-place.  The file
  is created (including parent directories) on the first write.

Querying
--------
  last_change_for_component("rubric_version")  →  most recent rubric change
  fixtures_affected_by("model_refs")           →  fixture ids that changed model

Example
-------
    from app.core.provenance_changelog import ProvenanceChangeLog
    from pathlib import Path

    log = ProvenanceChangeLog(Path("tests/fixtures/replay/provenance_changelog.json"))
    log.append(
        fixture_id="clean_high_grade",
        old_provenance={"rubric_version": "abc", ...},
        new_provenance={"rubric_version": "def", ...},
        changed_components=["rubric_version"],
    )
    entry = log.last_change_for_component("rubric_version")
    affected = log.fixtures_affected_by("rubric_version")
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


class ProvenanceChangeLog:
    """Append-only log of provenance changes recorded when golden files update.

    Thread-safety: not guaranteed — single-process test harness only.
    """

    def __init__(self, path: Path) -> None:
        self._path = path

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    def append(
        self,
        fixture_id: str,
        old_provenance: Optional[Dict[str, Any]],
        new_provenance: Optional[Dict[str, Any]],
        changed_components: List[str],
        timestamp: Optional[str] = None,
    ) -> None:
        """Record a single provenance change event.

        Args:
            fixture_id:          The golden fixture that was regenerated.
            old_provenance:      Provenance dict from the previous golden file
                                 (``None`` if the golden did not previously
                                 exist or lacked provenance).
            new_provenance:      Provenance dict from the freshly-run pipeline.
            changed_components:  Component names that differed, e.g.
                                 ``["rubric_version", "model_refs"]``.
                                 Pass ``[]`` when the golden was newly created
                                 (no previous version to compare against).
            timestamp:           ISO-8601 string; defaults to *now* (UTC) when
                                 omitted.
        """
        entries = self.load()
        entry: Dict[str, Any] = {
            "fixture_id": fixture_id,
            "timestamp": timestamp or datetime.now(timezone.utc).isoformat(),
            "changed_components": sorted(changed_components),
            "old_provenance": old_provenance,
            "new_provenance": new_provenance,
        }
        entries.append(entry)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(
            json.dumps(entries, indent=2, default=str),
            encoding="utf-8",
        )

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def load(self) -> List[Dict[str, Any]]:
        """Return all changelog entries, or ``[]`` if the file is absent/corrupt."""
        try:
            raw = self._path.read_text(encoding="utf-8")
            data = json.loads(raw)
            if isinstance(data, list):
                return data
            return []
        except (OSError, json.JSONDecodeError):
            return []

    def last_change_for_component(
        self,
        component: str,
    ) -> Optional[Dict[str, Any]]:
        """Return the most recent entry where ``component`` was listed in
        ``changed_components``, or ``None`` if no such entry exists.

        Iterates entries in reverse-chronological order (last appended = most
        recent).

        Example::

            entry = log.last_change_for_component("rubric_version")
            if entry:
                print(f"Rubric last changed at {entry['timestamp']}")
        """
        for entry in reversed(self.load()):
            if component in entry.get("changed_components", []):
                return entry
        return None

    def fixtures_affected_by(self, component: str) -> List[str]:
        """Return deduplicated fixture_ids that ever recorded ``component`` as
        a changed component.

        The order reflects first occurrence; duplicates are silently dropped.
        """
        seen: Dict[str, bool] = {}
        for entry in self.load():
            if component in entry.get("changed_components", []):
                fid = entry["fixture_id"]
                if fid not in seen:
                    seen[fid] = True
        return list(seen)

    def last_change_per_component(self) -> Dict[str, Dict[str, Any]]:
        """Return a mapping from each known component to its most recent
        changelog entry.

        Useful for a quick summary: "what changed last and when?"
        """
        result: Dict[str, Dict[str, Any]] = {}
        for entry in self.load():
            for comp in entry.get("changed_components", []):
                result[comp] = entry  # later entries overwrite earlier
        return result
