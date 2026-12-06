"""Collection write operations from the phone (sync phase 3).

``collection_ops`` remembers each applied op_id per account so a retried request is answered
from the stored result and never applied twice. ``collections.field_edited_at`` records when each
user-editable field was last edited so the newest edit wins even when edits arrive out of order.

Additive. Deploy order: run before starting the new application code.
"""

import sqlalchemy as sa
from alembic import op

revision = "027_collection_ops"
down_revision = "026_collection_change_feed"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("collections", sa.Column("field_edited_at", sa.JSON()))
    op.create_table(
        "collection_ops",
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("op_id", sa.String(64), nullable=False),
        sa.Column("type", sa.String(20), nullable=False),
        sa.Column("item_id", sa.String(36)),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "op_id"),
    )
    op.create_index("ix_collection_ops_created_at", "collection_ops", ["created_at"])


def downgrade():
    op.drop_index("ix_collection_ops_created_at", table_name="collection_ops")
    op.drop_table("collection_ops")
    op.drop_column("collections", "field_edited_at")
