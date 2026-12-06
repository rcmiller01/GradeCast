"""Harness agent runtime — initial schema (7 tables)

Revision ID: 003_harness_initial
Revises: 002_premium_grades
Create Date: 2026-04-02

Adds 7 new tables that form the harness persistence layer:

  INCLUDED NOW
  ─────────────────────────────────────────────────────────────────────
  1. harness_jobs            — top-level job lifecycle records
  2. harness_job_events      — immutable event log (separate from decisions)
  3. harness_job_decisions   — decision ledger (separate from events)
  4. harness_tool_traces     — full tool call records (separate from events)
  5. harness_job_checkpoints — resumable checkpoint snapshots
  6. harness_family_results  — per-lane family analysis results
  7. harness_review_packets  — human review work items

  DEFERRED (see notes below)
  ─────────────────────────────────────────────────────────────────────
  - harness_canonical_results  — merged/resolved records after review
  - harness_report_packages    — exported downstream report bundles
  - Compound indexes on common query patterns (perf tuning pass)
  - Partitioning strategy for job_events and tool_traces at scale

Architecture notes
──────────────────
Events and decisions are SEPARATE tables by design — they capture
different semantics:
• Events describe *what happened* in the pipeline (stage transitions,
  tool invocations, agent outputs).
• Decisions describe *what was decided and why* about a subject
  (existence, severity, adjudication outcomes).

Tool traces are SEPARATE from events because debug payloads (tokens,
cost, raw I/O) are large and only needed for debugging/audit — keeping
them out of the event table preserves production query performance.

Family results are denormalised per-lane records that accumulate during
the analysis phase; they are referenced by review packets but are not
embedded in them.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic
revision: str = "003_harness_initial"
down_revision: Union[str, None] = "002_premium_grades"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create all 7 harness tables."""

    # ──────────────────────────────────────────────────────────────────────
    # 1. harness_jobs
    #    Top-level job record.  One row per grading job.
    #    StateEnum values: job_created … job_completed / job_failed /
    #                      job_partial_completed (16 states)
    # ──────────────────────────────────────────────────────────────────────
    op.create_table(
        "harness_jobs",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("job_id", sa.String(100), nullable=False, unique=True),
        sa.Column("state", sa.String(60), nullable=False),
        sa.Column("input_mode", sa.String(40), nullable=True),
        sa.Column("schema_version", sa.String(20), nullable=False, server_default="1.0"),
        # Review / reentry flags written when entering job_partial_completed
        sa.Column("needs_human_review", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("reentry_allowed", sa.Boolean, nullable=False, server_default="false"),
        # Supplemental JSON for intake + comic_identity + other sub-sections
        sa.Column("metadata", postgresql.JSONB, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "state IN ("
            "'job_created','awaiting_metadata_confirmation','metadata_resolved',"
            "'scouting_in_progress','roi_generation_in_progress',"
            "'family_routing_in_progress','family_analysis_in_progress',"
            "'severity_analysis_in_progress','adjudication_in_progress',"
            "'report_compilation_in_progress','awaiting_human_review',"
            "'grade_calculation_in_progress','value_calculation_in_progress',"
            "'job_completed','job_failed','job_partial_completed')",
            name="harness_jobs_valid_state",
        ),
    )
    op.create_index("ix_harness_jobs_state", "harness_jobs", ["state"])

    # ──────────────────────────────────────────────────────────────────────
    # 2. harness_job_events
    #    Immutable event log — one row per pipeline event.
    #    SEPARATE from harness_job_decisions (different semantics).
    #    event_sequence is monotonic per job_id.
    # ──────────────────────────────────────────────────────────────────────
    op.create_table(
        "harness_job_events",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("event_id", sa.String(100), nullable=False, unique=True),
        sa.Column("job_id", sa.String(100), nullable=False),
        sa.Column("event_sequence", sa.Integer, nullable=False),
        sa.Column("stage_id", sa.String(100), nullable=True),
        sa.Column("actor_type", sa.String(60), nullable=True),
        sa.Column("actor_id", sa.String(100), nullable=True),
        sa.Column("event_result_status", sa.String(60), nullable=True),
        sa.Column("schema_version", sa.String(20), nullable=False, server_default="1.0"),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        # Compact tool-call summaries and other event-specific payload
        sa.Column("metadata", postgresql.JSONB, nullable=True),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["harness_jobs.job_id"],
            name="fk_harness_job_events_job_id",
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_harness_job_events_job_id", "harness_job_events", ["job_id"])
    op.create_index(
        "ix_harness_job_events_job_sequence",
        "harness_job_events",
        ["job_id", "event_sequence"],
    )

    # ──────────────────────────────────────────────────────────────────────
    # 3. harness_job_decisions
    #    Decision ledger — one row per decision made about a subject.
    #    SEPARATE from harness_job_events.
    #    decision_sequence is monotonic per job_id.
    # ──────────────────────────────────────────────────────────────────────
    op.create_table(
        "harness_job_decisions",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("decision_id", sa.String(100), nullable=False, unique=True),
        sa.Column("job_id", sa.String(100), nullable=False),
        sa.Column("decision_sequence", sa.Integer, nullable=False),
        sa.Column("decision_type", sa.String(60), nullable=False),
        sa.Column("subject_type", sa.String(60), nullable=True),
        sa.Column("subject_id", sa.String(100), nullable=True),
        sa.Column("outcome_status", sa.String(60), nullable=False),
        sa.Column("trust_tier", sa.String(10), nullable=True),
        # reason_codes as JSONB array for flexible storage
        sa.Column("reason_codes", postgresql.JSONB, nullable=True),
        sa.Column("actor_type", sa.String(60), nullable=True),
        sa.Column("actor_id", sa.String(100), nullable=True),
        sa.Column("schema_version", sa.String(20), nullable=False, server_default="1.0"),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        # Full rationale, evidence refs, policy refs, disagrement_flags, etc.
        sa.Column("metadata", postgresql.JSONB, nullable=True),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["harness_jobs.job_id"],
            name="fk_harness_job_decisions_job_id",
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_harness_job_decisions_job_id", "harness_job_decisions", ["job_id"])
    op.create_index(
        "ix_harness_job_decisions_subject",
        "harness_job_decisions",
        ["job_id", "subject_id"],
    )

    # ──────────────────────────────────────────────────────────────────────
    # 4. harness_tool_traces
    #    Full tool call records — SEPARATE from harness_job_events.
    #    Production events contain only compact ToolCallSummary; full
    #    traces (with token counts, cost, raw I/O) live here.
    #    Linked to events or decisions via nullable FKs.
    # ──────────────────────────────────────────────────────────────────────
    op.create_table(
        "harness_tool_traces",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("tool_trace_id", sa.String(100), nullable=False, unique=True),
        sa.Column("job_id", sa.String(100), nullable=False),
        # Nullable FKs: a trace may be linked to an event OR a decision
        sa.Column("event_id", sa.String(100), nullable=True),
        sa.Column("decision_id", sa.String(100), nullable=True),
        sa.Column("tool_name", sa.String(100), nullable=False),
        sa.Column("tool_action", sa.String(100), nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("latency_ms", sa.Integer, nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        # Error fields
        sa.Column("error_code", sa.String(100), nullable=True),
        sa.Column("error_message", sa.Text, nullable=True),
        # Debug/audit fields — optional; not populated in high-throughput prod path
        sa.Column("model_name", sa.String(100), nullable=True),
        sa.Column("prompt_tokens", sa.Integer, nullable=True),
        sa.Column("completion_tokens", sa.Integer, nullable=True),
        sa.Column("estimated_cost", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("input_payload", postgresql.JSONB, nullable=True),
        sa.Column("output_payload", postgresql.JSONB, nullable=True),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["harness_jobs.job_id"],
            name="fk_harness_tool_traces_job_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["harness_job_events.event_id"],
            name="fk_harness_tool_traces_event_id",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["decision_id"],
            ["harness_job_decisions.decision_id"],
            name="fk_harness_tool_traces_decision_id",
            ondelete="SET NULL",
        ),
    )
    op.create_index("ix_harness_tool_traces_job_id", "harness_tool_traces", ["job_id"])
    op.create_index("ix_harness_tool_traces_event_id", "harness_tool_traces", ["event_id"])
    op.create_index("ix_harness_tool_traces_decision_id", "harness_tool_traces", ["decision_id"])

    # ──────────────────────────────────────────────────────────────────────
    # 5. harness_job_checkpoints
    #    Resumable job snapshots — written at 8 required boundaries.
    #    payload stores artifact refs, retry counters, review flags, etc.
    # ──────────────────────────────────────────────────────────────────────
    op.create_table(
        "harness_job_checkpoints",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("checkpoint_id", sa.String(100), nullable=False, unique=True),
        sa.Column("job_id", sa.String(100), nullable=False),
        sa.Column("job_state", sa.String(60), nullable=False),
        sa.Column("boundary", sa.String(60), nullable=False),
        # Full checkpoint payload (artifact refs, stage markers, review flags, versions)
        sa.Column(
            "payload",
            postgresql.JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["harness_jobs.job_id"],
            name="fk_harness_job_checkpoints_job_id",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "boundary IN ("
            "'metadata_resolved','scouting_complete','roi_generation_complete',"
            "'family_analysis_complete','severity_complete','adjudication_complete',"
            "'human_review_complete','final_package_persisted')",
            name="harness_checkpoints_valid_boundary",
        ),
    )
    op.create_index(
        "ix_harness_job_checkpoints_job_id",
        "harness_job_checkpoints",
        ["job_id"],
    )

    # ──────────────────────────────────────────────────────────────────────
    # 6. harness_family_results
    #    One row per specialist lane result per job.
    #    family_bucket is one of 8 FamilyBucket values.
    # ──────────────────────────────────────────────────────────────────────
    op.create_table(
        "harness_family_results",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("family_result_id", sa.String(100), nullable=False, unique=True),
        sa.Column("job_id", sa.String(100), nullable=False),
        sa.Column("lane_id", sa.String(100), nullable=True),
        sa.Column("family_bucket", sa.String(60), nullable=False),
        sa.Column("existence_status", sa.String(40), nullable=True),
        sa.Column("trust_tier", sa.String(10), nullable=True),
        sa.Column("severity_label", sa.String(40), nullable=True),
        sa.Column("schema_version", sa.String(20), nullable=False, server_default="1.0"),
        # Localisation, scoring, audit, and other sub-section data
        sa.Column("metadata", postgresql.JSONB, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["harness_jobs.job_id"],
            name="fk_harness_family_results_job_id",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "family_bucket IN ("
            "'spine_defects','corner_edge_wear','crease_fold_defects',"
            "'tear_chip_loss','stain_discoloration','foxing_aging',"
            "'surface_wear','writing_markings')",
            name="harness_family_results_valid_bucket",
        ),
    )
    op.create_index(
        "ix_harness_family_results_job_id",
        "harness_family_results",
        ["job_id"],
    )
    op.create_index(
        "ix_harness_family_results_job_bucket",
        "harness_family_results",
        ["job_id", "family_bucket"],
    )

    # ──────────────────────────────────────────────────────────────────────
    # 7. harness_review_packets
    #    Human review work items — one row per review request.
    #    primary_family_result_id references harness_family_results.
    # ──────────────────────────────────────────────────────────────────────
    op.create_table(
        "harness_review_packets",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("review_packet_id", sa.String(100), nullable=False, unique=True),
        sa.Column("job_id", sa.String(100), nullable=False),
        sa.Column("primary_family_result_id", sa.String(100), nullable=True),
        sa.Column("review_status", sa.String(40), nullable=False, server_default="pending"),
        sa.Column("review_priority", sa.String(20), nullable=True),
        sa.Column("canonical_source", sa.String(40), nullable=False, server_default="machine_result"),
        sa.Column("schema_version", sa.String(20), nullable=False, server_default="1.0"),
        # Trigger flags, evidence bundles, reviewer assignments, etc.
        sa.Column("metadata", postgresql.JSONB, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["harness_jobs.job_id"],
            name="fk_harness_review_packets_job_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["primary_family_result_id"],
            ["harness_family_results.family_result_id"],
            name="fk_harness_review_packets_family_result_id",
            ondelete="SET NULL",
        ),
    )
    op.create_index(
        "ix_harness_review_packets_job_id",
        "harness_review_packets",
        ["job_id"],
    )
    op.create_index(
        "ix_harness_review_packets_review_status",
        "harness_review_packets",
        ["review_status"],
    )

    # ──────────────────────────────────────────────────────────────────────
    # DEFERRED tables — not implemented in this migration
    # ──────────────────────────────────────────────────────────────────────
    # harness_canonical_results
    #   Schema: canonical_result_id PK, job_id FK, family_result_id FK,
    #           reviewer_id, resolution_status, override_rationale, resolved_at
    #   Deferred until: human review workflow issue (Issue #30+)
    #
    # harness_report_packages
    #   Schema: package_id PK, job_id FK, report_format, s3_key, exported_at
    #   Deferred until: reporting layer issue (Issue #35+)
    #
    # Performance indexing
    #   Compound indexes on (job_id, state, created_at) for queue queries,
    #   (family_bucket, existence_status) for analysis dashboards, etc.
    #   Deferred until load-testing identifies bottlenecks.
    # ──────────────────────────────────────────────────────────────────────


def downgrade() -> None:
    """Drop all 7 harness tables in reverse FK order."""
    op.drop_table("harness_review_packets")
    op.drop_table("harness_family_results")
    op.drop_table("harness_job_checkpoints")
    op.drop_table("harness_tool_traces")
    op.drop_table("harness_job_decisions")
    op.drop_table("harness_job_events")
    op.drop_table("harness_jobs")
