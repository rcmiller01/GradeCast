"""Accounts for other people: invite codes and the record of a deleted account (alpha plan M1.5).

``invite_codes`` holds the sign-up codes an operator issues: only a hash of each code, who it was
noted for, and when it was used, expired or revoked. ``account_deletions`` records that an account
was deleted and what was removed, without naming anyone; its ``storage_key`` is the one-way key the
account's files were stored under, so the same prefix can be purged from backups and replicas.

Additive. The API runs pending migrations at startup.
"""

import sqlalchemy as sa
from alembic import op

revision = "030_accounts"
down_revision = "029_hosted_limits"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "invite_codes",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("label", sa.String(200)),
        sa.Column("created_by", sa.String(100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("used_at", sa.DateTime(timezone=True)),
        sa.Column("used_by", sa.String(100)),
    )
    op.create_index("uq_invite_codes_code_hash", "invite_codes", ["code_hash"], unique=True)
    op.create_table(
        "account_deletions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("storage_key", sa.String(64), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.String(20), nullable=False),
        sa.Column("rows_deleted", sa.JSON(), nullable=False),
        sa.Column("objects_deleted", sa.Integer(), nullable=False),
    )


def downgrade():
    op.drop_table("account_deletions")
    op.drop_index("uq_invite_codes_code_hash", table_name="invite_codes")
    op.drop_table("invite_codes")
