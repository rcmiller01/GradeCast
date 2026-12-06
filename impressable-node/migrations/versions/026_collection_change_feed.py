"""Collection change feed position (phone sync, phase 1).

Adds ``change_seq`` to ``collections`` and ``collection_events`` from one shared sequence,
assigned by a BEFORE INSERT OR UPDATE trigger so no write path can skip it (ORM, bulk
update, raw SQL, the premium finalize upsert, the nightly purge). The phone asks
``GET /api/collection/changes?cursor=N`` for everything after position N.

Deploy order: additive. Old application code keeps working because the trigger fills the
column on its inserts and updates; run this BEFORE starting the new application code.

Known limit: a sequence value is taken at write time, not commit time, so a long-running
writing transaction could commit a lower position after a client has moved past it. Writes
here are single short transactions; the client also does a periodic id/count reconciliation.
"""

import sqlalchemy as sa
from alembic import op

revision = "026_collection_change_feed"
down_revision = "025_collection_soft_delete"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("CREATE SEQUENCE collection_change_seq")
    op.add_column("collections", sa.Column("change_seq", sa.BigInteger()))
    op.add_column("collection_events", sa.Column("change_seq", sa.BigInteger()))

    # Number existing rows in a stable order so a first sync sees all of them.
    op.execute(
        """
        UPDATE collections c SET change_seq = n.seq
        FROM (SELECT id, nextval('collection_change_seq') AS seq
              FROM (SELECT id FROM collections ORDER BY created_at, id) o) n
        WHERE c.id = n.id
        """
    )
    op.execute(
        """
        UPDATE collection_events e SET change_seq = n.seq
        FROM (SELECT id, nextval('collection_change_seq') AS seq
              FROM (SELECT id FROM collection_events ORDER BY at, id) o) n
        WHERE e.id = n.id
        """
    )
    op.alter_column("collections", "change_seq", nullable=False)
    op.alter_column("collection_events", "change_seq", nullable=False)

    op.execute(
        """
        CREATE FUNCTION collection_set_change_seq() RETURNS trigger AS $$
        BEGIN
            NEW.change_seq := nextval('collection_change_seq');
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    for table in ("collections", "collection_events"):
        op.execute(
            f"""
            CREATE TRIGGER {table}_change_seq
            BEFORE INSERT OR UPDATE ON {table}
            FOR EACH ROW EXECUTE FUNCTION collection_set_change_seq()
            """
        )
    op.create_index("ix_collections_user_change_seq", "collections", ["user_id", "change_seq"])
    op.create_index(
        "ix_collection_events_user_change_seq", "collection_events", ["user_id", "change_seq"]
    )


def downgrade():
    op.drop_index("ix_collection_events_user_change_seq", table_name="collection_events")
    op.drop_index("ix_collections_user_change_seq", table_name="collections")
    op.execute("DROP TRIGGER collection_events_change_seq ON collection_events")
    op.execute("DROP TRIGGER collections_change_seq ON collections")
    op.execute("DROP FUNCTION collection_set_change_seq()")
    op.drop_column("collection_events", "change_seq")
    op.drop_column("collections", "change_seq")
    op.execute("DROP SEQUENCE collection_change_seq")
