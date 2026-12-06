"""Opt-in immutable human-link truth; never enroll or rewrite existing data."""

from alembic import op
import sqlalchemy as sa

revision = "023_human_link_truth"
down_revision = "022_audit_outlines"
branch_labels = None
depends_on = None

IMMUTABLE = ("human_link_bindings", "human_link_snapshots", "human_link_receipts", "human_link_events", "human_link_enrollments")


def upgrade():
    op.create_table("human_link_copies",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("head_sha256", sa.String(64), nullable=False),
        sa.Column("enrollment_id", sa.String(64)), sa.Column("enrollment_role", sa.String(30)))
    op.create_index("ix_human_link_copies_user_id", "human_link_copies", ["user_id"])
    op.create_table("human_link_bindings",
        sa.Column("submission_id", sa.String(36), sa.ForeignKey("capture_submissions.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("physical_copy_id", sa.String(36), sa.ForeignKey("human_link_copies.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("identity_snapshot_sha256", sa.String(64), nullable=False))
    op.create_table("human_link_snapshots",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("physical_copy_id", sa.String(36), sa.ForeignKey("human_link_copies.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("submission_id", sa.String(36), sa.ForeignKey("capture_submissions.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False))
    op.create_table("human_link_receipts",
        sa.Column("id", sa.String(64), primary_key=True), sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("asset_id", sa.String(36), sa.ForeignKey("capture_assets.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("document_sha256", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False), sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_human_link_receipts_asset_id", "human_link_receipts", ["asset_id"])
    op.create_table("human_link_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("physical_copy_id", sa.String(36), sa.ForeignKey("human_link_copies.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("user_id", sa.String(100), nullable=False), sa.Column("client_event_id", sa.String(100), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False), sa.Column("event_type", sa.String(40), nullable=False),
        sa.Column("request_sha256", sa.String(64), nullable=False), sa.Column("previous_sha256", sa.String(64), nullable=False),
        sa.Column("event_sha256", sa.String(64), nullable=False), sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("physical_copy_id", "sequence", name="uq_human_link_copy_sequence"),
        sa.UniqueConstraint("user_id", "client_event_id", name="uq_human_link_owner_command"))
    op.create_table("human_link_enrollments",
        sa.Column("id", sa.String(64), primary_key=True), sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("client_event_id", sa.String(100), nullable=False), sa.Column("request_sha256", sa.String(64), nullable=False),
        sa.Column("manifest", sa.JSON(), nullable=False), sa.Column("private_members", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "client_event_id", name="uq_human_link_enrollment_command"))
    for table in ("human_link_bindings", "human_link_snapshots"):
        op.create_index(f"ix_{table}_physical_copy_id", table, ["physical_copy_id"])
    dialect = op.get_bind().dialect.name
    if dialect == "postgresql":
        op.execute("""CREATE FUNCTION human_link_reject_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'human-link evidence is append-only'; END; $$""")
        for table in IMMUTABLE:
            op.execute(f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION human_link_reject_mutation()")
        op.execute("""CREATE FUNCTION human_link_guard_copy() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
              IF NEW.id IS DISTINCT FROM OLD.id OR NEW.user_id IS DISTINCT FROM OLD.user_id OR
                (OLD.enrollment_id IS NOT NULL AND
                  (NEW.enrollment_id IS DISTINCT FROM OLD.enrollment_id OR
                   NEW.enrollment_role IS DISTINCT FROM OLD.enrollment_role)) THEN
                RAISE EXCEPTION 'human-link copy ownership and enrollment are immutable';
              END IF;
              RETURN NEW;
            END; $$""")
        op.execute("CREATE TRIGGER human_link_copy_immutable BEFORE UPDATE ON human_link_copies FOR EACH ROW EXECUTE FUNCTION human_link_guard_copy()")
    elif dialect == "sqlite":
        for table in IMMUTABLE:
            for operation in ("UPDATE", "DELETE"):
                op.execute(f"CREATE TRIGGER {table}_no_{operation.lower()} BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT, 'human-link evidence is append-only'); END")
        op.execute("""CREATE TRIGGER human_link_copy_immutable BEFORE UPDATE ON human_link_copies
            WHEN NEW.id IS NOT OLD.id OR NEW.user_id IS NOT OLD.user_id OR
              (OLD.enrollment_id IS NOT NULL AND
                (NEW.enrollment_id IS NOT OLD.enrollment_id OR NEW.enrollment_role IS NOT OLD.enrollment_role))
            BEGIN SELECT RAISE(ABORT, 'human-link copy ownership and enrollment are immutable'); END""")
    else:
        raise RuntimeError("human-link immutability supports PostgreSQL and isolated SQLite tests only")


def downgrade():
    for table in reversed(IMMUTABLE):
        op.drop_table(table)
    op.drop_table("human_link_copies")
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION human_link_reject_mutation()")
        op.execute("DROP FUNCTION human_link_guard_copy()")
