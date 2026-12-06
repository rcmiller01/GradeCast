"""Deletes reach the Mac capture replica.

``capture_replica_deletions``: one tombstone per captured book the node deleted (Delete forever, the
30-day purge, account deletion) that the replica may hold. The sync API serves the unconfirmed ones;
the replica deletes its copy and posts a receipt recorded on the row. No account id and no foreign
key, so the deletes that write a tombstone cannot sweep it away.

Additive: one new table. The API runs pending migrations at startup.
"""

import sqlalchemy as sa
from alembic import op

revision = "043_capture_replica_deletions"
down_revision = "042_apple_revocation"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "capture_replica_deletions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("submission_id", sa.String(36), nullable=False),
        sa.Column("owner_key", sa.String(64), nullable=False),
        sa.Column("reason", sa.String(20), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("replica_id", sa.String(100)),
        sa.Column("files_removed", sa.Integer()),
        sa.Column("confirmed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("submission_id", name="uq_capture_replica_deletions_submission_id"),
        sa.CheckConstraint("reason IN ('comic_deleted', 'account_deleted')",
                           name="ck_capture_replica_deletions_reason"),
    )
    op.create_index("ix_capture_replica_deletions_owner_key", "capture_replica_deletions", ["owner_key"])


def downgrade():
    op.drop_index("ix_capture_replica_deletions_owner_key", table_name="capture_replica_deletions")
    op.drop_table("capture_replica_deletions")
