"""A tester's problem reports (alpha plan M2.11).

``problem_reports``: what an account wrote about one of its own comics, kept with the comic, its
latest job and what had become of that job when the report was sent, so the owner can find the job
without asking. ``reference`` is the short code the tester is shown. ``client_report_id`` is the
page's own id for the report: with ``user_id`` it is unique, so a report sent twice is kept once.
``read_at`` is set when an operator marks it read; ``emailed_at`` when it was emailed to the support
address.

No foreign keys: a report outlives a job that is tried again, and it is removed with its account by
the account-deletion sweep, which goes by ``user_id``.

Additive: one new table. The API runs pending migrations at startup.
"""

import sqlalchemy as sa
from alembic import op

revision = "038_problem_reports"
down_revision = "037_own_key"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "problem_reports",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("reference", sa.String(12), nullable=False),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("client_report_id", sa.String(64), nullable=False),
        sa.Column("submission_id", sa.String(36), nullable=False),
        sa.Column("job_id", sa.String(36), nullable=True),
        sa.Column("job_state", sa.String(20), nullable=True),
        sa.Column("failure_code", sa.String(60), nullable=True),
        sa.Column("page_state", sa.String(20), nullable=True),
        sa.Column("category", sa.String(20), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("emailed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("reference", name="uq_problem_reports_reference"),
        sa.UniqueConstraint("user_id", "client_report_id", name="uq_problem_reports_user_client"),
    )
    op.create_index("ix_problem_reports_user_id", "problem_reports", ["user_id"])
    op.create_index("ix_problem_reports_created_at", "problem_reports", ["created_at"])


def downgrade():
    op.drop_index("ix_problem_reports_created_at", table_name="problem_reports")
    op.drop_index("ix_problem_reports_user_id", table_name="problem_reports")
    op.drop_table("problem_reports")
