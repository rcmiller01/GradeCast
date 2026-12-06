"""Remember how many included books a deleted account used (Robert, 10 Nov 2026; alpha plan M1).

``allowance_memory`` holds, per deleted account that had used any included books, a keyed one-way
code of its email address and the number used. Sign-up with the same address carries the number
into the new account and removes the row, so deleting and joining again does not renew the books.

Additive. The API runs pending migrations at startup.
"""

import sqlalchemy as sa
from alembic import op

revision = "032_allowance_memory"
down_revision = "031_account_consents"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "allowance_memory",
        sa.Column("email_hash", sa.String(64), primary_key=True),
        sa.Column("books_used", sa.Integer(), nullable=False),
        sa.Column("remembered_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("allowance_memory")
