"""What each account agreed to: terms, privacy notice and the training choice (alpha plan M1.6).

``account_consents`` is append-only. Sign-up adds the accepted terms version, the accepted privacy
version and the training choice; changing the choice in Settings adds another row. The latest
``training`` row for an account is its current choice, and label exports read it.

Additive. The API runs pending migrations at startup.
"""

import sqlalchemy as sa
from alembic import op

revision = "031_account_consents"
down_revision = "030_accounts"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "account_consents",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("version", sa.String(64), nullable=False),
        sa.Column("granted", sa.Boolean(), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('terms', 'privacy', 'training')", name="account_consent_kind"),
    )
    op.create_index("ix_account_consents_user_id", "account_consents", ["user_id"])


def downgrade():
    op.drop_index("ix_account_consents_user_id", table_name="account_consents")
    op.drop_table("account_consents")
