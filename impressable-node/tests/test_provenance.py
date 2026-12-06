"""
Tests for the provenance tracking system.

Coverage:
  - ProvenanceHeader shape and immutability
  - Version computation helpers (rubric, policy, harness)
  - build_provenance factory
  - FamilyResult (contracts.py) carries provenance
  - DecisionRecord (contracts.py) carries pipeline_run_id
  - FamilyResult (pipeline_records.py) carries provenance
  - DecisionRecord (pipeline_records.py) carries provenance
  - GradeReport carries provenance
  - WorkspaceReadModel.to_dict() includes provenance at top level
  - WorkspaceReadModel.from_result() and from_partial() propagate provenance
  - Provenance fields are non-empty on all canonical outputs
  - replay golden output includes provenance key
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from app.core.provenance import (
    ProvenanceChangeKind,
    SCHEMA_VERSION,
    ProvenanceHeader,
    build_provenance,
    compare_provenance,
    compute_policy_version,
    compute_rubric_version,
    get_harness_version,
)


# ---------------------------------------------------------------------------
# ProvenanceHeader unit tests
# ---------------------------------------------------------------------------

class TestProvenanceHeader:
    def test_build_returns_header(self):
        prov = build_provenance()
        assert isinstance(prov, ProvenanceHeader)

    def test_schema_version_is_semver(self):
        prov = build_provenance()
        assert re.match(r"^\d+\.\d+\.\d+$", prov.schema_version), (
            f"schema_version {prov.schema_version!r} is not semver"
        )

    def test_schema_version_matches_constant(self):
        prov = build_provenance()
        assert prov.schema_version == SCHEMA_VERSION

    def test_rubric_version_is_hex_or_sentinel(self):
        ver = compute_rubric_version()
        # Either a 64-char SHA-256 hex digest or the fallback sentinel
        assert re.match(r"^[0-9a-f]{64}$", ver) or ver == "unknown-rubric"

    def test_policy_version_is_hex_or_sentinel(self):
        ver = compute_policy_version()
        assert re.match(r"^[0-9a-f]{64}$", ver) or ver == "unknown-policy"

    def test_harness_version_is_nonempty(self):
        ver = get_harness_version()
        assert ver, "harness_version must be non-empty"

    def test_pipeline_run_id_is_uuid(self):
        prov = build_provenance()
        # Should parse as a valid UUID
        parsed = uuid.UUID(prov.pipeline_run_id)
        assert str(parsed) == prov.pipeline_run_id

    def test_explicit_run_id_preserved(self):
        run_id = str(uuid.uuid4())
        prov = build_provenance(run_id=run_id)
        assert prov.pipeline_run_id == run_id

    def test_created_at_is_iso(self):
        prov = build_provenance()
        # Quick ISO-8601 sanity: starts with a 4-digit year and contains T
        assert re.match(r"^\d{4}-\d{2}-\d{2}T", prov.created_at)

    def test_model_refs_populated(self):
        prov = build_provenance(model_refs={"yolo": "v6", "qwen": "qwen2.5-vl-32b"})
        assert prov.model_refs == {"yolo": "v6", "qwen": "qwen2.5-vl-32b"}

    def test_model_refs_empty_by_default(self):
        prov = build_provenance()
        assert prov.model_refs == {}

    def test_two_builds_differ_by_run_id(self):
        p1 = build_provenance()
        p2 = build_provenance()
        assert p1.pipeline_run_id != p2.pipeline_run_id

    def test_two_builds_same_rubric_version(self):
        # Rubric file doesn't change between builds
        p1 = build_provenance()
        p2 = build_provenance()
        assert p1.rubric_version == p2.rubric_version

    def test_immutability(self):
        prov = build_provenance()
        with pytest.raises(Exception):
            prov.schema_version = "9.9.9"  # type: ignore[misc]

    def test_rubric_version_changes_with_content(self):
        """Different rubric content → different rubric_version."""
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            base = Path(tmp)
            f1 = base / "rubric_a.yaml"
            f2 = base / "rubric_b.yaml"
            f1.write_text("version: 1\n")
            f2.write_text("version: 2\n")
            v1 = compute_rubric_version(f1)
            v2 = compute_rubric_version(f2)
            assert v1 != v2

    def test_rubric_version_stable_same_content(self):
        """Same content → same rubric_version (deterministic)."""
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            f = Path(tmp) / "rubric.yaml"
            f.write_text("version: 1\nfamilies: {}\n")
            v1 = compute_rubric_version(f)
            v2 = compute_rubric_version(f)
            assert v1 == v2

    def test_rubric_missing_file_returns_sentinel(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            missing = Path(tmp) / "does_not_exist.yaml"
            ver = compute_rubric_version(missing)
            assert ver == "unknown-rubric"

    def test_header_serializes_to_dict(self):
        prov = build_provenance(model_refs={"yolo": "v6"})
        d = prov.model_dump()
        assert d["schema_version"] == SCHEMA_VERSION
        assert "rubric_version" in d
        assert "policy_version" in d
        assert "harness_version" in d
        assert "model_refs" in d
        assert "pipeline_run_id" in d
        assert "created_at" in d

    def test_header_round_trips_json(self):
        prov = build_provenance(model_refs={"gemma": "gemma-3-27b-it"})
        dumped = prov.model_dump()
        restored = ProvenanceHeader(**dumped)
        assert restored.schema_version == prov.schema_version
        assert restored.pipeline_run_id == prov.pipeline_run_id
        assert restored.model_refs == prov.model_refs


class TestProvenanceComparison:
    def test_runtime_only_change_classified(self):
        left = build_provenance(model_refs={"yolo": "v6"})
        right = left.model_copy(update={
            "pipeline_run_id": str(uuid.uuid4()),
            "created_at": "2026-01-01T00:00:00+00:00",
        })
        cmp = compare_provenance(left, right)
        assert cmp.kind == ProvenanceChangeKind.RUNTIME_ONLY

    def test_model_change_classified(self):
        left = build_provenance(model_refs={"yolo": "v6"})
        right = left.model_copy(update={"model_refs": {"yolo": "v7"}})
        cmp = compare_provenance(left, right)
        assert cmp.kind == ProvenanceChangeKind.MODEL

    def test_policy_change_classified(self):
        left = build_provenance()
        right = left.model_copy(update={"policy_version": "new-policy"})
        cmp = compare_provenance(left, right)
        assert cmp.kind == ProvenanceChangeKind.POLICY

    def test_missing_provenance_classified(self):
        cmp = compare_provenance(None, build_provenance())
        assert cmp.kind == ProvenanceChangeKind.MISSING


# ---------------------------------------------------------------------------
# FamilyResult (contracts.py) provenance attachment
# ---------------------------------------------------------------------------

class TestContractsFamilyResultProvenance:
    def _make_family_result(self, provenance=None):
        from app.harness.contracts import (
            DetectionSection,
            FamilyResult,
            IdentitySection,
            LocationSection,
            ViewSlot,
        )
        return FamilyResult(
            identity=IdentitySection(id="test-1", defect_type="crease_bend", class_id=2),
            location=LocationSection(view=ViewSlot.FRONT_FLAT, bbox=[10.0, 20.0, 50.0, 30.0]),
            detection=DetectionSection(confidence=0.75),
            provenance=provenance,
        )

    def test_provenance_none_by_default(self):
        fr = self._make_family_result()
        assert fr.provenance is None

    def test_provenance_attached(self):
        prov = build_provenance(model_refs={"yolo": "v6"})
        fr = self._make_family_result(provenance=prov)
        assert fr.provenance is not None
        assert fr.provenance.schema_version == SCHEMA_VERSION
        assert fr.provenance.pipeline_run_id == prov.pipeline_run_id

    def test_provenance_serializes(self):
        prov = build_provenance()
        fr = self._make_family_result(provenance=prov)
        d = fr.model_dump()
        assert "provenance" in d
        assert d["provenance"]["schema_version"] == SCHEMA_VERSION

    def test_provenance_shared_across_results_same_run(self):
        """Same run → same provenance object (by value)."""
        prov = build_provenance()
        fr1 = self._make_family_result(provenance=prov)
        fr2 = self._make_family_result(provenance=prov)
        assert fr1.provenance.pipeline_run_id == fr2.provenance.pipeline_run_id


# ---------------------------------------------------------------------------
# DecisionRecord (contracts.py) pipeline_run_id
# ---------------------------------------------------------------------------

class TestContractsDecisionRecordRunId:
    def _make_decision(self, run_id=None):
        from app.harness.contracts import DecisionRecord, TrustTier
        return DecisionRecord(
            detection_id="det-1",
            final_decision="accept",
            trust_tier=TrustTier.HIGH,
            confidence=0.85,
            pipeline_run_id=run_id,
        )

    def test_run_id_none_by_default(self):
        dr = self._make_decision()
        assert dr.pipeline_run_id is None

    def test_run_id_stored(self):
        run_id = str(uuid.uuid4())
        dr = self._make_decision(run_id=run_id)
        assert dr.pipeline_run_id == run_id

    def test_run_id_matches_provenance(self):
        prov = build_provenance()
        dr = self._make_decision(run_id=prov.pipeline_run_id)
        assert dr.pipeline_run_id == prov.pipeline_run_id


# ---------------------------------------------------------------------------
# FamilyResult (pipeline_records.py) provenance attachment
# ---------------------------------------------------------------------------

class TestPipelineRecordsFamilyResultProvenance:
    def _make_family_result(self, provenance=None):
        from app.models.pipeline_records import FamilyResult
        return FamilyResult(
            job_id="job-1",
            scout_record_id="scout-1",
            defect_type="crease_bend",
            provenance=provenance,
        )

    def test_provenance_none_by_default(self):
        fr = self._make_family_result()
        assert fr.provenance is None

    def test_provenance_attached(self):
        prov = build_provenance(model_refs={"yolo": "v6", "qwen": "qwen2.5-vl-32b"})
        fr = self._make_family_result(provenance=prov)
        assert fr.provenance is not None
        assert fr.provenance.rubric_version == prov.rubric_version

    def test_provenance_survives_json_round_trip(self):
        prov = build_provenance(model_refs={"yolo": "v6"})
        fr = self._make_family_result(provenance=prov)
        raw = fr.model_dump_json()
        restored = type(fr).model_validate_json(raw)
        assert restored.provenance is not None
        assert restored.provenance.pipeline_run_id == prov.pipeline_run_id


# ---------------------------------------------------------------------------
# DecisionRecord (pipeline_records.py) provenance attachment
# ---------------------------------------------------------------------------

class TestPipelineRecordsDecisionRecordProvenance:
    def _make_decision(self, provenance=None):
        from app.models.pipeline_records import DecisionRecord
        return DecisionRecord(
            job_id="job-1",
            current_grade="7.0",
            potential_grade="8.0",
            provenance=provenance,
        )

    def test_provenance_none_by_default(self):
        dr = self._make_decision()
        assert dr.provenance is None

    def test_provenance_attached(self):
        prov = build_provenance()
        dr = self._make_decision(provenance=prov)
        assert dr.provenance is not None
        assert dr.provenance.schema_version == SCHEMA_VERSION


# ---------------------------------------------------------------------------
# GradeReport provenance
# ---------------------------------------------------------------------------

class TestGradeReportProvenance:
    def _make_grade_report(self, provenance=None):
        from app.core.workspace_read_model import GradeReport
        return GradeReport(
            comic_id="test-comic",
            current_grade="8.0",
            potential_grade="9.0",
            grade_confidence=0.80,
            provenance=provenance,
        )

    def test_provenance_none_by_default(self):
        gr = self._make_grade_report()
        assert gr.provenance is None

    def test_provenance_attached(self):
        prov = build_provenance(model_refs={"yolo": "v6"})
        gr = self._make_grade_report(provenance=prov)
        assert gr.provenance is not None
        assert gr.provenance.pipeline_run_id == prov.pipeline_run_id

    def test_provenance_in_model_dump(self):
        prov = build_provenance()
        gr = self._make_grade_report(provenance=prov)
        d = gr.model_dump()
        assert "provenance" in d
        assert d["provenance"]["schema_version"] == SCHEMA_VERSION


# ---------------------------------------------------------------------------
# WorkspaceReadModel provenance propagation
# ---------------------------------------------------------------------------

def _make_minimal_result(comic_id: str = "comic-1"):
    """Build a minimal PremiumGradeResult for WorkspaceReadModel construction."""
    from app.models.premium import PremiumGradeResult, PressingAnalysis
    return PremiumGradeResult(
        comic_id=comic_id,
        current_grade="?",
        potential_grade="?",
        grade_confidence=0.0,
        views=[],
        defects=[],
        defect_count=0,
        views_processed=2,
        pressing=PressingAnalysis(),
    )


class TestWorkspaceReadModelProvenance:
    def test_from_result_no_provenance(self):
        from app.core.workspace_read_model import WorkspaceReadModel
        result = _make_minimal_result()
        ws = WorkspaceReadModel.from_result(result)
        assert ws.provenance is None
        assert ws.grade_report.provenance is None

    def test_from_result_with_provenance(self):
        from app.core.workspace_read_model import WorkspaceReadModel
        result = _make_minimal_result()
        prov = build_provenance(model_refs={"yolo": "v6", "qwen": "qwen2.5"})
        ws = WorkspaceReadModel.from_result(result, provenance=prov)
        assert ws.provenance is not None
        assert ws.provenance.pipeline_run_id == prov.pipeline_run_id
        # GradeReport should carry the same provenance
        assert ws.grade_report.provenance is not None
        assert ws.grade_report.provenance.pipeline_run_id == prov.pipeline_run_id

    def test_from_partial_with_provenance(self):
        from app.core.workspace_read_model import WorkspaceReadModel
        prov = build_provenance()
        ws = WorkspaceReadModel.from_partial(
            comic_id="comic-2",
            defects=[],
            provenance=prov,
        )
        assert ws.provenance is not None
        assert ws.grade_report.provenance is not None
        assert ws.provenance.pipeline_run_id == prov.pipeline_run_id

    def test_to_dict_without_provenance(self):
        from app.core.workspace_read_model import WorkspaceReadModel
        result = _make_minimal_result()
        ws = WorkspaceReadModel.from_result(result)
        d = ws.to_dict()
        # Key absent when provenance not set (keeps legacy outputs unchanged)
        assert "provenance" not in d

    def test_to_dict_includes_provenance(self):
        from app.core.workspace_read_model import WorkspaceReadModel
        result = _make_minimal_result()
        prov = build_provenance(model_refs={"yolo": "v6"})
        ws = WorkspaceReadModel.from_result(result, provenance=prov)
        d = ws.to_dict()
        assert "provenance" in d
        p = d["provenance"]
        assert p["schema_version"] == SCHEMA_VERSION
        assert p["pipeline_run_id"] == prov.pipeline_run_id
        assert "rubric_version" in p
        assert "policy_version" in p
        assert "harness_version" in p
        assert "created_at" in p

    def test_to_dict_provenance_fields_nonempty(self):
        from app.core.workspace_read_model import WorkspaceReadModel
        result = _make_minimal_result()
        prov = build_provenance(model_refs={"yolo": "v6"})
        ws = WorkspaceReadModel.from_result(result, provenance=prov)
        d = ws.to_dict()
        p = d["provenance"]
        for key in ("schema_version", "rubric_version", "policy_version",
                    "harness_version", "pipeline_run_id", "created_at"):
            assert p[key], f"provenance.{key} must be non-empty"

    def test_provenance_at_top_level_and_in_grade_report(self):
        """Provenance must appear both at top level and inside grade_report."""
        from app.core.workspace_read_model import WorkspaceReadModel
        result = _make_minimal_result()
        prov = build_provenance()
        ws = WorkspaceReadModel.from_result(result, provenance=prov)
        d = ws.to_dict()
        assert "provenance" in d, "provenance must be at top level of to_dict()"
        assert d["grade_report"].get("provenance") is not None, (
            "grade_report must carry provenance"
        )
        # Both should reference the same run
        top_run_id = d["provenance"]["pipeline_run_id"]
        gr_run_id = d["grade_report"]["provenance"]["pipeline_run_id"]
        assert top_run_id == gr_run_id


# ---------------------------------------------------------------------------
# Consistency: same run_id threads through all outputs
# ---------------------------------------------------------------------------

class TestProvenanceConsistency:
    def test_single_run_id_across_outputs(self):
        """All outputs from one pipeline execution share the same run_id."""
        from app.harness.contracts import (
            DetectionSection,
            FamilyResult,
            IdentitySection,
            LocationSection,
            ViewSlot,
        )
        from app.core.workspace_read_model import WorkspaceReadModel

        prov = build_provenance(model_refs={"yolo": "v6", "qwen": "qwen2.5"})

        fr = FamilyResult(
            identity=IdentitySection(id="d1", defect_type="stain", class_id=4),
            location=LocationSection(view=ViewSlot.FRONT_FLAT, bbox=[0.0, 0.0, 100.0, 100.0]),
            detection=DetectionSection(confidence=0.80),
            provenance=prov,
        )

        result = _make_minimal_result()
        ws = WorkspaceReadModel.from_result(result, provenance=prov)

        assert fr.provenance.pipeline_run_id == prov.pipeline_run_id
        assert ws.provenance.pipeline_run_id == prov.pipeline_run_id
        assert ws.grade_report.provenance.pipeline_run_id == prov.pipeline_run_id


# ---------------------------------------------------------------------------
# Replay golden: provenance key present in to_dict output
# ---------------------------------------------------------------------------

class TestGoldenProvenancePresence:
    """Simulate the golden comparison path to verify provenance key appears."""

    def test_to_dict_with_provenance_has_expected_keys(self):
        from app.core.workspace_read_model import WorkspaceReadModel
        result = _make_minimal_result()
        prov = build_provenance()
        ws = WorkspaceReadModel.from_result(result, provenance=prov)
        d = ws.to_dict()

        # All top-level keys expected in the golden output
        for key in ("metadata", "accepted_defects", "notes_and_severities",
                    "review_required", "grade_report", "provenance"):
            assert key in d, f"Expected key {key!r} in to_dict() output"

    def test_provenance_schema_version_in_golden(self):
        from app.core.workspace_read_model import WorkspaceReadModel
        result = _make_minimal_result()
        prov = build_provenance()
        ws = WorkspaceReadModel.from_result(result, provenance=prov)
        d = json.loads(json.dumps(ws.to_dict(), default=str))
        assert d["provenance"]["schema_version"] == SCHEMA_VERSION

    def test_rubric_version_is_64_char_hex_against_real_file(self):
        """If the real family_gate_policies.yaml exists, version is a SHA-256."""
        ver = compute_rubric_version()
        if ver == "unknown-rubric":
            pytest.skip("family_gate_policies.yaml not found in test environment")
        assert len(ver) == 64
        assert re.match(r"^[0-9a-f]{64}$", ver)

    def test_policy_version_is_64_char_hex(self):
        ver = compute_policy_version()
        if ver == "unknown-policy":
            pytest.skip("AcceptanceConfig not importable in test environment")
        assert len(ver) == 64
        assert re.match(r"^[0-9a-f]{64}$", ver)
