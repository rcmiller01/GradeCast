"""RL group metadata and collection state alignment

Revision ID: 006_rl_group_state
Revises: 005_cover_refs
Create Date: 2026-06-04

Adds training-batch metadata to audit tables and aligns the collection state
constraint with the product enum value ``disposed``.
"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "006_rl_group_state"
down_revision: Union[str, None] = "005_cover_refs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add RL group columns and normalize collection state spelling."""

    op.execute("UPDATE collections SET state = 'disposed' WHERE state = 'disposition'")
    op.execute("ALTER TABLE collections DROP CONSTRAINT IF EXISTS valid_state")
    op.execute(
        "ALTER TABLE collections ADD CONSTRAINT valid_state "
        "CHECK (state IN ('owned', 'wishlist', 'disposed'))"
    )

    for table_name in ("audit_sessions", "audit_events"):
        op.execute(f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS rl_group_id VARCHAR(100)")
        op.execute(f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS rl_group_index INTEGER")
        op.execute(f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS rl_group_size INTEGER")
        op.execute(
            f"CREATE INDEX IF NOT EXISTS ix_{table_name}_rl_group_id "
            f"ON {table_name} (rl_group_id)"
        )
        op.execute(
            f"CREATE INDEX IF NOT EXISTS ix_{table_name}_rl_group_index "
            f"ON {table_name} (rl_group_index)"
        )


def downgrade() -> None:
    """Remove RL group columns and restore the previous state constraint."""

    for table_name in ("audit_events", "audit_sessions"):
        op.execute(f"DROP INDEX IF EXISTS ix_{table_name}_rl_group_index")
        op.execute(f"DROP INDEX IF EXISTS ix_{table_name}_rl_group_id")
        op.execute(f"ALTER TABLE {table_name} DROP COLUMN IF EXISTS rl_group_size")
        op.execute(f"ALTER TABLE {table_name} DROP COLUMN IF EXISTS rl_group_index")
        op.execute(f"ALTER TABLE {table_name} DROP COLUMN IF EXISTS rl_group_id")

    op.execute("UPDATE collections SET state = 'disposition' WHERE state = 'disposed'")
    op.execute("ALTER TABLE collections DROP CONSTRAINT IF EXISTS valid_state")
    op.execute(
        "ALTER TABLE collections ADD CONSTRAINT valid_state "
        "CHECK (state IN ('owned', 'wishlist', 'disposition'))"
    )
