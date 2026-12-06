"""Durable mobile capture intake, auth rotation, and five-slot audit support.

Revision ID: 014_mobile_capture_intake
Revises: 013_unified_label_corpus
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "014_mobile_capture_intake"
down_revision = "013_unified_label_corpus"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("token_version", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "refresh_tokens",
        sa.Column(
            "family_id",
            sa.String(36),
            nullable=False,
            server_default=sa.text("gen_random_uuid()::text"),
        ),
    )
    op.add_column("refresh_tokens", sa.Column("parent_token_id", sa.String(36)))
    op.add_column("refresh_tokens", sa.Column("replaced_by_token_id", sa.String(36)))
    op.add_column("refresh_tokens", sa.Column("used_at", sa.DateTime(timezone=True)))
    op.add_column("refresh_tokens", sa.Column("revoked_reason", sa.String(40)))
    op.create_index("ix_refresh_tokens_family_id", "refresh_tokens", ["family_id"])
    op.create_index("ix_refresh_tokens_parent_token_id", "refresh_tokens", ["parent_token_id"])
    op.create_index(
        "ix_refresh_tokens_replaced_by_token_id",
        "refresh_tokens",
        ["replaced_by_token_id"],
    )

    op.create_table(
        "capture_submissions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("client_submission_id", sa.String(100), nullable=False),
        sa.Column("capture_plan", sa.String(60), nullable=False),
        sa.Column("contract_version", sa.String(40), nullable=False),
        sa.Column("state", sa.String(30), nullable=False),
        sa.Column("device_metadata", postgresql.JSONB, nullable=False),
        sa.Column("comic_id", sa.String(100)),
        sa.Column("dataset_use_allowed", sa.Boolean, nullable=False),
        sa.Column("retention_state", sa.String(30), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("protected_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint(
            "user_id",
            "client_submission_id",
            name="uq_capture_submission_user_client",
        ),
        sa.CheckConstraint(
            "state IN ('draft', 'archived', 'queued', 'processing', "
            "'audit_ready', 'failed', 'protected')",
            name="valid_capture_submission_state",
        ),
        sa.CheckConstraint(
            "retention_state IN ('unreviewed', 'audited', 'gold_eligible', 'excluded')",
            name="valid_capture_retention_state",
        ),
    )
    op.create_index("ix_capture_submissions_user", "capture_submissions", ["user_id"])
    op.create_index("ix_capture_submissions_state", "capture_submissions", ["state"])
    op.create_index("ix_capture_submissions_comic_id", "capture_submissions", ["comic_id"])

    op.create_table(
        "capture_assets",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "submission_id",
            sa.String(36),
            sa.ForeignKey("capture_submissions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("slot", sa.String(30), nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("client_asset_id", sa.String(100), nullable=False),
        sa.Column("predecessor_asset_id", sa.String(36)),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("object_key", sa.Text, nullable=False, unique=True),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("byte_size", sa.BigInteger, nullable=False),
        sa.Column("mime_type", sa.String(80), nullable=False),
        sa.Column("raw_width", sa.Integer, nullable=False),
        sa.Column("raw_height", sa.Integer, nullable=False),
        sa.Column("exif_orientation", sa.Integer),
        sa.Column("capture_metadata", postgresql.JSONB, nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True)),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "submission_id",
            "client_asset_id",
            name="uq_capture_asset_submission_client",
        ),
        sa.UniqueConstraint(
            "submission_id",
            "slot",
            "revision",
            name="uq_capture_asset_slot_revision",
        ),
        sa.CheckConstraint(
            "slot IN ('front_flat', 'back_flat', 'front_angled', "
            "'back_angled', 'centerfold')",
            name="valid_capture_asset_slot",
        ),
        sa.CheckConstraint(
            "state IN ('current', 'superseded', 'quarantined')",
            name="valid_capture_asset_state",
        ),
    )
    op.create_index("ix_capture_assets_submission", "capture_assets", ["submission_id"])
    op.create_index("ix_capture_assets_user", "capture_assets", ["user_id"])
    op.create_index("ix_capture_assets_slot", "capture_assets", ["slot"])
    op.create_index("ix_capture_assets_sha256", "capture_assets", ["sha256"])

    op.create_table(
        "capture_jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "submission_id",
            sa.String(36),
            sa.ForeignKey("capture_submissions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("job_type", sa.String(40), nullable=False),
        sa.Column("state", sa.String(30), nullable=False),
        sa.Column("attempt_count", sa.Integer, nullable=False),
        sa.Column("max_attempts", sa.Integer, nullable=False),
        sa.Column("manifest_object_key", sa.Text, nullable=False),
        sa.Column("result_object_key", sa.Text),
        sa.Column("result_sha256", sa.String(64)),
        sa.Column("error_class", sa.String(100)),
        sa.Column("error_message", sa.Text),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("queued_at", sa.DateTime(timezone=True)),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "state IN ('queued', 'running', 'complete', 'failed', 'dead_letter')",
            name="valid_capture_job_state",
        ),
        sa.CheckConstraint(
            "attempt_count >= 0 AND max_attempts BETWEEN 1 AND 10",
            name="valid_capture_job_attempts",
        ),
    )
    op.create_index("ix_capture_jobs_submission", "capture_jobs", ["submission_id"])
    op.create_index("ix_capture_jobs_user", "capture_jobs", ["user_id"])
    op.create_index("ix_capture_jobs_state", "capture_jobs", ["state"])

    op.create_table(
        "capture_artifacts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "submission_id",
            sa.String(36),
            sa.ForeignKey("capture_submissions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("asset_id", sa.String(36)),
        sa.Column("job_id", sa.String(36)),
        sa.Column("audit_session_id", sa.String(512)),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("kind", sa.String(60), nullable=False),
        sa.Column("schema_version", sa.String(40), nullable=False),
        sa.Column("producer", sa.String(100), nullable=False),
        sa.Column("producer_version", sa.String(100), nullable=False),
        sa.Column("object_key", sa.Text),
        sa.Column("inline_payload", postgresql.JSONB),
        sa.Column("sha256", sa.String(64)),
        sa.Column("byte_size", sa.BigInteger),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_capture_artifacts_submission", "capture_artifacts", ["submission_id"])
    op.create_index("ix_capture_artifacts_user", "capture_artifacts", ["user_id"])
    op.create_index("ix_capture_artifacts_kind", "capture_artifacts", ["kind"])
    op.create_index("ix_capture_artifacts_asset_id", "capture_artifacts", ["asset_id"])
    op.create_index("ix_capture_artifacts_job_id", "capture_artifacts", ["job_id"])
    op.create_index(
        "ix_capture_artifacts_audit_session_id",
        "capture_artifacts",
        ["audit_session_id"],
    )

    op.create_table(
        "capture_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("event_id", sa.String(100), nullable=False, unique=True),
        sa.Column(
            "submission_id",
            sa.String(36),
            sa.ForeignKey("capture_submissions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("asset_id", sa.String(36)),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("sequence", sa.Integer, nullable=False),
        sa.Column("event_type", sa.String(80), nullable=False),
        sa.Column("payload", postgresql.JSONB, nullable=False),
        sa.Column("created_at_client", sa.DateTime(timezone=True)),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "submission_id",
            "sequence",
            name="uq_capture_event_submission_sequence",
        ),
        sa.CheckConstraint("sequence >= 0", name="valid_capture_event_sequence"),
    )
    op.create_index("ix_capture_events_submission", "capture_events", ["submission_id"])
    op.create_index("ix_capture_events_user", "capture_events", ["user_id"])
    op.create_index("ix_capture_events_type", "capture_events", ["event_type"])
    op.create_index("ix_capture_events_asset_id", "capture_events", ["asset_id"])

    op.create_table(
        "capture_replication_receipts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "submission_id",
            sa.String(36),
            sa.ForeignKey("capture_submissions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("replica_id", sa.String(100), nullable=False),
        sa.Column("manifest_sha256", sa.String(64), nullable=False),
        sa.Column("object_count", sa.Integer, nullable=False),
        sa.Column("total_bytes", sa.BigInteger, nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "submission_id",
            "replica_id",
            name="uq_capture_replication_submission_replica",
        ),
    )
    op.create_index(
        "ix_capture_replication_submission",
        "capture_replication_receipts",
        ["submission_id"],
    )
    op.create_index(
        "ix_capture_replication_user",
        "capture_replication_receipts",
        ["user_id"],
    )

    op.add_column("premium_grade_records", sa.Column("submission_id", sa.String(36)))
    op.create_index(
        "ix_premium_grade_records_submission_id",
        "premium_grade_records",
        ["submission_id"],
    )
    op.create_foreign_key(
        "fk_premium_grade_capture_submission",
        "premium_grade_records",
        "capture_submissions",
        ["submission_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column("audit_sessions", sa.Column("submission_id", sa.String(36)))
    op.create_index("ix_audit_sessions_submission_id", "audit_sessions", ["submission_id"])
    op.create_foreign_key(
        "fk_audit_session_capture_submission",
        "audit_sessions",
        "capture_submissions",
        ["submission_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.drop_constraint("valid_audit_session_view", "audit_sessions", type_="check")
    op.create_check_constraint(
        "valid_audit_session_view",
        "audit_sessions",
        "view IN ('front_flat', 'back_flat', 'front_angled', 'back_angled', 'centerfold')",
    )
    op.drop_constraint("valid_audit_event_view", "audit_events", type_="check")
    op.create_check_constraint(
        "valid_audit_event_view",
        "audit_events",
        "view IN ('front_flat', 'back_flat', 'front_angled', 'back_angled', 'centerfold')",
    )


def downgrade() -> None:
    op.drop_constraint("valid_audit_event_view", "audit_events", type_="check")
    op.create_check_constraint(
        "valid_audit_event_view",
        "audit_events",
        "view IN ('front_flat', 'back_flat')",
    )
    op.drop_constraint("valid_audit_session_view", "audit_sessions", type_="check")
    op.create_check_constraint(
        "valid_audit_session_view",
        "audit_sessions",
        "view IN ('front_flat', 'back_flat')",
    )
    op.drop_constraint("fk_audit_session_capture_submission", "audit_sessions", type_="foreignkey")
    op.drop_index("ix_audit_sessions_submission_id", table_name="audit_sessions")
    op.drop_column("audit_sessions", "submission_id")
    op.drop_constraint(
        "fk_premium_grade_capture_submission",
        "premium_grade_records",
        type_="foreignkey",
    )
    op.drop_index("ix_premium_grade_records_submission_id", table_name="premium_grade_records")
    op.drop_column("premium_grade_records", "submission_id")
    op.drop_table("capture_replication_receipts")
    op.drop_table("capture_events")
    op.drop_table("capture_artifacts")
    op.drop_table("capture_jobs")
    op.drop_table("capture_assets")
    op.drop_table("capture_submissions")
    op.drop_index("ix_refresh_tokens_replaced_by_token_id", table_name="refresh_tokens")
    op.drop_index("ix_refresh_tokens_parent_token_id", table_name="refresh_tokens")
    op.drop_index("ix_refresh_tokens_family_id", table_name="refresh_tokens")
    for column in (
        "revoked_reason",
        "used_at",
        "replaced_by_token_id",
        "parent_token_id",
        "family_id",
    ):
        op.drop_column("refresh_tokens", column)
    op.drop_column("users", "token_version")
