"""Grading on the account's own model key (alpha plan M2.10).

``provider_credentials`` gains what the live check found: ``state`` (valid, no_credit, limit_reached,
rate_limited, unreachable), ``checked_at`` and ``detail`` (the key's remaining limit, when it has one).
A key stored before this has no state and is treated as not yet checked.

``capture_jobs.model_usage``: what the job's model calls cost and which models and providers ran,
written when its result arrives. Shown to the job's owner; a figure is shown only for a job that ran on
the owner's own key.

Additive: four nullable columns, no backfill. The API runs pending migrations at startup.
"""

import sqlalchemy as sa
from alembic import op

revision = "037_own_key"
down_revision = "036_identity_correction"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("provider_credentials", sa.Column("state", sa.String(20), nullable=True))
    op.add_column("provider_credentials", sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("provider_credentials", sa.Column("detail", sa.JSON(), nullable=True))
    op.add_column("capture_jobs", sa.Column("model_usage", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("capture_jobs", "model_usage")
    op.drop_column("provider_credentials", "detail")
    op.drop_column("provider_credentials", "checked_at")
    op.drop_column("provider_credentials", "state")
