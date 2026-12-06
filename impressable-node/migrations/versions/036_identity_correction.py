"""What comic it is, as its owner corrected it (alpha plan M2.7).

``capture_submissions.identity_correction``: the owner's own title, issue, publisher, year and
catalogue number for a captured comic, with a ledger of every change. It sits beside
``identity_snapshot`` (what the worker read from the cover), which is never changed by a correction.

Additive: one nullable column, no backfill. The API runs pending migrations at startup.
"""

import sqlalchemy as sa
from alembic import op

revision = "036_identity_correction"
down_revision = "035_result_emails"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("capture_submissions", sa.Column("identity_correction", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("capture_submissions", "identity_correction")
