"""Keep signed Google hosted-domain evidence through browser hand-off redemption."""
import sqlalchemy as sa
from alembic import op

revision = "041_google_handoff_hd"
down_revision = "040_oauth_identities"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("oauth_handoffs", sa.Column(
        "google_hosted_domain_present", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column("oauth_handoffs", "google_hosted_domain_present")
