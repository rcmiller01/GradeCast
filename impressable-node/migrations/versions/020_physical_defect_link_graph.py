"""Add the audit-only cross-view physical-defect identity graph."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "020_physical_defect_link_graph"
down_revision = "019_capture_durable_execution"
branch_labels = None
depends_on = None


def _uuid_pk() -> sa.Column:
    return sa.Column(
        "id",
        postgresql.UUID(as_uuid=False),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )


def upgrade() -> None:
    op.create_table(
        "physical_defect_instances",
        _uuid_pk(),
        sa.Column("physical_defect_id", sa.String(100), nullable=False, unique=True),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("physical_comic_id", sa.String(100), nullable=False),
        sa.Column("display_label", sa.String(160), nullable=False),
        sa.Column("canonical_family", sa.String(100), nullable=False),
        sa.Column("state", sa.String(30), nullable=False, server_default="active"),
        sa.Column("link_status", sa.String(30), nullable=False, server_default="singleton"),
        sa.Column("book_severity", sa.Integer()),
        sa.Column("severity_basis_observation_id", sa.String(100)),
        sa.Column(
            "severity_evidence_view_slots",
            postgresql.JSONB,
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint(
            "user_id",
            "physical_comic_id",
            "display_label",
            name="uq_physical_defect_display_label",
        ),
        sa.CheckConstraint(
            "state IN ('active', 'superseded')",
            name="valid_physical_defect_state",
        ),
        sa.CheckConstraint(
            "link_status IN ('singleton', 'linked')",
            name="valid_physical_defect_link_status",
        ),
        sa.CheckConstraint(
            "book_severity IS NULL OR book_severity BETWEEN 1 AND 5",
            name="valid_physical_defect_book_severity",
        ),
    )
    op.create_index("ix_physical_defect_instances_user_id", "physical_defect_instances", ["user_id"])
    op.create_index(
        "ix_physical_defect_instances_physical_comic_id",
        "physical_defect_instances",
        ["physical_comic_id"],
    )
    op.create_index(
        "ix_physical_defect_instances_canonical_family",
        "physical_defect_instances",
        ["canonical_family"],
    )
    op.create_index("ix_physical_defect_instances_state", "physical_defect_instances", ["state"])
    op.create_index(
        "ix_physical_defect_instances_link_status",
        "physical_defect_instances",
        ["link_status"],
    )

    op.create_table(
        "physical_defect_observations",
        _uuid_pk(),
        sa.Column("observation_id", sa.String(100), nullable=False, unique=True),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("physical_comic_id", sa.String(100), nullable=False),
        sa.Column(
            "audit_session_id",
            sa.String(512),
            sa.ForeignKey("audit_sessions.audit_session_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("proposal_id", sa.String(100), nullable=False),
        sa.Column("view", sa.String(30), nullable=False),
        sa.Column("family", sa.String(100), nullable=False),
        sa.Column("view_severity", sa.Integer()),
        sa.Column("source_kind", sa.String(30), nullable=False),
        sa.Column("membership_state", sa.String(30), nullable=False, server_default="needs_review"),
        sa.Column(
            "physical_defect_id",
            sa.String(100),
            sa.ForeignKey("physical_defect_instances.physical_defect_id", ondelete="RESTRICT"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint(
            "audit_session_id",
            "proposal_id",
            name="uq_physical_defect_observation_proposal",
        ),
        sa.CheckConstraint(
            "view IN ('front_flat', 'back_flat', 'front_angled', 'back_angled', 'centerfold')",
            name="valid_physical_defect_observation_view",
        ),
        sa.CheckConstraint(
            "source_kind IN ('automatic', 'human_added')",
            name="valid_physical_defect_observation_source",
        ),
        sa.CheckConstraint(
            "membership_state IN ('assigned', 'needs_review')",
            name="valid_physical_defect_membership_state",
        ),
        sa.CheckConstraint(
            "(membership_state = 'assigned' AND physical_defect_id IS NOT NULL) OR "
            "(membership_state = 'needs_review' AND physical_defect_id IS NULL)",
            name="valid_physical_defect_membership_target",
        ),
        sa.CheckConstraint(
            "view_severity IS NULL OR view_severity BETWEEN 1 AND 5",
            name="valid_physical_defect_view_severity",
        ),
    )
    for column in (
        "user_id",
        "physical_comic_id",
        "audit_session_id",
        "proposal_id",
        "view",
        "family",
        "membership_state",
        "physical_defect_id",
    ):
        op.create_index(
            f"ix_physical_defect_observations_{column}",
            "physical_defect_observations",
            [column],
        )

    op.create_table(
        "physical_defect_link_events",
        _uuid_pk(),
        sa.Column("event_id", sa.String(100), nullable=False, unique=True),
        sa.Column("client_event_id", sa.String(100), nullable=False, unique=True),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("physical_comic_id", sa.String(100), nullable=False),
        sa.Column("event_type", sa.String(60), nullable=False),
        sa.Column("actor_id", sa.String(100), nullable=False),
        sa.Column("source_observation_ids", postgresql.JSONB, nullable=False),
        sa.Column("before_instance_ids", postgresql.JSONB, nullable=False),
        sa.Column("after_instance_ids", postgresql.JSONB, nullable=False),
        sa.Column("link_method", sa.String(40), nullable=False),
        sa.Column("policy_version", sa.String(100)),
        sa.Column("model_version", sa.String(160)),
        sa.Column("activation_threshold", sa.Float()),
        sa.Column("link_confidence", sa.Float()),
        sa.Column("reason", sa.Text()),
        sa.Column("before_state", postgresql.JSONB, nullable=False),
        sa.Column("after_state", postgresql.JSONB, nullable=False),
        sa.Column("created_at_client", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at_server",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("request_payload", postgresql.JSONB, nullable=False),
        sa.CheckConstraint(
            "event_type IN ('physical_defect_created', 'observation_linked', "
            "'observation_unlinked', 'instances_merged', 'instance_split', "
            "'link_marked_review', 'book_severity_resolved')",
            name="valid_physical_defect_link_event_type",
        ),
        sa.CheckConstraint(
            "link_method IN ('human', 'system_singleton', 'automatic_suggestion')",
            name="valid_physical_defect_link_method",
        ),
        sa.CheckConstraint(
            "activation_threshold IS NULL OR "
            "(activation_threshold >= 0 AND activation_threshold <= 1)",
            name="valid_physical_defect_activation_threshold",
        ),
        sa.CheckConstraint(
            "link_confidence IS NULL OR (link_confidence >= 0 AND link_confidence <= 1)",
            name="valid_physical_defect_link_confidence",
        ),
    )
    for column in (
        "user_id",
        "physical_comic_id",
        "event_type",
        "actor_id",
        "created_at_client",
        "created_at_server",
    ):
        op.create_index(
            f"ix_physical_defect_link_events_{column}",
            "physical_defect_link_events",
            [column],
        )


def downgrade() -> None:
    op.drop_table("physical_defect_link_events")
    op.drop_table("physical_defect_observations")
    op.drop_table("physical_defect_instances")
