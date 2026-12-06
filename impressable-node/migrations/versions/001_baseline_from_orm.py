"""Baseline schema from db_models ORM

Revision ID: 001_baseline
Revises:
Create Date: 2026-02-24

Creates all 14 ORM tables as defined in app/models/db_models.py.
For existing databases that already have these tables, run:
    alembic stamp head
For fresh installs:
    alembic upgrade head
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "001_baseline"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create all core tables."""

    # Enable pgvector extension
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    # ── users (auth / Cognito-style) ──────────────────────────────
    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("sub", sa.String(100), unique=True, nullable=False),
        sa.Column("email", sa.String(255), unique=True, nullable=False),
        sa.Column("email_verified", sa.Boolean, default=False),
        sa.Column("username", sa.String(100), unique=True),
        sa.Column("phone_number", sa.String(20)),
        sa.Column("phone_number_verified", sa.Boolean, default=False),
        sa.Column("given_name", sa.String(100)),
        sa.Column("family_name", sa.String(100)),
        sa.Column("picture_url", sa.Text),
        sa.Column("enabled", sa.Boolean, default=True),
        sa.Column("account_status", sa.String(20), default="CONFIRMED"),
        sa.Column("password_hash", sa.Text),
        sa.Column("mfa_enabled", sa.Boolean, default=False),
        sa.Column("mfa_secret", sa.Text),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
        sa.Column("last_login_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "account_status IN ('UNCONFIRMED', 'CONFIRMED', 'ARCHIVED', "
            "'COMPROMISED', 'RESET_REQUIRED')",
            name="valid_account_status",
        ),
    )
    op.create_index("ix_users_sub", "users", ["sub"])
    op.create_index("ix_users_email", "users", ["email"])
    op.create_index("ix_users_username", "users", ["username"])

    # ── refresh_tokens ────────────────────────────────────────────
    op.create_table(
        "refresh_tokens",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(64), unique=True, nullable=False),
        sa.Column("device_id", sa.String(100)),
        sa.Column("user_agent", sa.Text),
        sa.Column("ip_address", sa.String(45)),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_refresh_tokens_user_id", "refresh_tokens", ["user_id"])
    op.create_index("ix_refresh_tokens_expires_at", "refresh_tokens", ["expires_at"])

    # ── verification_tokens ───────────────────────────────────────
    op.create_table(
        "verification_tokens",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(64), unique=True, nullable=False),
        sa.Column("token_type", sa.String(20), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "token_type IN ('email_verify', 'password_reset', 'mfa_setup')",
            name="valid_token_type",
        ),
    )
    op.create_index("ix_verification_tokens_user_id", "verification_tokens", ["user_id"])
    op.create_index(
        "ix_verification_tokens_expires_at", "verification_tokens", ["expires_at"]
    )

    # ── collections ───────────────────────────────────────────────
    op.create_table(
        "collections",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("issue_number", sa.Text),
        sa.Column("publisher", sa.Text),
        sa.Column("year", sa.Integer),
        sa.Column("volume", sa.Text),
        sa.Column("variant", sa.Text),
        sa.Column("gcd_issue_id", sa.Integer),
        sa.Column("state", sa.String(20), nullable=False, default="owned"),
        sa.Column("state_details", sa.JSON),
        sa.Column("grade", sa.Numeric(3, 1)),
        sa.Column("grade_source", sa.String(20)),
        sa.Column("grade_confidence", sa.Numeric(3, 2)),
        sa.Column("certification_number", sa.Text),
        sa.Column("grading_state", sa.String(20), default="fuzzy"),
        sa.Column("copy_id", sa.String(50)),
        sa.Column("cover_image_url", sa.Text),
        sa.Column("cover_embedding", Vector(1536)),
        sa.Column("fmv_value", sa.Numeric(10, 2)),
        sa.Column("fmv_currency", sa.String(10), default="USD"),
        sa.Column("fmv_last_updated", sa.DateTime(timezone=True)),
        sa.Column("purchase_price", sa.Numeric(10, 2)),
        sa.Column("purchase_date", sa.DateTime(timezone=True)),
        sa.Column("notes", sa.Text),
        sa.Column("tags", postgresql.ARRAY(sa.Text)),
        sa.Column("extra_data", sa.JSON),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "state IN ('owned', 'wishlist', 'disposition')", name="valid_state"
        ),
        sa.CheckConstraint(
            "grade_source IN ('ai_fuzzy', 'ai_full', 'manual', 'certified')",
            name="valid_grade_source",
        ),
        sa.CheckConstraint(
            "grading_state IN ('fuzzy', 'full', 'regraded')",
            name="valid_grading_state",
        ),
    )
    op.create_index("ix_collections_user_id", "collections", ["user_id"])
    op.create_index("ix_collections_title", "collections", ["title"])
    op.create_index("ix_collections_gcd_issue_id", "collections", ["gcd_issue_id"])
    op.create_index("ix_collections_state", "collections", ["state"])

    # ── scans ─────────────────────────────────────────────────────
    op.create_table(
        "scans",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column(
            "collection_item_id",
            postgresql.UUID(as_uuid=False),
            sa.ForeignKey("collections.id", ondelete="SET NULL"),
        ),
        sa.Column("image_url", sa.Text, nullable=False),
        sa.Column("view", sa.String(20)),
        sa.Column("grade_result", sa.JSON, nullable=False),
        sa.Column("defects", sa.JSON),
        sa.Column("dimension_scores", sa.JSON),
        sa.Column("confidence_score", sa.Numeric(3, 2)),
        sa.Column("confidence_display", sa.String(50)),
        sa.Column("grade_range", sa.JSON),
        sa.Column("roi_data", sa.JSON),
        sa.Column("model_version", sa.String(50)),
        sa.Column("mode", sa.String(20)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_scans_user_id", "scans", ["user_id"])
    op.create_index("ix_scans_collection_item_id", "scans", ["collection_item_id"])
    op.create_index("ix_scans_created_at", "scans", ["created_at"])

    # ── comic_identification_cache ────────────────────────────────
    op.create_table(
        "comic_identification_cache",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("issue_number", sa.Text),
        sa.Column("publisher", sa.Text),
        sa.Column("year", sa.Integer),
        sa.Column("volume", sa.Text),
        sa.Column("metron_id", sa.Integer),
        sa.Column("gcd_id", sa.Integer),
        sa.Column("gcd_issue_id", sa.Integer),
        sa.Column("marvel_id", sa.Text),
        sa.Column("cover_url", sa.Text),
        sa.Column("series_info", sa.JSON),
        sa.Column("extra_data", sa.JSON),
        sa.Column("last_updated", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "title", "issue_number", "publisher", "volume",
            name="unique_comic_identity",
        ),
    )
    op.create_index("ix_comic_identification_cache_title", "comic_identification_cache", ["title"])
    op.create_index("ix_comic_identification_cache_gcd_id", "comic_identification_cache", ["gcd_id"])
    op.create_index(
        "ix_comic_identification_cache_gcd_issue_id",
        "comic_identification_cache",
        ["gcd_issue_id"],
    )

    # ── fmv_history ───────────────────────────────────────────────
    op.create_table(
        "fmv_history",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column(
            "collection_item_id",
            postgresql.UUID(as_uuid=False),
            sa.ForeignKey("collections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("grade", sa.Numeric(3, 1)),
        sa.Column("value", sa.Numeric(10, 2)),
        sa.Column("currency", sa.String(10), default="USD"),
        sa.Column("source", sa.String(50)),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_fmv_history_collection_item_id", "fmv_history", ["collection_item_id"])
    op.create_index("ix_fmv_history_recorded_at", "fmv_history", ["recorded_at"])

    # ── market_data_points ────────────────────────────────────────
    op.create_table(
        "market_data_points",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("source", sa.String(50), nullable=False),
        sa.Column("source_id", sa.String(100), nullable=False),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("issue_key", sa.String(100)),
        sa.Column("grade", sa.String(20)),
        sa.Column("price", sa.Numeric(10, 2), nullable=False),
        sa.Column("currency", sa.String(10), default="USD"),
        sa.Column("date_sold", sa.DateTime(timezone=True), nullable=False),
        sa.Column("url", sa.Text),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("source", "source_id", name="unique_market_data"),
    )
    op.create_index("ix_market_data_points_issue_key", "market_data_points", ["issue_key"])
    op.create_index("ix_market_data_points_date_sold", "market_data_points", ["date_sold"])

    # ── user_accounts ─────────────────────────────────────────────
    op.create_table(
        "user_accounts",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.String(100), nullable=False, unique=True),
        sa.Column("email", sa.String(255)),
        sa.Column("tier", sa.String(20), nullable=False, default="free"),
        sa.Column("tier_expires_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("soft_unlock_active", sa.Boolean, default=False),
        sa.Column("soft_unlock_expires_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "tier IN ('free', 'pro', 'pro_plus')", name="valid_tier"
        ),
    )
    op.create_index("ix_user_accounts_user_id", "user_accounts", ["user_id"])
    op.create_index("ix_user_accounts_tier", "user_accounts", ["tier"])

    # ── usage_counters ────────────────────────────────────────────
    op.create_table(
        "usage_counters",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("month", sa.String(7), nullable=False),
        sa.Column("fuzzy_grades", sa.Integer, default=0),
        sa.Column("full_grades", sa.Integer, default=0),
        sa.Column("books_uploaded", sa.Integer, default=0),
        sa.Column("collection_size", sa.Integer, default=0),
        sa.Column("locked_panel_views", sa.Integer, default=0),
        sa.UniqueConstraint("user_id", "month", name="unique_usage_month"),
    )

    # ── grading_sessions ──────────────────────────────────────────
    op.create_table(
        "grading_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("session_name", sa.String(255)),
        sa.Column("description", sa.Text),
        sa.Column("status", sa.String(20), default="in_progress"),
        sa.Column("title", sa.Text),
        sa.Column("issue_number", sa.Text),
        sa.Column("publisher", sa.Text),
        sa.Column("year", sa.Integer),
        sa.Column("gcd_issue_id", sa.Integer),
        sa.Column("final_grade", sa.Numeric(3, 1)),
        sa.Column("grade_confidence", sa.Numeric(3, 2)),
        sa.Column("defect_count", sa.Integer, default=0),
        sa.Column("settings", sa.JSON),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('in_progress', 'completed', 'archived')",
            name="valid_session_status",
        ),
    )
    op.create_index("ix_grading_sessions_user_id", "grading_sessions", ["user_id"])
    op.create_index("ix_grading_sessions_status", "grading_sessions", ["status"])
    op.create_index("ix_grading_sessions_created_at", "grading_sessions", ["created_at"])

    # ── session_images ────────────────────────────────────────────
    op.create_table(
        "session_images",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column(
            "session_id",
            postgresql.UUID(as_uuid=False),
            sa.ForeignKey("grading_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("image_url", sa.Text, nullable=False),
        sa.Column("image_type", sa.String(20), nullable=False),
        sa.Column("processing_status", sa.String(20), default="pending"),
        sa.Column("detected_defects", sa.JSON),
        sa.Column("grade_result", sa.JSON),
        sa.Column("model_version", sa.String(50)),
        sa.Column("original_filename", sa.String(255)),
        sa.Column("file_size_bytes", sa.Integer),
        sa.Column("width", sa.Integer),
        sa.Column("height", sa.Integer),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "image_type IN ('front_cover', 'back_cover', 'interior', 'spine', 'other')",
            name="valid_image_type",
        ),
        sa.CheckConstraint(
            "processing_status IN ('pending', 'processing', 'completed', 'failed')",
            name="valid_processing_status",
        ),
    )
    op.create_index("ix_session_images_session_id", "session_images", ["session_id"])
    op.create_index("ix_session_images_user_id", "session_images", ["user_id"])
    op.create_index("ix_session_images_uploaded_at", "session_images", ["uploaded_at"])

    # ── annotations ───────────────────────────────────────────────
    op.create_table(
        "annotations",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("annotation_name", sa.String(255)),
        sa.Column("dataset_version", sa.String(50)),
        sa.Column("annotation_type", sa.String(20), nullable=False),
        sa.Column("coco_data", sa.JSON, nullable=False),
        sa.Column("image_count", sa.Integer),
        sa.Column("annotation_count", sa.Integer),
        sa.Column("defect_types_count", sa.Integer),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "annotation_type IN ('vlm', 'yolo', 'human_corrected', 'hybrid')",
            name="valid_annotation_type",
        ),
    )
    op.create_index("ix_annotations_user_id", "annotations", ["user_id"])
    op.create_index("ix_annotations_dataset_version", "annotations", ["dataset_version"])
    op.create_index("ix_annotations_created_at", "annotations", ["created_at"])

    # ── exports ───────────────────────────────────────────────────
    op.create_table(
        "exports",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("export_type", sa.String(20), nullable=False),
        sa.Column("export_format", sa.String(20)),
        sa.Column("entity_type", sa.String(50)),
        sa.Column("entity_id", postgresql.UUID(as_uuid=False)),
        sa.Column("file_url", sa.Text),
        sa.Column("file_size_bytes", sa.Integer),
        sa.Column("settings", sa.JSON),
        sa.Column("status", sa.String(20), default="pending"),
        sa.Column("error_message", sa.Text),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "export_type IN ('pdf_report', 'csv_collection', 'json_backup', "
            "'coco_annotations')",
            name="valid_export_type",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'failed')",
            name="valid_export_status",
        ),
    )
    op.create_index("ix_exports_user_id", "exports", ["user_id"])
    op.create_index("ix_exports_status", "exports", ["status"])
    op.create_index("ix_exports_created_at", "exports", ["created_at"])
    op.create_index("ix_exports_expires_at", "exports", ["expires_at"])


def downgrade() -> None:
    """Drop all tables in reverse dependency order."""
    op.drop_table("exports")
    op.drop_table("annotations")
    op.drop_table("session_images")
    op.drop_table("grading_sessions")
    op.drop_table("usage_counters")
    op.drop_table("user_accounts")
    op.drop_table("market_data_points")
    op.drop_table("fmv_history")
    op.drop_table("scans")
    op.drop_table("comic_identification_cache")
    op.drop_table("collections")
    op.drop_table("verification_tokens")
    op.drop_table("refresh_tokens")
    op.drop_table("users")
    op.execute("DROP EXTENSION IF EXISTS vector")
