"""Hosted book ledger: the books an account may grade on our model key (alpha plan M1.2).

``user_accounts`` (from the baseline) already holds each account's tier. This adds the ledger of
grants, consumptions and refunds that the first-run allowance is read from. The balance is always
computed from these rows. One first-run grant per account and one consumption per job are enforced
by partial unique indexes, so a retried request cannot grant or charge twice.

Additive. The API runs pending migrations at startup. ``downgrade`` drops only the ledger.
"""

import sqlalchemy as sa
from alembic import op

revision = "028_hosted_book_ledger"
down_revision = "027_collection_ops"
branch_labels = None
depends_on = None


def upgrade():
    # The baseline creates user_accounts, but nothing ever read it, so a database that was stamped
    # instead of migrated may not have it. Create it here if it is missing.
    if not sa.inspect(op.get_bind()).has_table("user_accounts"):
        op.create_table(
            "user_accounts",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.String(100), nullable=False),
            sa.Column("email", sa.String(255)),
            sa.Column("tier", sa.String(20), nullable=False, server_default="free"),
            sa.Column("tier_expires_at", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("soft_unlock_active", sa.Boolean(), server_default=sa.false()),
            sa.Column("soft_unlock_expires_at", sa.DateTime(timezone=True)),
            sa.CheckConstraint("tier IN ('free', 'pro', 'pro_plus')", name="valid_tier"),
        )
        op.create_index("ix_user_accounts_user_id", "user_accounts", ["user_id"], unique=True)
        op.create_index("ix_user_accounts_tier", "user_accounts", ["tier"])
    op.create_table(
        "hosted_book_ledger",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("books", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.String(64)),
        sa.Column("reason", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('grant', 'consume', 'refund')", name="hosted_book_kind"),
        sa.CheckConstraint("books > 0", name="hosted_book_positive"),
    )
    op.create_index("ix_hosted_book_ledger_user_id", "hosted_book_ledger", ["user_id"])
    op.create_index("uq_hosted_book_first_run", "hosted_book_ledger", ["user_id"], unique=True,
                    postgresql_where=sa.text("reason = 'first_run'"))
    op.create_index("uq_hosted_book_consume_job", "hosted_book_ledger", ["job_id"], unique=True,
                    postgresql_where=sa.text("kind = 'consume'"))


def downgrade():
    op.drop_index("uq_hosted_book_consume_job", table_name="hosted_book_ledger")
    op.drop_index("uq_hosted_book_first_run", table_name="hosted_book_ledger")
    op.drop_index("ix_hosted_book_ledger_user_id", table_name="hosted_book_ledger")
    op.drop_table("hosted_book_ledger")
