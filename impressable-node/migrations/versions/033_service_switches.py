"""The stop switch and the watch's alert state (alpha plan M1.8).

``service_switches`` holds switches an operator can flip while the service runs; ``intake_paused``
stops new grading jobs for ordinary accounts. ``watch_alerts`` remembers what the watch last said
about each condition, so an alert is sent when a problem starts and not on every check.
``backup_runs`` is where the nightly backup reports each run, so the watch can tell when the last good
backup was and whether two have failed in a row.

Additive. The API runs pending migrations at startup.
"""

import sqlalchemy as sa
from alembic import op

revision = "033_service_switches"
down_revision = "032_allowance_memory"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "service_switches",
        sa.Column("name", sa.String(40), primary_key=True),
        sa.Column("is_on", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("reason", sa.String(200)),
        sa.Column("changed_by", sa.String(100)),
        sa.Column("changed_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "watch_alerts",
        sa.Column("key", sa.String(60), primary_key=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("since", sa.DateTime(timezone=True)),
        sa.Column("last_sent_at", sa.DateTime(timezone=True)),
        sa.Column("detail", sa.Text()),
    )
    op.create_table(
        "backup_runs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("offsite", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("size_bytes", sa.BigInteger()),
        sa.Column("free_gb", sa.Float()),
        sa.Column("detail", sa.String(300)),
    )
    op.create_index("ix_backup_runs_finished_at", "backup_runs", ["finished_at"])


def downgrade():
    op.drop_index("ix_backup_runs_finished_at", table_name="backup_runs")
    op.drop_table("backup_runs")
    op.drop_table("watch_alerts")
    op.drop_table("service_switches")
