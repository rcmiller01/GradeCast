"""Market values from a licensed price source for collection comics (2026-11-14).

``market_value_matches``: which item of the source is each comic (the owner's pick, or the one sure
match), with the closest items of the last search. ``market_value_readings``: each fetch of a matched
item's grade ladder, append-only; the latest is the value, the rest a history for a chart.

The first source is PriceCharting, whose licence is internal use only and asks for its data to be
purged when the subscription ends: its rows never go onto ``collections`` and are removed by
``scripts/purge_market_values.py``. No foreign keys: rows leave with their account by ``user_id``.

Additive: two new tables. The API runs pending migrations at startup.
"""

import sqlalchemy as sa
from alembic import op

revision = "039_market_values"
down_revision = "038_problem_reports"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "market_value_matches",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("collection_id", sa.String(36), nullable=False),
        sa.Column("source", sa.String(30), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("query", sa.Text(), nullable=True),
        sa.Column("candidates", sa.JSON(), nullable=True),
        sa.Column("searched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("product_id", sa.String(40), nullable=True),
        sa.Column("product_name", sa.Text(), nullable=True),
        sa.Column("matched_by", sa.String(10), nullable=True),
        sa.Column("matched_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("user_id", "collection_id", "source", name="uq_market_value_matches_comic_source"),
    )
    op.create_index("ix_market_value_matches_user_id", "market_value_matches", ["user_id"])
    op.create_index("ix_market_value_matches_collection_id", "market_value_matches", ["collection_id"])
    op.create_table(
        "market_value_readings",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("collection_id", sa.String(36), nullable=False),
        sa.Column("source", sa.String(30), nullable=False),
        sa.Column("product_id", sa.String(40), nullable=False),
        sa.Column("prices", sa.JSON(), nullable=False),
        sa.Column("ungraded_cents", sa.Integer(), nullable=True),
        sa.Column("grade", sa.Numeric(3, 1), nullable=True),
        sa.Column("low_grade", sa.String(5), nullable=True),
        sa.Column("low_cents", sa.Integer(), nullable=True),
        sa.Column("high_grade", sa.String(5), nullable=True),
        sa.Column("high_cents", sa.Integer(), nullable=True),
        sa.Column("average_cents", sa.Integer(), nullable=True),
        sa.Column("floored", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_market_value_readings_user_id", "market_value_readings", ["user_id"])
    op.create_index("ix_market_value_readings_collection_id", "market_value_readings", ["collection_id"])
    op.create_index("ix_market_value_readings_fetched_at", "market_value_readings", ["fetched_at"])


def downgrade():
    op.drop_index("ix_market_value_readings_fetched_at", table_name="market_value_readings")
    op.drop_index("ix_market_value_readings_collection_id", table_name="market_value_readings")
    op.drop_index("ix_market_value_readings_user_id", table_name="market_value_readings")
    op.drop_table("market_value_readings")
    op.drop_index("ix_market_value_matches_collection_id", table_name="market_value_matches")
    op.drop_index("ix_market_value_matches_user_id", table_name="market_value_matches")
    op.drop_table("market_value_matches")
