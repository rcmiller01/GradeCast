"""Sign in with Google and Apple (M5b, 2026-11-15; mobile/wire_contract_v1.md, "Routes the Android app calls").

``oauth_identities``: a provider identity ``(provider, subject)`` linked to an account, removed with it
(``ON DELETE CASCADE``). ``oauth_handoffs``: the browser hand-off's one-time codes, stored hashed with
the verified claims and the app's challenge, for five minutes.

Additive: two new tables. The API runs pending migrations at startup.
"""

import sqlalchemy as sa
from alembic import op

revision = "040_oauth_identities"
down_revision = "039_market_values"
branch_labels = None
depends_on = None


def upgrade():
    users_id = sa.Uuid(as_uuid=False)
    op.create_table(
        "oauth_identities",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", users_id, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("subject", sa.String(255), nullable=False),
        sa.Column("email", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("provider", "subject", name="uq_oauth_identities_provider_subject"),
    )
    op.create_index("ix_oauth_identities_user_id", "oauth_identities", ["user_id"])
    op.create_table(
        "oauth_handoffs",
        sa.Column("code_hash", sa.String(64), primary_key=True),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("subject", sa.String(255), nullable=False),
        sa.Column("email", sa.String(255), nullable=True),
        sa.Column("email_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("given_name", sa.String(100), nullable=True),
        sa.Column("family_name", sa.String(100), nullable=True),
        sa.Column("challenge", sa.String(128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_oauth_handoffs_expires_at", "oauth_handoffs", ["expires_at"])


def downgrade():
    op.drop_index("ix_oauth_handoffs_expires_at", table_name="oauth_handoffs")
    op.drop_table("oauth_handoffs")
    op.drop_index("ix_oauth_identities_user_id", table_name="oauth_identities")
    op.drop_table("oauth_identities")
