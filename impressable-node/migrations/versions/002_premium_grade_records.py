"""Premium grade records, feedback, and VLM usage tracking

Revision ID: 002_premium_grades
Revises: 001_baseline
Create Date: 2026-03-01

Adds 3 new tables:
  - premium_grade_records: versioned grade results with draft→confirm workflow
  - grade_feedback: user feedback tags for tuning gold data
  - vlm_usage_log: per-call VLM token usage for cost guardrail
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "002_premium_grades"
down_revision: Union[str, None] = "001_baseline"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create premium grading tables."""

    # -- premium_grade_records -------------------------------------------------
    op.create_table(
        "premium_grade_records",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=False),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("user_id", sa.String(100), nullable=False, index=True),
        sa.Column("comic_id", sa.String(100), nullable=False, index=True),
        sa.Column(
            "collection_item_id",
            postgresql.UUID(as_uuid=False),
            sa.ForeignKey("collections.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        # Status
        sa.Column(
            "status", sa.String(20), nullable=False, server_default="draft", index=True
        ),
        # Grade output
        sa.Column("grade_result", postgresql.JSON, nullable=False),
        sa.Column("current_grade", sa.Numeric(3, 1)),
        sa.Column("potential_grade", sa.Numeric(3, 1)),
        sa.Column("grade_confidence", sa.Numeric(3, 2)),
        # Model versioning
        sa.Column("model_versions", postgresql.JSON, nullable=False),
        sa.Column("policy_version", sa.String(20), nullable=False),
        # Telemetry snapshot
        sa.Column("telemetry_snapshot", postgresql.JSON),
        # Version chain
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
        sa.Column(
            "previous_version_id",
            postgresql.UUID(as_uuid=False),
            sa.ForeignKey("premium_grade_records.id", ondelete="SET NULL"),
            nullable=True,
        ),
        # Timestamps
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
        # Constraints
        sa.CheckConstraint(
            "status IN ('draft', 'confirmed', 'superseded')",
            name="valid_grade_status",
        ),
    )

    # -- grade_feedback --------------------------------------------------------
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
            index=True,
        ),
        sa.Column("user_id", sa.String(100), nullable=False, index=True),
        sa.Column("feedback_type", sa.String(30), nullable=False),
        sa.Column("defect_id", sa.String(100), nullable=True),
        sa.Column("notes", sa.Text, nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        # Constraints
        sa.CheckConstraint(
            "feedback_type IN ('incorrect_grade', 'incorrect_defect', "
            "'missing_defect', 'false_positive')",
            name="valid_feedback_type",
        ),
    )

    # -- vlm_usage_log ---------------------------------------------------------
    op.create_table(
        "vlm_usage_log",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=False),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("user_id", sa.String(100), nullable=True, index=True),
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
            index=True,
        ),
    )


def downgrade() -> None:
    """Drop premium grading tables."""
    op.drop_table("vlm_usage_log")
    op.drop_table("grade_feedback")
    op.drop_table("premium_grade_records")
