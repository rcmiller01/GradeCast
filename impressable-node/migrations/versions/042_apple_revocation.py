"""Encrypted Apple credentials for account deletion and outstanding browser hand-offs."""
import sqlalchemy as sa
from alembic import op

revision = "042_apple_revocation"
down_revision = "041_google_handoff_hd"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("oauth_identities", sa.Column("apple_grants", sa.Text(), nullable=True))
    op.add_column("oauth_handoffs", sa.Column("apple_authorization", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("oauth_handoffs", "apple_authorization")
    op.drop_column("oauth_identities", "apple_grants")
