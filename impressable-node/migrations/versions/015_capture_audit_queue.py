"""Durable, versioned phone-to-web review workspaces (no grading changes)."""

from alembic import op
import sqlalchemy as sa

revision = "015_capture_audit_queue"
down_revision = "014_mobile_capture_intake"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "capture_audit_reviews",
        sa.Column("submission_id", sa.String(36), sa.ForeignKey("capture_submissions.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("job_id", sa.String(36), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("last_mutation_id", sa.String(36), nullable=False),
        sa.Column("last_mutation_hash", sa.String(64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("state IN ('in_review', 'completed')", name="valid_capture_audit_review_state"),
        sa.CheckConstraint("version > 0", name="valid_capture_audit_review_version"),
    )
    op.create_index("ix_capture_audit_reviews_user_id", "capture_audit_reviews", ["user_id"])


def downgrade() -> None:
    op.drop_table("capture_audit_reviews")
