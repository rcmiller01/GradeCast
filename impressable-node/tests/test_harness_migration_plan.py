"""
Tests for Issue #28 — Create Initial DB/Table Migration Plan.

Validates:
1. Migration file exists at the expected path.
2. All 7 harness tables are defined in the upgrade() function.
3. Events and decisions are SEPARATE tables.
4. Tool traces are SEPARATE from events.
5. Deferred tables are documented.
6. Revision chain is correct (revises 002_premium_grades).
7. downgrade() drops all 7 tables.
8. Required columns exist in each table definition.
"""

from __future__ import annotations

import importlib.util
import os
import sys

MIGRATION_PATH = os.path.join(
    os.path.dirname(__file__),
    "..",
    "migrations",
    "versions",
    "003_harness_initial_schema.py",
)
MIGRATION_PATH = os.path.normpath(MIGRATION_PATH)


def _load_migration_source() -> str:
    """Return the raw source text of the migration file."""
    with open(MIGRATION_PATH, encoding="utf-8") as f:
        return f.read()


def _load_migration_module():
    """Dynamically import the migration module (without running it)."""
    spec = importlib.util.spec_from_file_location("migration_003", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    # We DON'T call spec.loader.exec_module because alembic is needed at runtime;
    # we parse the source text for structural checks instead.
    return module


# ---------------------------------------------------------------------------
# 1. File exists
# ---------------------------------------------------------------------------

def test_migration_file_exists():
    assert os.path.isfile(MIGRATION_PATH), f"Migration file not found: {MIGRATION_PATH}"


# ---------------------------------------------------------------------------
# 2. Revision chain
# ---------------------------------------------------------------------------

def test_revision_identifier():
    src = _load_migration_source()
    assert '003_harness_initial' in src


def test_down_revision_correct():
    src = _load_migration_source()
    assert "002_premium_grades" in src


# ---------------------------------------------------------------------------
# 3. All 7 harness tables defined in upgrade()
# ---------------------------------------------------------------------------

EXPECTED_TABLES = [
    "harness_jobs",
    "harness_job_events",
    "harness_job_decisions",
    "harness_tool_traces",
    "harness_job_checkpoints",
    "harness_family_results",
    "harness_review_packets",
]


def test_all_7_tables_defined_in_upgrade():
    src = _load_migration_source()
    for table in EXPECTED_TABLES:
        assert f'"{table}"' in src or f"'{table}'" in src, (
            f"Table {table!r} not found in migration source"
        )


# ---------------------------------------------------------------------------
# 4. Events and decisions are SEPARATE tables
# ---------------------------------------------------------------------------

def test_events_and_decisions_are_separate_tables():
    src = _load_migration_source()
    assert "harness_job_events" in src
    assert "harness_job_decisions" in src
    # They must appear as distinct create_table calls
    event_idx = src.find('"harness_job_events"')
    decision_idx = src.find('"harness_job_decisions"')
    assert event_idx != decision_idx, "Events and decisions must be defined as separate tables"
    assert event_idx > 0 and decision_idx > 0


# ---------------------------------------------------------------------------
# 5. Tool traces are SEPARATE from events
# ---------------------------------------------------------------------------

def test_tool_traces_separate_from_events():
    src = _load_migration_source()
    assert "harness_tool_traces" in src
    # tool_trace table must NOT be nested inside the events table definition
    # We check that it is defined as its own create_table block
    traces_idx = src.find('"harness_tool_traces"')
    events_idx = src.find('"harness_job_events"')
    assert traces_idx != events_idx
    assert traces_idx > 0


def test_tool_traces_have_optional_event_fk():
    """Tool traces link to events via nullable FK, not by embedding."""
    src = _load_migration_source()
    # The event_id FK in tool_traces should be nullable
    assert '"event_id"' in src
    assert "SET NULL" in src  # FK ondelete=SET NULL confirms nullable relationship


def test_event_table_has_no_trace_columns():
    """harness_job_events must not contain debug/trace columns."""
    src = _load_migration_source()
    # Find the harness_job_events block (between create_table call and next one)
    start = src.find('"harness_job_events"')
    # Find next create_table after the events table
    next_table_start = src.find("op.create_table", start + 1)
    event_section = src[start:next_table_start]
    # Debug/trace-specific columns should NOT appear in the events section
    for trace_col in ["prompt_tokens", "completion_tokens", "estimated_cost",
                      "input_payload", "output_payload"]:
        assert trace_col not in event_section, (
            f"Event table should not contain trace column: {trace_col!r}"
        )


# ---------------------------------------------------------------------------
# 6. Required columns exist in key tables
# ---------------------------------------------------------------------------

def test_harness_jobs_key_columns():
    src = _load_migration_source()
    # Find harness_jobs section
    start = src.find('"harness_jobs"')
    end = src.find("op.create_table", start + 1)
    section = src[start:end]
    for col in ["job_id", "state", "needs_human_review", "reentry_allowed",
                "schema_version", "created_at"]:
        assert f'"{col}"' in section, f"harness_jobs missing column: {col!r}"


def test_harness_job_events_key_columns():
    src = _load_migration_source()
    start = src.find('"harness_job_events"')
    end = src.find("op.create_table", start + 1)
    section = src[start:end]
    for col in ["event_id", "job_id", "event_sequence", "occurred_at"]:
        assert f'"{col}"' in section, f"harness_job_events missing column: {col!r}"


def test_harness_job_decisions_key_columns():
    src = _load_migration_source()
    start = src.find('"harness_job_decisions"')
    end = src.find("op.create_table", start + 1)
    section = src[start:end]
    for col in ["decision_id", "job_id", "decision_sequence", "outcome_status",
                "trust_tier", "reason_codes"]:
        assert f'"{col}"' in section, f"harness_job_decisions missing column: {col!r}"


def test_harness_checkpoints_key_columns():
    src = _load_migration_source()
    start = src.find('"harness_job_checkpoints"')
    end = src.find("op.create_table", start + 1)
    section = src[start:end]
    for col in ["checkpoint_id", "job_id", "job_state", "boundary", "payload"]:
        assert f'"{col}"' in section, f"harness_job_checkpoints missing column: {col!r}"


# ---------------------------------------------------------------------------
# 7. Deferred tables are documented
# ---------------------------------------------------------------------------

def test_deferred_tables_documented():
    src = _load_migration_source()
    # Check that the deferred section is present
    assert "DEFERRED" in src
    assert "harness_canonical_results" in src
    assert "harness_report_packages" in src


# ---------------------------------------------------------------------------
# 8. downgrade() drops all 7 tables
# ---------------------------------------------------------------------------

def test_downgrade_drops_all_7_tables():
    src = _load_migration_source()
    # Find downgrade function
    downgrade_idx = src.find("def downgrade()")
    downgrade_section = src[downgrade_idx:]
    for table in EXPECTED_TABLES:
        assert table in downgrade_section, (
            f"Table {table!r} not dropped in downgrade()"
        )
