"""Encrypted account-owned provider keys. Does not enable BYOK inference."""
from alembic import op
import sqlalchemy as sa

revision = "016_provider_credentials"
down_revision = "015_capture_audit_queue"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("provider_credentials",
        sa.Column("user_id", sa.String(100), primary_key=True),
        sa.Column("provider", sa.String(30), primary_key=True),
        sa.Column("ciphertext", sa.Text(), nullable=False),
        sa.Column("suffix", sa.String(4), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False))


def downgrade():
    op.drop_table("provider_credentials")
