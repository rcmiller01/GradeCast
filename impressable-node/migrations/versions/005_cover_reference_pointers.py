"""Cover reference and user cover image pointers

Revision ID: 005_cover_refs
Revises: 004_audit_rl_events
Create Date: 2026-06-04

Adds additive pointer tables for the cover-only audit/grading loop:
  - gcd_clean_cover_refs: catalog clean front/back cover references by GCD issue
  - collection_cover_images: app-owned user front/back cover image refs by copy
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "005_cover_refs"
down_revision: Union[str, None] = "004_audit_rl_events"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create cover-reference pointer tables."""

    op.create_table(
        "gcd_clean_cover_refs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=False),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("gcd_issue_id", sa.Integer, nullable=False),
        sa.Column("gcd_series_id", sa.Integer, nullable=True),
        sa.Column("side", sa.String(10), nullable=False),
        sa.Column("provider", sa.String(50), nullable=False),
        sa.Column("source_url", sa.Text, nullable=False),
        sa.Column("image_uri", sa.Text, nullable=True),
        sa.Column("local_cache_path", sa.Text, nullable=True),
        sa.Column("image_sha256", sa.String(64), nullable=True),
        sa.Column("width", sa.Integer, nullable=True),
        sa.Column("height", sa.Integer, nullable=True),
        sa.Column("variant_name", sa.Text, nullable=True),
        sa.Column("variant_number", sa.Text, nullable=True),
        sa.Column(
            "match_status",
            sa.String(30),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("match_confidence", sa.Float, nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.Text, nullable=True),
        sa.Column("extra_data", postgresql.JSONB, nullable=True),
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
            "side IN ('front', 'back')",
            name="valid_clean_cover_side",
        ),
        sa.CheckConstraint(
            "match_status IN ('pending', 'verified', 'rejected', 'needs_review')",
            name="valid_clean_cover_match_status",
        ),
        sa.UniqueConstraint(
            "gcd_issue_id",
            "side",
            "source_url",
            name="uq_gcd_clean_cover_issue_side_source",
        ),
    )
    op.create_index(
        "ix_gcd_clean_cover_refs_issue_side",
        "gcd_clean_cover_refs",
        ["gcd_issue_id", "side"],
    )
    op.create_index(
        "ix_gcd_clean_cover_refs_series",
        "gcd_clean_cover_refs",
        ["gcd_series_id"],
    )
    op.create_index(
        "ix_gcd_clean_cover_refs_status",
        "gcd_clean_cover_refs",
        ["match_status"],
    )
    op.create_index(
        "ix_gcd_clean_cover_refs_sha256",
        "gcd_clean_cover_refs",
        ["image_sha256"],
    )
    op.create_index(
        "ix_gcd_clean_cover_refs_created_at",
        "gcd_clean_cover_refs",
        ["created_at"],
    )

    op.create_table(
        "collection_cover_images",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=False),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "collection_item_id",
            postgresql.UUID(as_uuid=False),
            sa.ForeignKey("collections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("gcd_issue_id", sa.Integer, nullable=True),
        sa.Column("side", sa.String(10), nullable=False),
        sa.Column("image_uri", sa.Text, nullable=False),
        sa.Column(
            "storage_backend",
            sa.String(30),
            nullable=False,
            server_default="local",
        ),
        sa.Column("mime_type", sa.String(100), nullable=True),
        sa.Column("file_size_bytes", sa.Integer, nullable=True),
        sa.Column("width", sa.Integer, nullable=True),
        sa.Column("height", sa.Integer, nullable=True),
        sa.Column("image_sha256", sa.String(64), nullable=True),
        sa.Column("capture_source", sa.String(40), nullable=True),
        sa.Column("capture_metadata", postgresql.JSONB, nullable=True),
        sa.Column("is_primary", sa.Boolean, nullable=False, server_default=sa.true()),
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
            "side IN ('front', 'back')",
            name="valid_collection_cover_image_side",
        ),
        sa.UniqueConstraint(
            "collection_item_id",
            "side",
            "image_sha256",
            name="uq_collection_cover_image_copy_side_hash",
        ),
    )
    op.create_index(
        "ix_collection_cover_images_collection_side",
        "collection_cover_images",
        ["collection_item_id", "side"],
    )
    op.create_index(
        "ix_collection_cover_images_user_gcd",
        "collection_cover_images",
        ["user_id", "gcd_issue_id"],
    )
    op.create_index(
        "ix_collection_cover_images_side",
        "collection_cover_images",
        ["side"],
    )
    op.create_index(
        "ix_collection_cover_images_sha256",
        "collection_cover_images",
        ["image_sha256"],
    )
    op.create_index(
        "ix_collection_cover_images_primary",
        "collection_cover_images",
        ["is_primary"],
    )
    op.create_index(
        "ix_collection_cover_images_created_at",
        "collection_cover_images",
        ["created_at"],
    )


def downgrade() -> None:
    """Drop cover-reference pointer tables."""

    op.drop_index("ix_collection_cover_images_created_at", table_name="collection_cover_images")
    op.drop_index("ix_collection_cover_images_primary", table_name="collection_cover_images")
    op.drop_index("ix_collection_cover_images_sha256", table_name="collection_cover_images")
    op.drop_index("ix_collection_cover_images_side", table_name="collection_cover_images")
    op.drop_index("ix_collection_cover_images_user_gcd", table_name="collection_cover_images")
    op.drop_index("ix_collection_cover_images_collection_side", table_name="collection_cover_images")
    op.drop_table("collection_cover_images")

    op.drop_index("ix_gcd_clean_cover_refs_created_at", table_name="gcd_clean_cover_refs")
    op.drop_index("ix_gcd_clean_cover_refs_sha256", table_name="gcd_clean_cover_refs")
    op.drop_index("ix_gcd_clean_cover_refs_status", table_name="gcd_clean_cover_refs")
    op.drop_index("ix_gcd_clean_cover_refs_series", table_name="gcd_clean_cover_refs")
    op.drop_index("ix_gcd_clean_cover_refs_issue_side", table_name="gcd_clean_cover_refs")
    op.drop_table("gcd_clean_cover_refs")
