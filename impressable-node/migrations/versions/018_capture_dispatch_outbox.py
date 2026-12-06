"""Persist capture post-commit dispatch state for safe Redis reconciliation."""

from alembic import op
import sqlalchemy as sa


revision = "018_capture_dispatch_outbox"
down_revision = "017_capture_identity_snapshot"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "capture_jobs",
        sa.Column("dispatch_state", sa.String(30), nullable=False, server_default="pending"),
    )
    op.add_column(
        "capture_jobs",
        sa.Column("dispatch_attempt_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("capture_jobs", sa.Column("dispatch_last_error", sa.String(100)))
    op.add_column("capture_jobs", sa.Column("dispatch_last_attempt_at", sa.DateTime(timezone=True)))
    op.add_column("capture_jobs", sa.Column("dispatched_at", sa.DateTime(timezone=True)))
    op.create_index("ix_capture_jobs_dispatch_state", "capture_jobs", ["dispatch_state"])


def downgrade() -> None:
    op.drop_index("ix_capture_jobs_dispatch_state", table_name="capture_jobs")
    op.drop_column("capture_jobs", "dispatched_at")
    op.drop_column("capture_jobs", "dispatch_last_attempt_at")
    op.drop_column("capture_jobs", "dispatch_last_error")
    op.drop_column("capture_jobs", "dispatch_attempt_count")
    op.drop_column("capture_jobs", "dispatch_state")
