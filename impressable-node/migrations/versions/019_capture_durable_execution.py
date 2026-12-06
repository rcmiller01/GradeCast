"""Add an opt-in durable execution fence for new capture jobs."""

from alembic import op
import sqlalchemy as sa


revision = "019_capture_durable_execution"
down_revision = "018_capture_dispatch_outbox"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Server defaults preserve the historical protocol exactly: old dispatched
    # work remains legacy and is deliberately not made replayable by this DDL.
    op.add_column(
        "capture_jobs",
        sa.Column("execution_protocol", sa.String(40), nullable=False, server_default="legacy_v0"),
    )
    op.add_column(
        "capture_jobs",
        sa.Column("execution_state", sa.String(30), nullable=False, server_default="legacy"),
    )
    op.add_column(
        "capture_jobs",
        sa.Column("execution_generation", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("capture_jobs", sa.Column("execution_claim_token", sa.String(36)))
    op.add_column("capture_jobs", sa.Column("execution_worker_id", sa.String(160)))
    op.add_column("capture_jobs", sa.Column("execution_claimed_at", sa.DateTime(timezone=True)))
    op.add_column("capture_jobs", sa.Column("execution_lease_expires_at", sa.DateTime(timezone=True)))
    op.add_column(
        "capture_jobs",
        sa.Column("durable_result_state", sa.String(30), nullable=False, server_default="absent"),
    )
    op.add_column("capture_jobs", sa.Column("durable_result_generation", sa.Integer()))
    op.add_column("capture_jobs", sa.Column("durable_result_object_key", sa.Text()))
    op.add_column("capture_jobs", sa.Column("durable_result_sha256", sa.String(64)))
    op.add_column("capture_jobs", sa.Column("durable_result_byte_size", sa.Integer()))
    op.add_column("capture_jobs", sa.Column("durable_result_schema_version", sa.String(40)))
    op.add_column("capture_jobs", sa.Column("durable_result_recorded_at", sa.DateTime(timezone=True)))
    op.add_column("capture_jobs", sa.Column("terminal_failure_generation", sa.Integer()))
    op.add_column("capture_jobs", sa.Column("terminal_failure_at", sa.DateTime(timezone=True)))
    op.create_index(
        "ix_capture_jobs_execution_claim",
        "capture_jobs",
        ["execution_protocol", "execution_state", "execution_generation"],
    )


def downgrade() -> None:
    op.drop_index("ix_capture_jobs_execution_claim", table_name="capture_jobs")
    op.drop_column("capture_jobs", "terminal_failure_at")
    op.drop_column("capture_jobs", "terminal_failure_generation")
    op.drop_column("capture_jobs", "durable_result_recorded_at")
    op.drop_column("capture_jobs", "durable_result_schema_version")
    op.drop_column("capture_jobs", "durable_result_byte_size")
    op.drop_column("capture_jobs", "durable_result_sha256")
    op.drop_column("capture_jobs", "durable_result_object_key")
    op.drop_column("capture_jobs", "durable_result_generation")
    op.drop_column("capture_jobs", "durable_result_state")
    op.drop_column("capture_jobs", "execution_lease_expires_at")
    op.drop_column("capture_jobs", "execution_claimed_at")
    op.drop_column("capture_jobs", "execution_worker_id")
    op.drop_column("capture_jobs", "execution_claim_token")
    op.drop_column("capture_jobs", "execution_generation")
    op.drop_column("capture_jobs", "execution_state")
    op.drop_column("capture_jobs", "execution_protocol")
