"""Collection soft delete (Recently deleted, 30 days) and the activity log.

deleted_at hides a comic from every ORM read while keeping its scans, price history
and cover images. collection_events records deleted / restored / purged entries and
keeps no foreign key so they survive a hard delete.

Deploy order matters: the read filter selects deleted_at on every collections query,
so run this migration BEFORE starting the new application code.
"""

import sqlalchemy as sa
from alembic import op

revision = "025_collection_soft_delete"
down_revision = "024_collection_premium"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("collections", sa.Column("deleted_at", sa.DateTime(timezone=True)))
    op.create_index(
        "ix_collections_deleted_at",
        "collections",
        ["deleted_at"],
        postgresql_where=sa.text("deleted_at IS NOT NULL"),
    )
    op.create_table(
        "collection_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("item_id", sa.String(36)),
        sa.Column("event", sa.String(40), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("detail", sa.JSON()),
    )
    op.create_index("ix_collection_events_user_id", "collection_events", ["user_id"])
    op.create_index("ix_collection_events_item_id", "collection_events", ["item_id"])
    op.create_index("ix_collection_events_at", "collection_events", ["at"])


def downgrade():
    op.drop_table("collection_events")
    op.drop_index("ix_collections_deleted_at", table_name="collections")
    op.drop_column("collections", "deleted_at")
