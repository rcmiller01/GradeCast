"""
Unit tests for ProvenanceComparator, ProvenanceDiff, and ProvenanceChangeLog.

Coverage:
  - ProvenanceComparator.compare() with all single-component change types
  - ProvenanceComparator.compare() with multi-component (mixed) changes
  - is_unexplained flag: set when output_differs=True but no provenance field differs
  - is_unexplained flag: NOT set when output_differs=True but provenance also changed
  - model_changed populated correctly (added, removed, updated models)
  - ProvenanceDiff.explain() message format with and without old/new prov supplied
  - ProvenanceDiff.changed_components list
  - ProvenanceChangeLog: append, load, last_change_for_component, fixtures_affected_by
  - ProvenanceChangeLog: empty / missing file returns []
  - ProvenanceChangeLog: last_change_per_component summary
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any, Dict

import pytest

from app.core.provenance import ProvenanceComparator, ProvenanceDiff
from app.core.provenance_changelog import ProvenanceChangeLog


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------

def _make_prov(**overrides: Any) -> Dict[str, Any]:
    """Return a minimal provenance dict, optionally overriding specific fields."""
    base: Dict[str, Any] = {
        "schema_version": "1.0.0",
        "rubric_version": "aaaa" * 16,   # 64-char hex-like
        "policy_version": "bbbb" * 16,
        "harness_version": "abc123def456",
        "model_refs": {
            "yolo": "v6_yolov26m",
            "qwen": "qwen2.5-vl-32b-instruct",
        },
        "pipeline_run_id": "run-001",
        "created_at": "2026-01-01T00:00:00+00:00",
    }
    base.update(overrides)
    return base


_BASE = _make_prov()


# ---------------------------------------------------------------------------
# ProvenanceComparator — no change
# ---------------------------------------------------------------------------

class TestProvenanceComparatorNoChange:

    def test_identical_provenance_all_false(self):
        cmp = ProvenanceComparator()
        diff = cmp.compare(_BASE, _BASE)
        assert diff.rubric_changed is False
        assert diff.policy_changed is False
        assert diff.harness_changed is False
        assert diff.schema_changed is False
        assert diff.model_changed == {}
        assert diff.is_unexplained is False
        assert diff.has_any_provenance_change is False

    def test_only_runtime_fields_differ_no_meaningful_change(self):
        """pipeline_run_id and created_at changes are runtime-only — not meaningful."""
        old = _make_prov(pipeline_run_id="run-001", created_at="2026-01-01T00:00:00+00:00")
        new = _make_prov(pipeline_run_id="run-999", created_at="2026-06-01T12:00:00+00:00")
        diff = ProvenanceComparator().compare(old, new)
        assert diff.has_any_provenance_change is False
        assert diff.is_unexplained is False

    def test_both_none_returns_no_change(self):
        diff = ProvenanceComparator().compare(None, None)
        assert diff.has_any_provenance_change is False
        assert diff.is_unexplained is False


# ---------------------------------------------------------------------------
# ProvenanceComparator — single-component changes
# ---------------------------------------------------------------------------

class TestProvenanceComparatorSingleChange:

    def test_rubric_only_change(self):
        new = _make_prov(rubric_version="cccc" * 16)
        diff = ProvenanceComparator().compare(_BASE, new)
        assert diff.rubric_changed is True
        assert diff.policy_changed is False
        assert diff.harness_changed is False
        assert diff.schema_changed is False
        assert diff.model_changed == {}
        assert diff.has_any_provenance_change is True

    def test_policy_only_change(self):
        new = _make_prov(policy_version="dddd" * 16)
        diff = ProvenanceComparator().compare(_BASE, new)
        assert diff.policy_changed is True
        assert diff.rubric_changed is False
        assert diff.harness_changed is False
        assert diff.schema_changed is False
        assert diff.model_changed == {}

    def test_harness_only_change(self):
        new = _make_prov(harness_version="newcommit999")
        diff = ProvenanceComparator().compare(_BASE, new)
        assert diff.harness_changed is True
        assert diff.rubric_changed is False
        assert diff.policy_changed is False
        assert diff.schema_changed is False
        assert diff.model_changed == {}

    def test_schema_only_change(self):
        new = _make_prov(schema_version="2.0.0")
        diff = ProvenanceComparator().compare(_BASE, new)
        assert diff.schema_changed is True
        assert diff.rubric_changed is False
        assert diff.policy_changed is False
        assert diff.harness_changed is False
        assert diff.model_changed == {}

    def test_model_updated_single_model(self):
        new = _make_prov(model_refs={"yolo": "v7_yolov26m", "qwen": "qwen2.5-vl-32b-instruct"})
        diff = ProvenanceComparator().compare(_BASE, new)
        assert diff.model_changed == {"yolo": ("v6_yolov26m", "v7_yolov26m")}
        assert diff.rubric_changed is False

    def test_model_added(self):
        new = _make_prov(model_refs={
            "yolo": "v6_yolov26m",
            "qwen": "qwen2.5-vl-32b-instruct",
            "gemma": "gemma-3-27b-it",
        })
        diff = ProvenanceComparator().compare(_BASE, new)
        assert "gemma" in diff.model_changed
        assert diff.model_changed["gemma"] == ("", "gemma-3-27b-it")

    def test_model_removed(self):
        new = _make_prov(model_refs={"yolo": "v6_yolov26m"})
        diff = ProvenanceComparator().compare(_BASE, new)
        assert "qwen" in diff.model_changed
        assert diff.model_changed["qwen"] == ("qwen2.5-vl-32b-instruct", "")

    def test_model_refs_both_empty_no_change(self):
        old = _make_prov(model_refs={})
        new = _make_prov(model_refs={})
        diff = ProvenanceComparator().compare(old, new)
        assert diff.model_changed == {}
        assert diff.has_any_provenance_change is False

    def test_model_refs_none_treated_as_empty(self):
        old = _make_prov(model_refs=None)
        new = _make_prov(model_refs=None)
        diff = ProvenanceComparator().compare(old, new)
        assert diff.model_changed == {}


# ---------------------------------------------------------------------------
# ProvenanceComparator — multi-component (mixed) changes
# ---------------------------------------------------------------------------

class TestProvenanceComparatorMixedChange:

    def test_rubric_and_policy_change(self):
        new = _make_prov(
            rubric_version="cccc" * 16,
            policy_version="dddd" * 16,
        )
        diff = ProvenanceComparator().compare(_BASE, new)
        assert diff.rubric_changed is True
        assert diff.policy_changed is True
        assert diff.harness_changed is False
        assert diff.schema_changed is False
        assert diff.model_changed == {}
        assert diff.has_any_provenance_change is True

    def test_all_components_change(self):
        new = _make_prov(
            schema_version="2.0.0",
            rubric_version="cccc" * 16,
            policy_version="dddd" * 16,
            harness_version="newcommit",
            model_refs={"yolo": "v7_yolov26m"},
        )
        diff = ProvenanceComparator().compare(_BASE, new)
        assert diff.schema_changed is True
        assert diff.rubric_changed is True
        assert diff.policy_changed is True
        assert diff.harness_changed is True
        assert bool(diff.model_changed) is True

    def test_changed_components_list_sorted(self):
        new = _make_prov(
            rubric_version="cccc" * 16,
            harness_version="newcommit",
        )
        diff = ProvenanceComparator().compare(_BASE, new)
        comps = diff.changed_components
        assert "rubric_version" in comps
        assert "harness_version" in comps
        assert comps == sorted(comps)  # must be sorted


# ---------------------------------------------------------------------------
# ProvenanceComparator — is_unexplained flag
# ---------------------------------------------------------------------------

class TestUnexplainedDrift:

    def test_unexplained_when_output_differs_and_no_prov_change(self):
        diff = ProvenanceComparator().compare(_BASE, _BASE, output_differs=True)
        assert diff.is_unexplained is True

    def test_not_unexplained_when_output_unchanged(self):
        diff = ProvenanceComparator().compare(_BASE, _BASE, output_differs=False)
        assert diff.is_unexplained is False

    def test_not_unexplained_when_rubric_also_changed(self):
        new = _make_prov(rubric_version="cccc" * 16)
        diff = ProvenanceComparator().compare(_BASE, new, output_differs=True)
        assert diff.is_unexplained is False
        assert diff.rubric_changed is True

    def test_not_unexplained_when_model_also_changed(self):
        new = _make_prov(model_refs={"yolo": "v7_yolov26m"})
        diff = ProvenanceComparator().compare(_BASE, new, output_differs=True)
        assert diff.is_unexplained is False

    def test_runtime_only_change_with_output_drift_is_unexplained(self):
        """Changing only pipeline_run_id/created_at is NOT a meaningful change,
        so output drift is still unexplained."""
        new = _make_prov(pipeline_run_id="run-999", created_at="2030-01-01T00:00:00+00:00")
        diff = ProvenanceComparator().compare(_BASE, new, output_differs=True)
        # runtime-only changes don't count as provenance change
        assert diff.has_any_provenance_change is False
        assert diff.is_unexplained is True

    def test_none_provenance_with_output_diff_is_unexplained(self):
        """Both sides have no provenance at all — unexplained if output differs."""
        diff = ProvenanceComparator().compare(None, None, output_differs=True)
        assert diff.is_unexplained is True


# ---------------------------------------------------------------------------
# ProvenanceDiff.explain() message format
# ---------------------------------------------------------------------------

class TestProvenanceDiffExplain:

    def test_unexplained_message(self):
        diff = ProvenanceComparator().compare(_BASE, _BASE, output_differs=True)
        msg = diff.explain()
        assert "NO provenance changes detected" in msg
        assert "unexplained drift" in msg

    def test_unexplained_message_with_prov_supplied(self):
        diff = ProvenanceComparator().compare(_BASE, _BASE, output_differs=True)
        msg = diff.explain(old_prov=_BASE, new_prov=_BASE)
        assert "NO provenance changes detected" in msg

    def test_rubric_message_without_prov(self):
        new = _make_prov(rubric_version="cccc" * 16)
        diff = ProvenanceComparator().compare(_BASE, new)
        msg = diff.explain()
        assert "rubric_version changed" in msg
        assert "intentional rubric update" in msg
        assert "--update-golden" in msg

    def test_rubric_message_with_prov_includes_hash_abbrev(self):
        new = _make_prov(rubric_version="cccc" * 16)
        diff = ProvenanceComparator().compare(_BASE, new)
        msg = diff.explain(old_prov=_BASE, new_prov=new)
        assert "aaaaaaaa" in msg   # first 8 chars of _BASE rubric_version
        assert "cccccccc" in msg   # first 8 chars of new rubric_version

    def test_policy_message(self):
        new = _make_prov(policy_version="dddd" * 16)
        diff = ProvenanceComparator().compare(_BASE, new)
        msg = diff.explain()
        assert "policy_version changed" in msg
        assert "intentional policy update" in msg

    def test_harness_message_with_prov_shows_versions(self):
        new = _make_prov(harness_version="newcommit999")
        diff = ProvenanceComparator().compare(_BASE, new)
        msg = diff.explain(old_prov=_BASE, new_prov=new)
        assert "harness_version changed" in msg
        assert "abc123def456" in msg
        assert "newcommit999" in msg

    def test_model_message_shows_name_and_versions(self):
        new = _make_prov(model_refs={"yolo": "v7_yolov26m", "qwen": "qwen2.5-vl-32b-instruct"})
        diff = ProvenanceComparator().compare(_BASE, new)
        msg = diff.explain()
        assert "yolo" in msg
        assert "v6_yolov26m" in msg
        assert "v7_yolov26m" in msg

    def test_schema_message(self):
        new = _make_prov(schema_version="2.0.0")
        diff = ProvenanceComparator().compare(_BASE, new)
        msg = diff.explain()
        assert "schema_version changed" in msg

    def test_no_change_message(self):
        diff = ProvenanceComparator().compare(_BASE, _BASE, output_differs=False)
        msg = diff.explain()
        assert "no meaningful" in msg.lower() or "unexplained" not in msg

    def test_golden_output_prefix_in_message(self):
        new = _make_prov(rubric_version="cccc" * 16)
        diff = ProvenanceComparator().compare(_BASE, new)
        msg = diff.explain()
        assert msg.startswith("Golden output changed:")


# ---------------------------------------------------------------------------
# ProvenanceDiff.changed_components
# ---------------------------------------------------------------------------

class TestChangedComponents:

    def test_empty_when_no_change(self):
        diff = ProvenanceComparator().compare(_BASE, _BASE)
        assert diff.changed_components == []

    def test_rubric_only(self):
        diff = ProvenanceComparator().compare(_BASE, _make_prov(rubric_version="x" * 64))
        assert diff.changed_components == ["rubric_version"]

    def test_all_components_sorted(self):
        new = _make_prov(
            schema_version="2.0.0",
            rubric_version="c" * 64,
            policy_version="d" * 64,
            harness_version="new",
            model_refs={"yolo": "v7"},
        )
        diff = ProvenanceComparator().compare(_BASE, new)
        comps = diff.changed_components
        assert set(comps) == {"schema_version", "rubric_version", "policy_version",
                               "harness_version", "model_refs"}
        assert comps == sorted(comps)


# ---------------------------------------------------------------------------
# ProvenanceChangeLog — basic operations
# ---------------------------------------------------------------------------

class TestProvenanceChangeLogBasic:

    @pytest.fixture
    def tmp_log(self, tmp_path: Path) -> ProvenanceChangeLog:
        return ProvenanceChangeLog(tmp_path / "changelog.json")

    def test_load_empty_when_file_missing(self, tmp_log: ProvenanceChangeLog):
        assert tmp_log.load() == []

    def test_append_creates_file(self, tmp_path: Path):
        log = ProvenanceChangeLog(tmp_path / "sub" / "changelog.json")
        log.append("fix1", None, _BASE, ["rubric_version"])
        assert log._path.exists()

    def test_append_single_entry(self, tmp_log: ProvenanceChangeLog):
        tmp_log.append("fix1", _BASE, _make_prov(rubric_version="c" * 64), ["rubric_version"])
        entries = tmp_log.load()
        assert len(entries) == 1
        assert entries[0]["fixture_id"] == "fix1"
        assert entries[0]["changed_components"] == ["rubric_version"]

    def test_append_multiple_entries_preserved(self, tmp_log: ProvenanceChangeLog):
        tmp_log.append("fix1", None, _BASE, ["rubric_version"])
        tmp_log.append("fix2", None, _BASE, ["policy_version"])
        tmp_log.append("fix1", _BASE, _make_prov(harness_version="new"), ["harness_version"])
        entries = tmp_log.load()
        assert len(entries) == 3
        assert entries[0]["fixture_id"] == "fix1"
        assert entries[1]["fixture_id"] == "fix2"
        assert entries[2]["changed_components"] == ["harness_version"]

    def test_load_returns_list_from_valid_json(self, tmp_path: Path):
        p = tmp_path / "log.json"
        p.write_text(json.dumps([{"fixture_id": "x", "changed_components": []}]), encoding="utf-8")
        log = ProvenanceChangeLog(p)
        entries = log.load()
        assert len(entries) == 1

    def test_load_returns_empty_on_corrupt_json(self, tmp_path: Path):
        p = tmp_path / "log.json"
        p.write_text("NOT JSON {{{", encoding="utf-8")
        log = ProvenanceChangeLog(p)
        assert log.load() == []

    def test_append_uses_utc_timestamp_when_not_supplied(self, tmp_log: ProvenanceChangeLog):
        tmp_log.append("fix1", None, _BASE, [])
        entry = tmp_log.load()[0]
        assert "T" in entry["timestamp"]  # ISO-8601 format
        assert "+00:00" in entry["timestamp"] or "Z" in entry["timestamp"] or "UTC" in entry["timestamp"]

    def test_append_uses_supplied_timestamp(self, tmp_log: ProvenanceChangeLog):
        ts = "2026-01-15T10:30:00+00:00"
        tmp_log.append("fix1", None, _BASE, [], timestamp=ts)
        assert tmp_log.load()[0]["timestamp"] == ts

    def test_changed_components_stored_sorted(self, tmp_log: ProvenanceChangeLog):
        tmp_log.append("fix1", None, _BASE, ["rubric_version", "harness_version", "model_refs"])
        entry = tmp_log.load()[0]
        comps = entry["changed_components"]
        assert comps == sorted(comps)


# ---------------------------------------------------------------------------
# ProvenanceChangeLog — query methods
# ---------------------------------------------------------------------------

class TestProvenanceChangeLogQueries:

    @pytest.fixture
    def populated_log(self, tmp_path: Path) -> ProvenanceChangeLog:
        log = ProvenanceChangeLog(tmp_path / "changelog.json")
        log.append("fix1", None, _BASE, ["rubric_version"],
                   timestamp="2026-01-01T00:00:00+00:00")
        log.append("fix2", None, _BASE, ["policy_version"],
                   timestamp="2026-01-02T00:00:00+00:00")
        log.append("fix1", _BASE, _make_prov(rubric_version="c" * 64), ["rubric_version"],
                   timestamp="2026-01-03T00:00:00+00:00")
        log.append("fix3", None, _BASE, ["model_refs", "harness_version"],
                   timestamp="2026-01-04T00:00:00+00:00")
        return log

    def test_last_change_for_component_returns_most_recent(
        self, populated_log: ProvenanceChangeLog
    ):
        entry = populated_log.last_change_for_component("rubric_version")
        assert entry is not None
        assert entry["fixture_id"] == "fix1"
        assert entry["timestamp"] == "2026-01-03T00:00:00+00:00"  # the later entry

    def test_last_change_for_component_returns_none_when_absent(
        self, populated_log: ProvenanceChangeLog
    ):
        entry = populated_log.last_change_for_component("schema_version")
        assert entry is None

    def test_fixtures_affected_by_rubric(self, populated_log: ProvenanceChangeLog):
        affected = populated_log.fixtures_affected_by("rubric_version")
        assert set(affected) == {"fix1"}

    def test_fixtures_affected_by_policy(self, populated_log: ProvenanceChangeLog):
        affected = populated_log.fixtures_affected_by("policy_version")
        assert affected == ["fix2"]

    def test_fixtures_affected_by_deduplicates(self, populated_log: ProvenanceChangeLog):
        # fix1 appears twice in rubric_version entries — should only appear once
        affected = populated_log.fixtures_affected_by("rubric_version")
        assert len(affected) == 1

    def test_fixtures_affected_by_multiple_components(self, populated_log: ProvenanceChangeLog):
        affected = populated_log.fixtures_affected_by("model_refs")
        assert "fix3" in affected

    def test_fixtures_affected_by_empty_when_none_match(self, populated_log: ProvenanceChangeLog):
        affected = populated_log.fixtures_affected_by("schema_version")
        assert affected == []

    def test_last_change_per_component_covers_all_seen(
        self, populated_log: ProvenanceChangeLog
    ):
        summary = populated_log.last_change_per_component()
        assert "rubric_version" in summary
        assert "policy_version" in summary
        assert "model_refs" in summary
        assert "harness_version" in summary
        assert "schema_version" not in summary

    def test_last_change_per_component_points_to_latest_entry(
        self, populated_log: ProvenanceChangeLog
    ):
        summary = populated_log.last_change_per_component()
        # rubric_version last appears in the fix1 entry at 2026-01-03
        assert summary["rubric_version"]["timestamp"] == "2026-01-03T00:00:00+00:00"


# ---------------------------------------------------------------------------
# ProvenanceChangeLog — empty changelog edge cases
# ---------------------------------------------------------------------------

class TestProvenanceChangeLogEdgeCases:

    def test_last_change_for_component_on_empty_log(self, tmp_path: Path):
        log = ProvenanceChangeLog(tmp_path / "empty.json")
        assert log.last_change_for_component("rubric_version") is None

    def test_fixtures_affected_by_on_empty_log(self, tmp_path: Path):
        log = ProvenanceChangeLog(tmp_path / "empty.json")
        assert log.fixtures_affected_by("rubric_version") == []

    def test_last_change_per_component_on_empty_log(self, tmp_path: Path):
        log = ProvenanceChangeLog(tmp_path / "empty.json")
        assert log.last_change_per_component() == {}
