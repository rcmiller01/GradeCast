"""
Smoke tests for Issue #20 — Create Shared Schema Package Skeleton.

Verifies that:
1. All schema sub-modules are importable without errors.
2. All enum classes have the expected members.
3. Top-level models (JobRecord, EventRecord, etc.) can be imported from
   the package root.
4. The dependency-direction rule holds: schemas does not import from
   runtime, families, review, persistence, or reporting.
5. Basic Pydantic model construction works for each top-level contract.

These tests require pydantic to be installed.  They are automatically
skipped when pydantic is not present (e.g. bare pytest environment).
"""

import ast
import importlib
import pathlib

import pytest

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

SCHEMAS_ROOT = pathlib.Path(__file__).parent.parent / "app" / "harness" / "schemas"

SCHEMA_MODULES = [
    "app.harness.schemas",
    "app.harness.schemas._version",
    "app.harness.schemas.enums",
    "app.harness.schemas.job",
    "app.harness.schemas.event",
    "app.harness.schemas.decision",
    "app.harness.schemas.family_result",
    "app.harness.schemas.review_packet",
    "app.harness.schemas.tool_trace",
    "app.harness.schemas.dtos",
]


# ---------------------------------------------------------------------------
# 1. Importability
# ---------------------------------------------------------------------------

def test_all_schema_modules_importable():
    """Every schema module must import without errors.

    Skipped when pydantic is not installed — model modules require it.
    """
    pytest.importorskip("pydantic", reason="pydantic not installed — skipping schema module import check")
    for mod_path in SCHEMA_MODULES:
        mod = importlib.import_module(mod_path)
        assert mod is not None, f"{mod_path} failed to import"


def test_schema_modules_have_docstrings():
    """Every schema module must have a module-level docstring.

    Pydantic model modules are skipped gracefully when pydantic is not installed.
    """
    pytest.importorskip(
        "pydantic",
        reason="pydantic not installed — skipping docstring check for model modules",
    )
    for mod_path in SCHEMA_MODULES:
        mod = importlib.import_module(mod_path)
        assert mod.__doc__ and len(mod.__doc__.strip()) > 0, (
            f"{mod_path} is missing a module docstring"
        )


# ---------------------------------------------------------------------------
# 2. Enum membership
# ---------------------------------------------------------------------------

def test_job_state_has_16_members():
    from app.harness.schemas.enums import JobState
    assert len(JobState) == 16, f"Expected 16 JobState members, got {len(JobState)}"


def test_family_bucket_has_11_members():
    from app.harness.schemas.enums import FamilyBucket
    assert len(FamilyBucket) == 11, f"Expected 11 FamilyBucket members, got {len(FamilyBucket)}"


def test_trust_tier_has_4_members():
    from app.harness.schemas.enums import TrustTier
    assert len(TrustTier) == 4


def test_severity_label_has_5_members():
    from app.harness.schemas.enums import SeverityLabel
    members = {e.value for e in SeverityLabel}
    expected = {"trace", "minor", "moderate", "major", "severe"}
    assert members == expected


# ---------------------------------------------------------------------------
# 3. Package root exports
# ---------------------------------------------------------------------------

def test_top_level_models_importable_from_package():
    """Key model classes must be importable directly from app.harness.schemas."""
    pytest.importorskip("pydantic", reason="pydantic not installed")
    import app.harness.schemas as schemas

    required_attrs = [
        "JobRecord",
        "EventRecord",
        "DecisionRecord",
        "FamilyResult",
        "ReviewPacket",
        "ToolTrace",
        "JobState",
        "FamilyBucket",
        "TrustTier",
    ]
    for attr in required_attrs:
        assert hasattr(schemas, attr), f"app.harness.schemas is missing {attr}"


def test_all_exports_are_in_dunder_all():
    """Every name in __all__ should be importable from the package."""
    pytest.importorskip("pydantic", reason="pydantic not installed")
    import app.harness.schemas as schemas

    for name in schemas.__all__:
        assert hasattr(schemas, name), (
            f"{name} is listed in __all__ but not actually exported"
        )


# ---------------------------------------------------------------------------
# 4. Dependency direction (AST check)
# ---------------------------------------------------------------------------

FORBIDDEN_PREFIXES = (
    "app.harness.runtime",
    "app.harness.families",
    "app.harness.review",
    "app.harness.persistence",
    "app.harness.reporting",
)


def _get_schema_py_files():
    return list(SCHEMAS_ROOT.rglob("*.py"))


def test_schemas_do_not_import_higher_level_packages():
    """No file in harness.schemas may import from runtime/families/review/…"""
    for py_file in _get_schema_py_files():
        source = py_file.read_text()
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                for prefix in FORBIDDEN_PREFIXES:
                    assert not node.module.startswith(prefix), (
                        f"{py_file.name} must not import from {prefix} "
                        f"(found: {node.module})"
                    )


# ---------------------------------------------------------------------------
# 5. Basic Pydantic model construction (requires pydantic)
# ---------------------------------------------------------------------------


def test_job_record_construction():
    pytest.importorskip("pydantic", reason="pydantic not installed")
    from app.harness.schemas.job import Intake, JobIdentity, JobRecord

    job = JobRecord(
        job_identity=JobIdentity(created_by_user_id="user_001"),
        intake=Intake(raw_user_description="Amazing Fantasy #15 1962"),
    )
    assert job.job_identity.job_id is not None
    assert job.job_status.state.value == "job_created"
    assert job.intake.metadata_confirmed is False


def test_family_result_construction():
    pytest.importorskip("pydantic", reason="pydantic not installed")
    from datetime import datetime

    from app.harness.schemas.enums import (
        ChallengerStatus,
        DetectorStatus,
        ExistenceStatus,
        FamilyBucket,
        JobState,
        LocalizationStatus,
        SeverityState,
        TrustTier,
    )
    from app.harness.schemas.family_result import (
        ChallengeOutcome,
        ExistenceOutcome,
        FamilyResult,
        FamilyResultJobContext,
        FamilyScope,
        Localization,
        ResultIdentity,
        TrustReview,
    )

    result = FamilyResult(
        result_identity=ResultIdentity(job_id="job_001", lane_id="lane_001"),
        job_context=FamilyResultJobContext(
            job_state_at_emit=JobState.FAMILY_ANALYSIS_IN_PROGRESS,
            stage_id="family_analysis",
        ),
        family_scope=FamilyScope(
            family_bucket=FamilyBucket.SPINE_DEFECTS,
            family_ruleset_version="1.0",
        ),
        existence_outcome=ExistenceOutcome(
            existence_status=ExistenceStatus.APPROVED,
            detector_status=DetectorStatus.PRESENT,
            challenger_status=ChallengerStatus.PASS,
        ),
        localization=Localization(localization_status=LocalizationStatus.STABLE),
        challenge_outcome=ChallengeOutcome(
            challenge_final_state="accepted_after_challenge"
        ),
        trust_review=TrustReview(
            trust_tier=TrustTier.TIER_A,
            human_review_eligible=False,
            review_required=False,
        ),
    )
    assert result.result_identity.family_result_id is not None
    assert result.severity_outcome.severity_state == SeverityState.NOT_RUN


def test_review_packet_construction():
    pytest.importorskip("pydantic", reason="pydantic not installed")
    from app.harness.schemas.enums import FamilyBucket, JobState
    from app.harness.schemas.review_packet import (
        MachineResultRefs,
        ReviewPacket,
        ReviewPacketIdentity,
        ReviewPacketJobContext,
        ReviewSubject,
    )

    packet = ReviewPacket(
        review_packet_identity=ReviewPacketIdentity(job_id="job_001"),
        job_context=ReviewPacketJobContext(
            job_state_at_create=JobState.AWAITING_HUMAN_REVIEW,
            stage_id="review",
            family_bucket=FamilyBucket.CORNER_EDGE_WEAR,
        ),
        subject=ReviewSubject(subject_type="family_result", subject_id="fr_001"),
        machine_result_refs=MachineResultRefs(primary_family_result_id="fr_001"),
    )
    assert packet.review_packet_identity.review_packet_id is not None
    assert packet.canonicalization.canonical_source.value == "machine_result"
