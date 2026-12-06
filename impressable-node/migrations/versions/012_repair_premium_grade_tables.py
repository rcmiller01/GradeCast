"""Repair premium grade, feedback, and VLM usage tables when revision 002 drifted.

Revision ID: 012_repair_premium_grade_tables
Revises: 011_audit_session_comic_metadata
Create Date: 2026-07-19

Some long-lived local databases report Alembic head even though the three
tables introduced by revision 002 are absent. This repair is idempotent so it
is also safe for databases where revision 002 materialized normally.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "012_repair_premium_grade_tables"
down_revision = "011_audit_session_comic_metadata"
branch_labels = None
depends_on = None


def _table_names() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    existing = _table_names()

    if "premium_grade_records" not in existing:
        op.create_table(
            "premium_grade_records",
            sa.Column(
                "id",
                postgresql.UUID(as_uuid=False),
                primary_key=True,
                server_default=sa.text("gen_random_uuid()"),
            ),
            sa.Column("user_id", sa.String(100), nullable=False),
            sa.Column("comic_id", sa.String(100), nullable=False),
            sa.Column(
                "collection_item_id",
                postgresql.UUID(as_uuid=False),
                sa.ForeignKey("collections.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "status",
                sa.String(20),
                nullable=False,
                server_default="draft",
            ),
            sa.Column("grade_result", postgresql.JSON, nullable=False),
            sa.Column("current_grade", sa.Numeric(3, 1)),
            sa.Column("potential_grade", sa.Numeric(3, 1)),
            sa.Column("grade_confidence", sa.Numeric(3, 2)),
            sa.Column("model_versions", postgresql.JSON, nullable=False),
            sa.Column("policy_version", sa.String(20), nullable=False),
            sa.Column("telemetry_snapshot", postgresql.JSON),
            sa.Column("version", sa.Integer, nullable=False, server_default="1"),
            sa.Column(
                "previous_version_id",
                postgresql.UUID(as_uuid=False),
                sa.ForeignKey("premium_grade_records.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("confirmed_at", sa.DateTime(timezone=True)),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.CheckConstraint(
                "status IN ('draft', 'confirmed', 'superseded')",
                name="valid_grade_status",
            ),
        )

    existing = _table_names()
    if "grade_feedback" not in existing:
        op.create_table(
            "grade_feedback",
            sa.Column(
                "id",
                postgresql.UUID(as_uuid=False),
                primary_key=True,
                server_default=sa.text("gen_random_uuid()"),
            ),
            sa.Column(
                "grade_record_id",
                postgresql.UUID(as_uuid=False),
                sa.ForeignKey("premium_grade_records.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("user_id", sa.String(100), nullable=False),
            sa.Column("feedback_type", sa.String(30), nullable=False),
            sa.Column("defect_id", sa.String(100), nullable=True),
            sa.Column("notes", sa.Text, nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.CheckConstraint(
                "feedback_type IN ('incorrect_grade', 'incorrect_defect', "
                "'missing_defect', 'false_positive')",
                name="valid_feedback_type",
            ),
        )

    existing = _table_names()
    if "vlm_usage_log" not in existing:
        op.create_table(
            "vlm_usage_log",
            sa.Column(
                "id",
                postgresql.UUID(as_uuid=False),
                primary_key=True,
                server_default=sa.text("gen_random_uuid()"),
            ),
            sa.Column("user_id", sa.String(100), nullable=True),
            sa.Column("model", sa.String(100), nullable=False),
            sa.Column("input_tokens", sa.Integer, nullable=False, server_default="0"),
            sa.Column("output_tokens", sa.Integer, nullable=False, server_default="0"),
            sa.Column(
                "estimated_cost_usd",
                sa.Numeric(10, 6),
                nullable=False,
                server_default="0",
            ),
            sa.Column("context", sa.String(50), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        )

    for statement in (
        "CREATE INDEX IF NOT EXISTS ix_premium_grade_records_user_id ON premium_grade_records (user_id)",
        "CREATE INDEX IF NOT EXISTS ix_premium_grade_records_comic_id ON premium_grade_records (comic_id)",
        "CREATE INDEX IF NOT EXISTS ix_premium_grade_records_collection_item_id ON premium_grade_records (collection_item_id)",
        "CREATE INDEX IF NOT EXISTS ix_premium_grade_records_status ON premium_grade_records (status)",
        "CREATE INDEX IF NOT EXISTS ix_grade_feedback_grade_record_id ON grade_feedback (grade_record_id)",
        "CREATE INDEX IF NOT EXISTS ix_grade_feedback_user_id ON grade_feedback (user_id)",
        "CREATE INDEX IF NOT EXISTS ix_vlm_usage_log_user_id ON vlm_usage_log (user_id)",
        "CREATE INDEX IF NOT EXISTS ix_vlm_usage_log_created_at ON vlm_usage_log (created_at)",
    ):
        op.execute(statement)


def downgrade() -> None:
    # This migration repairs drift in long-lived databases. Dropping tables on
    # downgrade could destroy tables that predated the repair, so it is
    # intentionally non-destructive.
    pass
