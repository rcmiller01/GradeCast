"""Audit session and RL event store

Revision ID: 004_audit_rl_events
Revises: 003_harness_initial
Create Date: 2026-06-04

Adds durable backend storage for the React PWA/mobile audit contract:
  - audit_sessions: cover-level human QA sessions
  - audit_proposals: current proposal snapshots for each session
  - audit_events: append-only before/after human edits for RL/training
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "004_audit_rl_events"
down_revision: Union[str, None] = "003_harness_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create audit-session and append-only event tables."""

    op.create_table(
        "audit_sessions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=False),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("audit_session_id", sa.String(100), nullable=False, unique=True),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("collection_item_id", sa.String(100), nullable=True),
        sa.Column("gcd_issue_id", sa.Integer, nullable=True),
        sa.Column("rl_group_id", sa.String(100), nullable=True),
        sa.Column("rl_group_index", sa.Integer, nullable=True),
        sa.Column("rl_group_size", sa.Integer, nullable=True),
        sa.Column("title", sa.Text, nullable=True),
        sa.Column("issue", sa.Text, nullable=True),
        sa.Column("view", sa.String(30), nullable=False),
        sa.Column("image_url", sa.Text, nullable=True),
        sa.Column("reference_label", sa.Text, nullable=True),
        sa.Column("submitted_cover_image_uri", sa.Text, nullable=True),
        sa.Column("clean_reference_image_uri", sa.Text, nullable=True),
        sa.Column("pipeline_version", sa.String(100), nullable=True),
        sa.Column("source_models", postgresql.JSONB, nullable=True),
        sa.Column("page_color", sa.String(40), nullable=False, server_default="unknown"),
        sa.Column("reviewer_id", sa.String(100), nullable=True),
        sa.Column("sync_state", sa.String(20), nullable=False, server_default="synced"),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("created_at_client", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at_client", sa.DateTime(timezone=True), nullable=True),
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
        sa.CheckConstraint(
            "view IN ('front_flat', 'back_flat')",
            name="valid_audit_session_view",
        ),
        sa.CheckConstraint(
            "sync_state IN ('local', 'queued', 'synced', 'conflict')",
            name="valid_audit_session_sync_state",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'complete', 'archived')",
            name="valid_audit_session_status",
        ),
    )
    op.create_index("ix_audit_sessions_user_id", "audit_sessions", ["user_id"])
    op.create_index("ix_audit_sessions_collection_item_id", "audit_sessions", ["collection_item_id"])
    op.create_index("ix_audit_sessions_gcd_issue_id", "audit_sessions", ["gcd_issue_id"])
    op.create_index("ix_audit_sessions_rl_group_id", "audit_sessions", ["rl_group_id"])
    op.create_index("ix_audit_sessions_rl_group_index", "audit_sessions", ["rl_group_index"])
    op.create_index("ix_audit_sessions_view", "audit_sessions", ["view"])
    op.create_index("ix_audit_sessions_reviewer_id", "audit_sessions", ["reviewer_id"])
    op.create_index("ix_audit_sessions_sync_state", "audit_sessions", ["sync_state"])
    op.create_index("ix_audit_sessions_status", "audit_sessions", ["status"])
    op.create_index("ix_audit_sessions_created_at", "audit_sessions", ["created_at"])

    op.create_table(
        "audit_proposals",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=False),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "audit_session_id",
            sa.String(100),
            sa.ForeignKey("audit_sessions.audit_session_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("proposal_id", sa.String(100), nullable=False),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("proposal_order", sa.Integer, nullable=True),
        sa.Column("family", sa.String(100), nullable=True),
        sa.Column("original_family", sa.String(100), nullable=True),
        sa.Column("bbox", postgresql.JSONB, nullable=True),
        sa.Column("original_bbox", postgresql.JSONB, nullable=True),
        sa.Column("status", sa.String(30), nullable=False, server_default="pending"),
        sa.Column("original_status", sa.String(30), nullable=True),
        sa.Column("source", sa.String(40), nullable=True),
        sa.Column("pressability", sa.String(40), nullable=True),
        sa.Column("color_break", sa.Boolean, nullable=True),
        sa.Column("dino", postgresql.JSONB, nullable=True),
        sa.Column("vlm", postgresql.JSONB, nullable=True),
        sa.Column("vlm_notes", sa.Text, nullable=True),
        sa.Column("original_vlm_notes", sa.Text, nullable=True),
        sa.Column("reviewer_note", sa.Text, nullable=True),
        sa.Column("updated_at_client", sa.DateTime(timezone=True), nullable=True),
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
        sa.UniqueConstraint(
            "audit_session_id",
            "proposal_id",
            name="uq_audit_proposals_session_proposal",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'accepted', 'rejected', 'needs_review')",
            name="valid_audit_proposal_status",
        ),
    )
    op.create_index("ix_audit_proposals_audit_session_id", "audit_proposals", ["audit_session_id"])
    op.create_index("ix_audit_proposals_user_id", "audit_proposals", ["user_id"])
    op.create_index("ix_audit_proposals_family", "audit_proposals", ["family"])
    op.create_index("ix_audit_proposals_status", "audit_proposals", ["status"])

    op.create_table(
        "audit_events",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=False),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("event_id", sa.String(100), nullable=False, unique=True),
        sa.Column("client_event_id", sa.String(100), nullable=False, unique=True),
        sa.Column(
            "audit_session_id",
            sa.String(100),
            sa.ForeignKey("audit_sessions.audit_session_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("collection_item_id", sa.String(100), nullable=True),
        sa.Column("gcd_issue_id", sa.Integer, nullable=True),
        sa.Column("rl_group_id", sa.String(100), nullable=True),
        sa.Column("rl_group_index", sa.Integer, nullable=True),
        sa.Column("rl_group_size", sa.Integer, nullable=True),
        sa.Column("view", sa.String(30), nullable=False),
        sa.Column("proposal_id", sa.String(100), nullable=True),
        sa.Column("event_type", sa.String(60), nullable=False),
        sa.Column("created_at_client", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at_server",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("reviewer_id", sa.String(100), nullable=False),
        sa.Column("online_state", sa.String(20), nullable=False),
        sa.Column("source_models", postgresql.JSONB, nullable=False),
        sa.Column("before_state", postgresql.JSONB, nullable=True),
        sa.Column("after_state", postgresql.JSONB, nullable=True),
        sa.Column("reason", sa.Text, nullable=True),
        sa.Column("page_color", sa.String(40), nullable=False, server_default="unknown"),
        sa.Column("display", postgresql.JSONB, nullable=False),
        sa.Column("sync_status", sa.String(20), nullable=False, server_default="synced"),
        sa.Column("conflict_state", sa.String(60), nullable=False, server_default="none"),
        sa.Column("request_payload", postgresql.JSONB, nullable=False),
        sa.CheckConstraint(
            "view IN ('front_flat', 'back_flat')",
            name="valid_audit_event_view",
        ),
        sa.CheckConstraint(
            "online_state IN ('online', 'offline')",
            name="valid_audit_event_online_state",
        ),
        sa.CheckConstraint(
            "sync_status IN ('queued', 'syncing', 'synced', 'failed', 'conflict')",
            name="valid_audit_event_sync_status",
        ),
    )
    op.create_index("ix_audit_events_audit_session_id", "audit_events", ["audit_session_id"])
    op.create_index("ix_audit_events_user_id", "audit_events", ["user_id"])
    op.create_index("ix_audit_events_collection_item_id", "audit_events", ["collection_item_id"])
    op.create_index("ix_audit_events_gcd_issue_id", "audit_events", ["gcd_issue_id"])
    op.create_index("ix_audit_events_rl_group_id", "audit_events", ["rl_group_id"])
    op.create_index("ix_audit_events_rl_group_index", "audit_events", ["rl_group_index"])
    op.create_index("ix_audit_events_view", "audit_events", ["view"])
    op.create_index("ix_audit_events_proposal_id", "audit_events", ["proposal_id"])
    op.create_index("ix_audit_events_event_type", "audit_events", ["event_type"])
    op.create_index("ix_audit_events_created_at_client", "audit_events", ["created_at_client"])
    op.create_index("ix_audit_events_created_at_server", "audit_events", ["created_at_server"])
    op.create_index("ix_audit_events_reviewer_id", "audit_events", ["reviewer_id"])
    op.create_index("ix_audit_events_sync_status", "audit_events", ["sync_status"])
    op.create_index("ix_audit_events_conflict_state", "audit_events", ["conflict_state"])
    op.create_index(
        "ix_audit_events_session_client_time",
        "audit_events",
        ["audit_session_id", "created_at_client"],
    )


def downgrade() -> None:
    """Drop audit tables in reverse dependency order."""
    op.drop_table("audit_events")
    op.drop_table("audit_proposals")
    op.drop_table("audit_sessions")
