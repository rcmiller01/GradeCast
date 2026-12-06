"""Collection job_id unique key + premium grade_source/grading_state values.

wo20260917A: finalize auto-save upserts Collection rows by job_id, and premium
grades write grade_source='ai_premium' / grading_state='premium'.
"""

import sqlalchemy as sa
from alembic import op

revision = "024_collection_premium"
down_revision = "023_human_link_truth"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("collections", sa.Column("job_id", sa.String(36)))
    op.create_index("ix_collections_job_id", "collections", ["job_id"], unique=True)
    op.drop_constraint("valid_grade_source", "collections")
    op.create_check_constraint(
        "valid_grade_source",
        "collections",
        "grade_source IN ('ai_fuzzy', 'ai_full', 'ai_premium', 'manual', 'certified')",
    )
    op.drop_constraint("valid_grading_state", "collections")
    op.create_check_constraint(
        "valid_grading_state",
        "collections",
        "grading_state IN ('fuzzy', 'full', 'premium', 'regraded')",
    )


def downgrade():
    op.drop_constraint("valid_grading_state", "collections")
    op.create_check_constraint(
        "valid_grading_state",
        "collections",
        "grading_state IN ('fuzzy', 'full', 'regraded')",
    )
    op.drop_constraint("valid_grade_source", "collections")
    op.create_check_constraint(
        "valid_grade_source",
        "collections",
        "grade_source IN ('ai_fuzzy', 'ai_full', 'manual', 'certified')",
    )
    op.drop_index("ix_collections_job_id", table_name="collections")
    op.drop_column("collections", "job_id")
