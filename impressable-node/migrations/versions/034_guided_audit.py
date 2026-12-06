"""What a box says in the guided audit (alpha plan M2.2).

``audit_proposals.defect_count``: how many defects of the box's size it holds; empty means one.
``audit_proposals.attachment_state``: for a detached cover, ``one_staple``, ``detached`` or
``detached_split``.

Additive: two nullable columns, no backfill. The API runs pending migrations at startup.
"""

import sqlalchemy as sa
from alembic import op

revision = "034_guided_audit"
down_revision = "033_service_switches"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("audit_proposals", sa.Column("defect_count", sa.Integer(), nullable=True))
    op.add_column("audit_proposals", sa.Column("attachment_state", sa.String(30), nullable=True))


def downgrade():
    op.drop_column("audit_proposals", "attachment_state")
    op.drop_column("audit_proposals", "defect_count")
