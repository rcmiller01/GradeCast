"""Retain precise human outlines beside compatible bounding rectangles."""
from alembic import op
import sqlalchemy as sa

revision = "022_audit_outlines"
down_revision = "021_audit_rejected_duplicate"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("audit_proposals", sa.Column("polygon", sa.JSON(), nullable=True))
    op.add_column("audit_proposals", sa.Column("original_polygon", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("audit_proposals", "original_polygon")
    op.drop_column("audit_proposals", "polygon")
