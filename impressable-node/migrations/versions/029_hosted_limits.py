"""Hosted limits: who pays for a capture job, and one charge per book (alpha plan M1.3).

``capture_jobs.billing_mode`` records the admission decision for a job: ``hosted`` (an ordinary
account on our model key, counted against its allowance) or ``operator`` (never counted). NULL is a
job from before the limits existed and is never charged. ``hosted_book_ledger.submission_id`` with
a partial unique index makes a book cost one consumption however many jobs (retries, retakes) it
took. The index on ``(billing_mode, created_at)`` serves the daily count of hosted jobs.

Additive; existing rows are untouched. The API runs pending migrations at startup.
"""

import sqlalchemy as sa
from alembic import op

revision = "029_hosted_limits"
down_revision = "028_hosted_book_ledger"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("capture_jobs", sa.Column("billing_mode", sa.String(16), nullable=True))
    op.create_index("ix_capture_jobs_billing_created", "capture_jobs", ["billing_mode", "created_at"])
    op.add_column("hosted_book_ledger", sa.Column("submission_id", sa.String(36), nullable=True))
    op.create_index("uq_hosted_book_consume_submission", "hosted_book_ledger", ["submission_id"], unique=True,
                    postgresql_where=sa.text("kind = 'consume'"), sqlite_where=sa.text("kind = 'consume'"))


def downgrade():
    op.drop_index("uq_hosted_book_consume_submission", table_name="hosted_book_ledger")
    op.drop_column("hosted_book_ledger", "submission_id")
    op.drop_index("ix_capture_jobs_billing_created", table_name="capture_jobs")
    op.drop_column("capture_jobs", "billing_mode")
