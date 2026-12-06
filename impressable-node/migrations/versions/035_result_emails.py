"""An email when an uploaded comic is ready (alpha plan M2.3).

``capture_result_emails``: the one email a capture job may send its owner when it ends, with what
became of it (sending, sent, failed, skipped and why). It holds no address. The unique ``job_id`` is
what makes two mailers send one email.

``users.result_email_enabled``: the account's own switch for these emails. On for every account,
old and new, until the account turns it off.

Additive: one new table and one column with a default. The API runs pending migrations at startup.
"""

import sqlalchemy as sa
from alembic import op

revision = "035_result_emails"
down_revision = "034_guided_audit"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("result_email_enabled", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.create_table(
        "capture_result_emails",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("capture_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("submission_id", sa.String(36), nullable=False),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("state", sa.String(10), nullable=False),
        sa.Column("reason", sa.String(40)),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("job_id", name="uq_capture_result_emails_job_id"),
        sa.CheckConstraint("kind IN ('ready', 'failed')", name="capture_result_email_kind"),
        sa.CheckConstraint("state IN ('sending', 'sent', 'failed', 'skipped')", name="capture_result_email_state"),
    )
    op.create_index("ix_capture_result_emails_submission_id", "capture_result_emails", ["submission_id"])
    op.create_index("ix_capture_result_emails_user_id", "capture_result_emails", ["user_id"])


def downgrade():
    op.drop_index("ix_capture_result_emails_user_id", table_name="capture_result_emails")
    op.drop_index("ix_capture_result_emails_submission_id", table_name="capture_result_emails")
    op.drop_table("capture_result_emails")
    op.drop_column("users", "result_email_enabled")
