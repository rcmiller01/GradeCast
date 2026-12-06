"""Queue-readable capture identity snapshot.

Revision ID: 017_capture_identity_snapshot
Revises: 016_provider_credentials
"""

from alembic import op
import sqlalchemy as sa


revision = "017_capture_identity_snapshot"
down_revision = "016_provider_credentials"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("capture_submissions", sa.Column("identity_snapshot", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("capture_submissions", "identity_snapshot")
