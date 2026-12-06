"""
End-to-end replay tests for the comic grading pipeline.

These tests exercise the full decision logic from pre-computed stage outputs
through to grading: trust tier derivation, workspace projections (all 5),
review decision application, and grade computation.

No VLM calls, no image processing — deterministic replay only.

Golden output comparison
------------------------
  If tests/fixtures/replay/golden/{fixture_id}.json exists, the output is
  compared against it field-by-field with a structured diff.  If the file
  does not exist the golden is generated on the first run (safe bootstrap).

  Run ``pytest --update-golden`` to force-regenerate all golden files after
  an intentional policy or rubric change.

Intentional change detection
-----------------------------
  If grading_rules.json or family_gate_policies.yaml has changed (mtime newer
  than the golden file), the test will warn rather than fail, since the diff
  may be expected.  The structured diff is still printed so reviewers can
  confirm it looks right before running ``--update-golden``.

Fixtures (5 scenarios)
-----------------------
  01  clean_high_grade       — 2 minor defects, both HIGH/CONFIRMED, grade 9.0+
  02  heavily_damaged        — 7 defects across families, mixed tiers, grade 3-5
  03  spine_dominant         — spine_stress + spine_issue, grade cap test
  04  review_heavy           — 3 MARGINAL items with accept/reject/correct decisions
  05  partial_resubmission   — pass 1 (low conf) superseded by pass 2, incremental
"""

from __future__ import annotations

import copy
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from app.core.provenance import (
    ProvenanceChangeKind,
    ProvenanceComparator,
    ProvenanceDiff,
    build_provenance,
    compare_provenance,
)
from app.core.provenance_changelog import ProvenanceChangeLog
from app.models.premium import (
    DefectEvidence,
    GeometryMetrics,
    PremiumGradeResult,
    ViewEvidence,
    ViewSlot,
    SeverityLevel,
    PressingAnalysis,
)
from app.core.workspace_read_model import (
    WorkspaceReadModel,
    GradeCalculator,
    ReviewDecision,
    TrustTier,
    _trust_tier,
    _is_accepted,
    _is_review_required,
)

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

_FIXTURES_DIR = Path(__file__).parent / "fixtures" / "replay"
_GOLDEN_DIR = _FIXTURES_DIR / "golden"

_FIXTURE_FILES = [
    "fixture_01_clean_high_grade.json",
    "fixture_02_heavily_damaged.json",
    "fixture_03_spine_dominant.json",
    "fixture_04_review_heavy.json",
    "fixture_05_partial_resubmission.json",
]

# Config files whose mtime we track for intentional-change detection
_RUBRIC_FILES = [
    Path(__file__).parents[1] / "app" / "config" / "grading_rules.json",
    Path(__file__).parents[1] / "app" / "config" / "family_gate_policies.yaml",
]

_CHANGELOG_PATH = _FIXTURES_DIR / "provenance_changelog.json"


# ---------------------------------------------------------------------------
# pytest option
# ---------------------------------------------------------------------------

def pytest_addoption(parser):
    """Registered via conftest; duplicated here for discoverability."""
    try:
        parser.addoption(
            "--update-golden",
            action="store_true",
            default=False,
            help="Regenerate golden fixture files instead of comparing against them.",
        )
    except ValueError:
        pass  # already added by conftest


# ---------------------------------------------------------------------------
# ReplayFixture
# ---------------------------------------------------------------------------

@dataclass
class ReplayFixture:
    """
    Frozen, deterministic representation of a complete grading job.

    Loaded from a JSON file in tests/fixtures/replay/.  Contains:
      - Pre-computed DefectEvidence items (no VLM calls needed)
      - Review decisions to apply to MARGINAL items
      - Comic / session metadata for WorkspaceReadModel construction
      - Expected grade range (min, max) for sanity checks
    """

    fixture_id: str
    description: str
    expected_grade_min: float
    expected_grade_max: float
    comic_id: str
    metadata: Dict[str, Any]
    defects: List[DefectEvidence]
    review_decisions: List[Dict[str, Any]]
    result_meta: Dict[str, Any]

    # Optional pass-1 / pass-2 evidence for resubmission fixtures
    pass_1_defects: List[DefectEvidence] = field(default_factory=list)
    pass_2_defects: List[DefectEvidence] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> "ReplayFixture":
        data = json.loads(path.read_text(encoding="utf-8"))

        defects = [_deserialize_defect(d) for d in data.get("defects", [])]
        pass_1 = [_deserialize_defect(d) for d in data.get("pass_1_defects", [])]
        pass_2 = [_deserialize_defect(d) for d in data.get("pass_2_defects", [])]

        return cls(
            fixture_id=data["fixture_id"],
            description=data.get("description", ""),
            expected_grade_min=float(data.get("expected_grade_min", 0.5)),
            expected_grade_max=float(data.get("expected_grade_max", 10.0)),
            comic_id=data.get("intake", {}).get("comic_id", data["fixture_id"]),
            metadata=data.get("metadata", {}),
            defects=defects,
            review_decisions=data.get("review_decisions", []),
            result_meta=data.get("result_meta", {}),
            pass_1_defects=pass_1,
            pass_2_defects=pass_2,
        )


def _deserialize_defect(d: Dict[str, Any]) -> DefectEvidence:
    """Coerce raw fixture dict to DefectEvidence, tolerating missing optional fields."""
    d = dict(d)  # shallow copy

    # Coerce enums
    d["view"] = ViewSlot(d["view"])
    d["severity"] = SeverityLevel(d.get("severity", "minor"))

    # Geometry sub-model
    if "geometry" in d and isinstance(d["geometry"], dict):
        d["geometry"] = GeometryMetrics(**d["geometry"])
    else:
        d.setdefault("geometry", GeometryMetrics())

    # Prune keys that aren't DefectEvidence fields
    _KNOWN_FIELDS = set(DefectEvidence.model_fields.keys())
    d = {k: v for k, v in d.items() if k in _KNOWN_FIELDS}

    return DefectEvidence(**d)


# ---------------------------------------------------------------------------
# ReplayRunner
# ---------------------------------------------------------------------------

class ReplayRunner:
    """
    Runs the harness decision logic on pre-computed stage outputs.

    No VLM calls, no image loading — pure deterministic replay.

    Steps:
      1. Take the pre-computed DefectEvidence list from the fixture.
      2. Apply review decisions to MARGINAL items (accept/reject/correct).
      3. Build a PremiumGradeResult wrapper for WorkspaceReadModel.
      4. Run WorkspaceReadModel.from_result() to produce all 5 projections.
    """

    def __init__(self, calculator: Optional[GradeCalculator] = None):
        self._calculator = calculator or GradeCalculator()

    def run(self, fixture: ReplayFixture) -> WorkspaceReadModel:
        """Execute full replay and return the completed WorkspaceReadModel."""
        defects = list(fixture.defects)

        # Apply review decisions before building the model
        defects = self._apply_review_decisions(defects, fixture.review_decisions)

        # Build a minimal PremiumGradeResult so we can use from_result()
        result = self._build_result(fixture, defects)

        return WorkspaceReadModel.from_result(
            result,
            metadata=fixture.metadata,
            calculator=self._calculator,
            provenance=self._build_provenance(fixture),
        )

    def run_pass1(self, fixture: ReplayFixture) -> WorkspaceReadModel:
        """Run only pass-1 defects (for resubmission fixtures)."""
        if not fixture.pass_1_defects:
            raise ValueError(f"Fixture {fixture.fixture_id} has no pass_1_defects")
        result = self._build_result(fixture, fixture.pass_1_defects)
        return WorkspaceReadModel.from_result(
            result,
            metadata=fixture.metadata,
            calculator=self._calculator,
            provenance=self._build_provenance(fixture),
        )

    def run_merged(self, fixture: ReplayFixture) -> WorkspaceReadModel:
        """Run pass-1 + pass-2 merged defects (for resubmission fixtures)."""
        merged = _merge_passes(fixture.pass_1_defects, fixture.pass_2_defects)
        result = self._build_result(fixture, merged)
        return WorkspaceReadModel.from_result(
            result,
            metadata=fixture.metadata,
            calculator=self._calculator,
            provenance=self._build_provenance(fixture),
        )

    # -----------------------------------------------------------------------
    # Review decision application
    # -----------------------------------------------------------------------

    @staticmethod
    def _apply_review_decisions(
        defects: List[DefectEvidence],
        decisions: List[Dict[str, Any]],
    ) -> List[DefectEvidence]:
        """Apply accept / reject / correct decisions to MARGINAL items.

        ACCEPT  → promote to consensus_count=2 (CONFIRMED tier)
        REJECT  → remove from list
        CORRECT → promote + change defect_type to corrected_type
        """
        if not decisions:
            return defects

        decision_map: Dict[str, Dict[str, Any]] = {
            rd["defect_id"]: rd for rd in decisions
        }

        result: List[DefectEvidence] = []
        for e in defects:
            rd = decision_map.get(e.id)
            if rd is None:
                result.append(e)
                continue

            action = rd.get("decision", "")
            if action == "reject":
                continue  # drop from list

            # accept or correct: promote to CONFIRMED (consensus_count=2)
            updated = e.model_copy(deep=True)
            updated.__dict__["consensus_count"] = 2
            if action == "correct" and rd.get("corrected_type"):
                updated.__dict__["defect_type"] = rd["corrected_type"]

            result.append(updated)

        return result

    # -----------------------------------------------------------------------
    # PremiumGradeResult builder
    # -----------------------------------------------------------------------

    @staticmethod
    def _build_result(
        fixture: ReplayFixture,
        defects: List[DefectEvidence],
    ) -> PremiumGradeResult:
        meta = fixture.result_meta
        views_processed = meta.get("views_processed", 2)

        # Build per-view ViewEvidence containers
        view_map: Dict[str, List[DefectEvidence]] = {}
        for d in defects:
            view_val = d.view.value if isinstance(d.view, ViewSlot) else str(d.view)
            view_map.setdefault(view_val, []).append(d)

        views = [
            ViewEvidence(
                view=ViewSlot(v),
                image_width=800,
                image_height=1000,
                defects=items,
            )
            for v, items in view_map.items()
        ]

        return PremiumGradeResult(
            comic_id=fixture.comic_id,
            current_grade="?",       # computed by GradeCalculator
            potential_grade="?",
            grade_confidence=0.0,
            views=views,
            defects=defects,
            defect_count=len(defects),
            views_processed=views_processed,
            page_quality=meta.get("page_quality"),
            warnings=list(meta.get("warnings", [])),
            pressing=PressingAnalysis(),
        )

    @staticmethod
    def _build_provenance(fixture: ReplayFixture):
        meta = fixture.result_meta or {}
        model_refs = meta.get("model_refs") or {}
        run_id = meta.get("pipeline_run_id")
        return build_provenance(model_refs=model_refs, run_id=run_id)


def _merge_passes(
    pass1: List[DefectEvidence],
    pass2: List[DefectEvidence],
) -> List[DefectEvidence]:
    """Merge two detection passes, keeping higher-confidence wins per bbox overlap.

    A simple IoU-based deduplication: if a pass-2 detection overlaps a pass-1
    detection of the same class at IoU > 0.4, the pass-2 detection wins.
    """
    merged: List[DefectEvidence] = list(pass2)

    for p1 in pass1:
        dominated = any(
            _bbox_iou(p1.bbox, p2.bbox) > 0.4 and p1.defect_type == p2.defect_type
            for p2 in pass2
        )
        if not dominated:
            merged.append(p1)

    return merged


def _bbox_iou(a: List[float], b: List[float]) -> float:
    """Compute IoU between two [x, y, w, h] boxes."""
    ax1, ay1 = a[0], a[1]
    ax2, ay2 = a[0] + a[2], a[1] + a[3]
    bx1, by1 = b[0], b[1]
    bx2, by2 = b[0] + b[2], b[1] + b[3]

    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)

    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter == 0.0:
        return 0.0

    area_a = (ax2 - ax1) * (ay2 - ay1)
    area_b = (bx2 - bx1) * (by2 - by1)
    return inter / (area_a + area_b - inter)


# ---------------------------------------------------------------------------
# ProjectionDriftValidator
# ---------------------------------------------------------------------------

class ProjectionDriftValidator:
    """
    Checks internal consistency of all five WorkspaceReadModel projections.

    Run as part of every replay test.  A failed validation indicates a
    regression in the projection logic — not a policy change.
    """

    def validate(self, ws: WorkspaceReadModel) -> List[str]:
        """Return a list of consistency errors (empty = all OK)."""
        errors: List[str] = []
        errors.extend(self._check_metadata(ws))
        errors.extend(self._check_accepted(ws))
        errors.extend(self._check_notes(ws))
        errors.extend(self._check_review(ws))
        errors.extend(self._check_grade(ws))
        errors.extend(self._check_cross_projection(ws))
        return errors

    def _check_metadata(self, ws: WorkspaceReadModel) -> List[str]:
        errs = []
        if not ws.metadata.comic_id:
            errs.append("metadata.comic_id is empty")
        return errs

    def _check_accepted(self, ws: WorkspaceReadModel) -> List[str]:
        errs = []
        ad = ws.accepted_defects
        if ad.total_count != len(ad.items):
            errs.append(
                f"accepted_defects.total_count={ad.total_count} "
                f"!= len(items)={len(ad.items)}"
            )
        family_total = sum(len(fg.defects) for fg in ad.families)
        if family_total != ad.total_count:
            errs.append(
                f"sum of family defect counts={family_total} "
                f"!= total_count={ad.total_count}"
            )
        # All accepted items must have severity_score ≥ 1
        for item in ad.items:
            if item.severity_score < 1:
                errs.append(f"accepted item {item.id} has severity_score < 1")
        # Families should be sorted worst-first
        scores = [fg.worst_severity_score for fg in ad.families]
        if scores != sorted(scores, reverse=True):
            errs.append("accepted_defects.families not sorted worst-first by severity")
        return errs

    def _check_notes(self, ws: WorkspaceReadModel) -> List[str]:
        errs = []
        # notes count must equal accepted count
        notes_count = len(ws.notes.items)
        accepted_count = ws.accepted_defects.total_count
        if notes_count != accepted_count:
            errs.append(
                f"notes.items count={notes_count} != accepted_count={accepted_count}"
            )
        # notes sorted severity descending
        scores = [n.severity_score for n in ws.notes.items]
        if scores != sorted(scores, reverse=True):
            errs.append("notes.items not sorted by severity descending")
        return errs

    def _check_review(self, ws: WorkspaceReadModel) -> List[str]:
        errs = []
        rv = ws.review_required
        if rv.total_count != len(rv.items):
            errs.append(
                f"review_required.total_count={rv.total_count} "
                f"!= len(items)={len(rv.items)}"
            )
        # All review items must have at least one reason code
        for item in rv.items:
            if not item.reason_codes:
                errs.append(f"review item {item.id} has no reason_codes")
        return errs

    def _check_grade(self, ws: WorkspaceReadModel) -> List[str]:
        errs = []
        gr = ws.grade_report
        if not gr.current_grade:
            errs.append("grade_report.current_grade is empty")
        if not gr.potential_grade:
            errs.append("grade_report.potential_grade is empty")
        if not (0.0 <= gr.grade_confidence <= 1.0):
            errs.append(
                f"grade_report.grade_confidence={gr.grade_confidence} out of [0,1]"
            )
        return errs

    def _check_cross_projection(self, ws: WorkspaceReadModel) -> List[str]:
        """Cross-projection consistency: accepted + review counts match grade inputs."""
        errs = []
        gr = ws.grade_report
        if gr.defects_accepted != ws.accepted_defects.total_count:
            errs.append(
                f"grade_report.defects_accepted={gr.defects_accepted} "
                f"!= accepted_defects.total_count={ws.accepted_defects.total_count}"
            )
        if gr.defects_pending_review != ws.review_required.total_count:
            errs.append(
                f"grade_report.defects_pending_review={gr.defects_pending_review} "
                f"!= review_required.total_count={ws.review_required.total_count}"
            )
        return errs


# ---------------------------------------------------------------------------
# Golden file management
# ---------------------------------------------------------------------------

class GoldenManager:
    """Reads, writes, diffs, and explains golden fixture files.

    Provenance-aware: when a golden comparison fails, ``build_failure_message``
    classifies the change (rubric? policy? model? unexplained drift?) and
    returns a human-readable message with old→new hash values.

    Changelog: every call to ``write`` records the provenance diff to
    ``_CHANGELOG_PATH`` so the history of intentional golden updates is
    preserved for auditing.
    """

    def __init__(
        self,
        golden_dir: Path = _GOLDEN_DIR,
        changelog_path: Optional[Path] = None,
    ) -> None:
        self._dir = golden_dir
        self._dir.mkdir(parents=True, exist_ok=True)
        self._comparator = ProvenanceComparator()
        self._changelog = ProvenanceChangeLog(
            changelog_path or _CHANGELOG_PATH
        )

    def path(self, fixture_id: str) -> Path:
        return self._dir / f"{fixture_id}.json"

    def exists(self, fixture_id: str) -> bool:
        return self.path(fixture_id).exists()

    def write(self, fixture_id: str, ws: WorkspaceReadModel) -> None:
        """Write (or overwrite) the golden file and record the change to the changelog."""
        # Capture old provenance before overwriting
        old_prov: Optional[Dict[str, Any]] = None
        if self.exists(fixture_id):
            try:
                old_prov = self.load(fixture_id).get("provenance")
            except Exception:
                pass

        data = ws.to_dict()
        self.path(fixture_id).write_text(
            json.dumps(data, indent=2, default=str), encoding="utf-8"
        )

        # Record the change to the changelog
        new_prov: Optional[Dict[str, Any]] = (
            json.loads(json.dumps(data, default=str)).get("provenance")
        )
        diff = self._comparator.compare(old_prov, new_prov, output_differs=False)
        self._changelog.append(
            fixture_id=fixture_id,
            old_provenance=old_prov,
            new_provenance=new_prov,
            changed_components=diff.changed_components,
        )

    def load(self, fixture_id: str) -> Dict[str, Any]:
        return json.loads(self.path(fixture_id).read_text(encoding="utf-8"))

    def diff(
        self,
        fixture_id: str,
        actual: WorkspaceReadModel,
    ) -> List[str]:
        """Return structured diff lines (empty = match)."""
        expected = _normalize_runtime_provenance_fields(self.load(fixture_id))
        actual_dict = _normalize_runtime_provenance_fields(
            json.loads(json.dumps(actual.to_dict(), default=str))
        )
        return _dict_diff(expected, actual_dict, path="")

    def provenance_diff(
        self,
        fixture_id: str,
        actual: WorkspaceReadModel,
        output_differs: bool = False,
    ) -> "ProvenanceDiff":
        """Compute a fine-grained ProvenanceDiff between the golden and actual provenance.

        Args:
            fixture_id:     The fixture whose golden file to load.
            actual:         The freshly-run WorkspaceReadModel.
            output_differs: Pass ``True`` (or ``bool(diffs)``) so that
                            ``is_unexplained`` is set correctly when the output
                            changed but no provenance field differs.
        """
        expected = self.load(fixture_id)
        actual_dict = json.loads(json.dumps(actual.to_dict(), default=str))
        return self._comparator.compare(
            expected.get("provenance"),
            actual_dict.get("provenance"),
            output_differs=output_differs,
        )

    def build_failure_message(
        self,
        fixture_id: str,
        actual: WorkspaceReadModel,
        diffs: List[str],
    ) -> str:
        """Build a human-readable golden failure message with provenance context.

        Returns a string suitable for ``pytest.fail()`` or ``warnings.warn()``.
        The message explains *why* the golden changed and advises what to do next.

        Examples::

            "Golden output changed: rubric_version changed (abc12345 → def98765).
             This is likely an intentional rubric update. Run --update-golden to accept.

             Diff:
               grade_report.current_grade: '9.0' → '8.5'"

            "Golden output changed: NO provenance changes detected.
             This is unexplained drift — investigate.

             Diff:
               grade_report.current_grade: '9.0' → '8.0'"
        """
        golden_data = self.load(fixture_id)
        actual_dict = json.loads(json.dumps(actual.to_dict(), default=str))
        old_prov: Optional[Dict[str, Any]] = golden_data.get("provenance")
        new_prov: Optional[Dict[str, Any]] = actual_dict.get("provenance")

        prov_diff = self._comparator.compare(
            old_prov, new_prov, output_differs=bool(diffs)
        )

        explanation = prov_diff.explain(old_prov=old_prov, new_prov=new_prov)
        diff_text = "\n".join(diffs)
        return (
            f"{explanation}\n\n"
            f"Fixture: {fixture_id}\n"
            f"Run pytest --update-golden to refresh.\n\n"
            f"Diff:\n{diff_text}"
        )

    # ------------------------------------------------------------------
    # Legacy / convenience helpers
    # ------------------------------------------------------------------

    def provenance_comparison(
        self,
        fixture_id: str,
        actual: WorkspaceReadModel,
    ):
        """Return a coarse ProvenanceComparison (used by legacy test code)."""
        expected = self.load(fixture_id)
        actual_dict = json.loads(json.dumps(actual.to_dict(), default=str))
        return compare_provenance(
            expected.get("provenance"),
            actual_dict.get("provenance"),
        )

    def rubric_changed_since_golden(self, fixture_id: str) -> bool:
        """Return True if any rubric file is newer than the golden file."""
        golden_path = self.path(fixture_id)
        if not golden_path.exists():
            return False
        golden_mtime = golden_path.stat().st_mtime
        for rpath in _RUBRIC_FILES:
            if rpath.exists() and rpath.stat().st_mtime > golden_mtime:
                return True
        return False


def _normalize_runtime_provenance_fields(value: Any) -> Any:
    """Strip runtime-only provenance churn before structural diffing."""
    if isinstance(value, dict):
        normalized = {
            key: _normalize_runtime_provenance_fields(item)
            for key, item in value.items()
        }
        if "provenance" in normalized and isinstance(normalized["provenance"], dict):
            normalized["provenance"].pop("pipeline_run_id", None)
            normalized["provenance"].pop("created_at", None)
        return normalized
    if isinstance(value, list):
        return [_normalize_runtime_provenance_fields(item) for item in value]
    return value


def _dict_diff(
    expected: Any,
    actual: Any,
    path: str,
    _seen_paths: Optional[set] = None,
) -> List[str]:
    """Recursively diff two JSON-like structures, returning human-readable lines."""
    diffs: List[str] = []

    if _seen_paths is None:
        _seen_paths = set()
    if path in _seen_paths:
        return diffs
    _seen_paths.add(path)

    if type(expected) != type(actual):
        diffs.append(f"  {path}: type {type(expected).__name__} → {type(actual).__name__}")
        return diffs

    if isinstance(expected, dict):
        all_keys = set(expected) | set(actual)
        for k in sorted(all_keys):
            child = f"{path}.{k}" if path else k
            if k not in expected:
                diffs.append(f"  +{child}: {actual[k]!r}")
            elif k not in actual:
                diffs.append(f"  -{child}: {expected[k]!r}")
            else:
                diffs.extend(_dict_diff(expected[k], actual[k], child, _seen_paths))

    elif isinstance(expected, list):
        if len(expected) != len(actual):
            diffs.append(f"  {path}: list len {len(expected)} → {len(actual)}")
            # Show first few element diffs even on length mismatch
            for i in range(min(len(expected), len(actual), 3)):
                diffs.extend(_dict_diff(expected[i], actual[i], f"{path}[{i}]", _seen_paths))
        else:
            for i, (e, a) in enumerate(zip(expected, actual)):
                diffs.extend(_dict_diff(e, a, f"{path}[{i}]", _seen_paths))

    else:
        if isinstance(expected, float) and isinstance(actual, float):
            if abs(expected - actual) < 1e-3:
                return diffs
        if expected != actual:
            diffs.append(f"  {path}: {expected!r} → {actual!r}")

    return diffs


# ---------------------------------------------------------------------------
# Fixtures and parametrize
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
def golden_manager() -> GoldenManager:
    return GoldenManager()


@pytest.fixture(scope="session")
def runner() -> ReplayRunner:
    return ReplayRunner()


@pytest.fixture(scope="session")
def validator() -> ProjectionDriftValidator:
    return ProjectionDriftValidator()


def _load_all_fixtures() -> List[ReplayFixture]:
    fixtures = []
    for fname in _FIXTURE_FILES:
        path = _FIXTURES_DIR / fname
        if path.exists():
            fixtures.append(ReplayFixture.load(path))
    return fixtures


_ALL_FIXTURES = _load_all_fixtures()
_FIXTURE_IDS = [f.fixture_id for f in _ALL_FIXTURES]


# ---------------------------------------------------------------------------
# Main replay test
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("fixture", _ALL_FIXTURES, ids=_FIXTURE_IDS)
def test_replay(
    fixture: ReplayFixture,
    runner: ReplayRunner,
    validator: ProjectionDriftValidator,
    golden_manager: GoldenManager,
    request,
):
    """
    Full pipeline replay: pre-computed defects → workspace → golden comparison.

    For the review_heavy fixture the review decisions are applied first;
    for the partial_resubmission fixture the merged pass is used.
    """
    update_golden = request.config.getoption("--update-golden", default=False)

    # Run the pipeline
    ws = runner.run(fixture)

    # 1. Internal consistency check (always)
    errors = validator.validate(ws)
    assert not errors, (
        f"ProjectionDriftValidator found {len(errors)} errors for {fixture.fixture_id}:\n"
        + "\n".join(errors)
    )

    # 2. Grade sanity check
    _assert_grade_in_range(ws, fixture)

    # 3. Golden comparison
    if update_golden or not golden_manager.exists(fixture.fixture_id):
        golden_manager.write(fixture.fixture_id, ws)
        if update_golden:
            pytest.skip(f"Golden updated for {fixture.fixture_id}")
        # First run: golden just created, test passes
        return

    diffs = golden_manager.diff(fixture.fixture_id, ws)
    if diffs:
        prov_diff = golden_manager.provenance_diff(
            fixture.fixture_id, ws, output_differs=True
        )
        failure_msg = golden_manager.build_failure_message(
            fixture.fixture_id, ws, diffs
        )

        if prov_diff.is_unexplained:
            # No provenance changes but output changed — hard fail so it's investigated
            pytest.fail(failure_msg)
        elif prov_diff.has_any_provenance_change:
            # Provenance-explained change: warn so reviewer can confirm and run
            # --update-golden rather than silently passing
            import warnings as _warnings
            _warnings.warn(
                f"Golden drift for {fixture.fixture_id} "
                f"(provenance changed: {', '.join(prov_diff.changed_components)}):\n"
                f"{failure_msg}",
                UserWarning,
                stacklevel=2,
            )
        elif golden_manager.rubric_changed_since_golden(fixture.fixture_id):
            # Rubric file mtime is newer than golden — likely intentional
            import warnings as _warnings
            _warnings.warn(
                f"Golden drift for {fixture.fixture_id} "
                f"(rubric file changed — may be intentional):\n{failure_msg}",
                UserWarning,
                stacklevel=2,
            )
        else:
            pytest.fail(failure_msg)


# ---------------------------------------------------------------------------
# Review lifecycle test (fixture 04 only)
# ---------------------------------------------------------------------------

def test_review_heavy_lifecycle(runner: ReplayRunner, validator: ProjectionDriftValidator):
    """Verify the full review lifecycle for the review-heavy fixture.

    Checks:
      - Before decisions: 1 HIGH + 3 MARGINAL
      - After apply(accept, reject, correct): 3 accepted, 0 pending review
    """
    fixture = _get_fixture("review_heavy")
    if fixture is None:
        pytest.skip("review_heavy fixture not found")

    # ── Before review ────────────────────────────────────────────────────────
    # Build without applying decisions (override runner to skip them)
    initial_defects = list(fixture.defects)
    pre_result = runner._build_result(fixture, initial_defects)
    ws_pre = WorkspaceReadModel.from_result(pre_result, metadata=fixture.metadata)

    # 1 HIGH (surface_wear, consensus=3), 3 MARGINAL
    assert ws_pre.accepted_defects.total_count == 1, (
        f"Expected 1 auto-accepted defect, got {ws_pre.accepted_defects.total_count}"
    )
    assert ws_pre.review_required.total_count == 3, (
        f"Expected 3 review items, got {ws_pre.review_required.total_count}"
    )

    # ── After review ─────────────────────────────────────────────────────────
    ws_post = runner.run(fixture)  # applies decisions

    errors = validator.validate(ws_post)
    assert not errors, "\n".join(errors)

    # accepted: surface_wear (HIGH) + crease_bend (accepted) + stain (corrected from foxing)
    # rejected: spine_stress
    assert ws_post.accepted_defects.total_count == 3, (
        f"Expected 3 accepted after review, got {ws_post.accepted_defects.total_count}"
    )
    assert ws_post.review_required.total_count == 0, (
        f"Expected 0 pending review after decisions applied, "
        f"got {ws_post.review_required.total_count}"
    )

    # Corrected foxing→stain should appear as stain in accepted defects
    accepted_types = {item.defect_type for item in ws_post.accepted_defects.items}
    assert "stain" in accepted_types, (
        f"Expected corrected 'stain' in accepted defects, got {accepted_types}"
    )
    assert "foxing" not in accepted_types, (
        f"'foxing' should have been corrected to 'stain', accepted_types={accepted_types}"
    )
    assert "spine_stress" not in accepted_types, (
        f"spine_stress should have been rejected, accepted_types={accepted_types}"
    )


# ---------------------------------------------------------------------------
# Partial resubmission test (fixture 05 only)
# ---------------------------------------------------------------------------

def test_partial_resubmission_lifecycle(runner: ReplayRunner, validator: ProjectionDriftValidator):
    """Verify pass-1 → pass-2 merge supersedes low-conf detections."""
    fixture = _get_fixture("partial_resubmission")
    if fixture is None:
        pytest.skip("partial_resubmission fixture not found")

    if not fixture.pass_1_defects or not fixture.pass_2_defects:
        pytest.skip("partial_resubmission fixture missing pass_1/pass_2 data")

    # ── Pass 1 only ──────────────────────────────────────────────────────────
    ws_p1 = runner.run_pass1(fixture)
    errors = validator.validate(ws_p1)
    assert not errors, f"Pass-1 drift errors:\n" + "\n".join(errors)

    # surface_wear (CONFIRMED) accepted; corner_wear (MARGINAL low conf) → review
    assert ws_p1.accepted_defects.total_count == 1
    assert ws_p1.review_required.total_count == 1

    # ── Pass 2 merged ────────────────────────────────────────────────────────
    ws_merged = runner.run_merged(fixture)
    errors = validator.validate(ws_merged)
    assert not errors, f"Merged drift errors:\n" + "\n".join(errors)

    # All 3 defects accepted (pass-2 corner_wear HIGH supersedes pass-1 MARGINAL)
    assert ws_merged.accepted_defects.total_count == 3
    assert ws_merged.review_required.total_count == 0

    # Merged grade should be at least as good as pass-1 grade or better
    # (more HIGH-trust defects → better confidence, but more defects could lower grade)
    # Just verify it's within expected range
    _assert_grade_in_range(ws_merged, fixture)


# ---------------------------------------------------------------------------
# Spine cap test (fixture 03 only)
# ---------------------------------------------------------------------------

def test_spine_dominant_caps_or_severe_grade(runner: ReplayRunner):
    """spine_issue should drive the grade into the 3.0–7.5 range."""
    fixture = _get_fixture("spine_dominant")
    if fixture is None:
        pytest.skip("spine_dominant fixture not found")

    ws = runner.run(fixture)

    # All 3 defects are HIGH or CONFIRMED → all accepted
    assert ws.accepted_defects.total_count == 3

    # Spine family should be present
    spine_families = [fg for fg in ws.accepted_defects.families if fg.family == "spine"]
    assert spine_families, "Expected 'spine' family group in accepted defects"

    # Grade in expected range
    _assert_grade_in_range(ws, fixture)


# ---------------------------------------------------------------------------
# Clean high-grade smoke test (fixture 01 only)
# ---------------------------------------------------------------------------

def test_clean_high_grade_smoke(runner: ReplayRunner, validator: ProjectionDriftValidator):
    """Clean comic should produce grade 9.0+ and no review items."""
    fixture = _get_fixture("clean_high_grade")
    if fixture is None:
        pytest.skip("clean_high_grade fixture not found")

    ws = runner.run(fixture)

    errors = validator.validate(ws)
    assert not errors, "\n".join(errors)

    assert ws.accepted_defects.total_count == 2
    assert ws.review_required.total_count == 0

    _assert_grade_in_range(ws, fixture)


# ---------------------------------------------------------------------------
# Heavily damaged smoke test (fixture 02 only)
# ---------------------------------------------------------------------------

def test_heavily_damaged_mixed_tiers(runner: ReplayRunner, validator: ProjectionDriftValidator):
    """Heavily damaged comic: 5 accepted (HIGH+CONFIRMED), 2 MARGINAL for review."""
    fixture = _get_fixture("heavily_damaged")
    if fixture is None:
        pytest.skip("heavily_damaged fixture not found")

    ws = runner.run(fixture)

    errors = validator.validate(ws)
    assert not errors, "\n".join(errors)

    # 5 defects with consensus≥2, 2 with consensus=1
    assert ws.accepted_defects.total_count == 5
    assert ws.review_required.total_count == 2

    _assert_grade_in_range(ws, fixture)

    # Multiple families should be represented
    family_names = {fg.family for fg in ws.accepted_defects.families}
    assert len(family_names) >= 3, f"Expected ≥3 families, got {family_names}"


# ---------------------------------------------------------------------------
# ProjectionDriftValidator standalone unit test
# ---------------------------------------------------------------------------

def test_projection_drift_validator_catches_count_mismatch(runner: ReplayRunner):
    """Validator detects total_count != len(items) inconsistency."""
    fixture = _get_fixture("clean_high_grade")
    if fixture is None:
        pytest.skip("clean_high_grade fixture not found")

    ws = runner.run(fixture)

    # Deliberately break total_count
    ws.accepted_defects.__dict__["total_count"] = 99

    validator = ProjectionDriftValidator()
    errors = validator.validate(ws)
    assert any("total_count" in e for e in errors), (
        f"Expected total_count mismatch error, got: {errors}"
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_fixture(fixture_id: str) -> Optional[ReplayFixture]:
    for f in _ALL_FIXTURES:
        if f.fixture_id == fixture_id:
            return f
    return None


def _assert_grade_in_range(ws: WorkspaceReadModel, fixture: ReplayFixture) -> None:
    """Parse current_grade and assert it falls within [expected_min, expected_max]."""
    grade_str = ws.grade_report.current_grade
    try:
        grade = float(grade_str)
    except (ValueError, TypeError):
        pytest.fail(
            f"grade_report.current_grade={grade_str!r} is not numeric "
            f"(fixture={fixture.fixture_id})"
        )
        return

    assert fixture.expected_grade_min <= grade <= fixture.expected_grade_max, (
        f"Grade {grade} out of expected range "
        f"[{fixture.expected_grade_min}, {fixture.expected_grade_max}] "
        f"for fixture {fixture.fixture_id}"
    )
