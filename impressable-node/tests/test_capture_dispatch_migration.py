"""Synthetic migration checks; no configured database is contacted."""

import importlib.util
from io import StringIO
from pathlib import Path

import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory


ROOT = Path(__file__).resolve().parents[1]


def test_dispatch_migration_follows_existing_release_chain():
    config = Config()
    config.set_main_option("script_location", str(ROOT / "migrations"))
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_heads() == ["043_capture_replica_deletions"]
    revisions = list(scripts.walk_revisions(base="014_mobile_capture_intake", head="heads"))
    assert [revision.revision for revision in revisions] == [
        "043_capture_replica_deletions",
        "042_apple_revocation",
        "041_google_handoff_hd",
        "040_oauth_identities",
        "039_market_values",
        "038_problem_reports",
        "037_own_key",
        "036_identity_correction",
        "035_result_emails",
        "034_guided_audit",
        "033_service_switches",
        "032_allowance_memory",
        "031_account_consents",
        "030_accounts",
        "029_hosted_limits",
        "028_hosted_book_ledger",
        "027_collection_ops",
        "026_collection_change_feed",
        "025_collection_soft_delete",
        "024_collection_premium",
        "023_human_link_truth",
        "022_audit_outlines",
        "021_audit_rejected_duplicate",
        "020_physical_defect_link_graph",
        "019_capture_durable_execution",
        "018_capture_dispatch_outbox",
        "017_capture_identity_snapshot",
        "016_provider_credentials",
        "015_capture_audit_queue",
        "014_mobile_capture_intake",
    ]


def test_dispatch_migration_adds_fields_without_losing_existing_jobs():
    path = ROOT / "migrations" / "versions" / "018_capture_dispatch_outbox.py"
    spec = importlib.util.spec_from_file_location("capture_dispatch_migration_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE capture_jobs (id TEXT PRIMARY KEY, state TEXT)")
        connection.exec_driver_sql("INSERT INTO capture_jobs VALUES ('existing-job', 'queued')")
        with Operations.context(MigrationContext.configure(connection)):
            module.upgrade()
        row = connection.execute(sa.text(
            "SELECT id, state, dispatch_state, dispatch_attempt_count FROM capture_jobs"
        )).one()
        assert tuple(row) == ("existing-job", "queued", "pending", 0)
        assert "ix_capture_jobs_dispatch_state" in {
            index["name"] for index in sa.inspect(connection).get_indexes("capture_jobs")
        }
        with Operations.context(MigrationContext.configure(connection)):
            module.downgrade()
        assert connection.exec_driver_sql("SELECT id, state FROM capture_jobs").one() == (
            "existing-job", "queued",
        )


def test_durable_execution_migration_preserves_legacy_defaults():
    path = ROOT / "migrations" / "versions" / "019_capture_durable_execution.py"
    spec = importlib.util.spec_from_file_location("capture_durable_execution_migration_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE capture_jobs (id TEXT PRIMARY KEY, state TEXT)")
        connection.exec_driver_sql("INSERT INTO capture_jobs VALUES ('legacy-job', 'queued')")
        with Operations.context(MigrationContext.configure(connection)):
            module.upgrade()
        row = connection.execute(sa.text(
            "SELECT execution_protocol, execution_state, execution_generation, durable_result_state "
            "FROM capture_jobs WHERE id = 'legacy-job'"
        )).one()
        assert tuple(row) == ("legacy_v0", "legacy", 0, "absent")
        assert "ix_capture_jobs_execution_claim" in {
            index["name"] for index in sa.inspect(connection).get_indexes("capture_jobs")
        }
        with Operations.context(MigrationContext.configure(connection)):
            module.downgrade()


def test_physical_defect_link_migration_renders_additive_postgres_ddl():
    path = ROOT / "migrations" / "versions" / "020_physical_defect_link_graph.py"
    spec = importlib.util.spec_from_file_location("physical_defect_link_migration_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    output = StringIO()
    context = MigrationContext.configure(
        dialect_name="postgresql",
        opts={"as_sql": True, "output_buffer": output},
    )
    with Operations.context(context):
        module.upgrade()
    sql = output.getvalue()
    for table_name in (
        "physical_defect_instances",
        "physical_defect_observations",
        "physical_defect_link_events",
    ):
        assert f"CREATE TABLE {table_name}" in sql


def test_rejected_duplicate_migration_renders_additive_postgres_ddl():
    path = ROOT / "migrations" / "versions" / "021_audit_rejected_duplicate.py"
    spec = importlib.util.spec_from_file_location("audit_rejected_duplicate_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    output = StringIO()
    context = MigrationContext.configure(
        dialect_name="postgresql",
        opts={"as_sql": True, "output_buffer": output},
    )
    with Operations.context(context):
        module.upgrade()
    sql = output.getvalue()
    assert "ADD COLUMN rejection_reason VARCHAR(40)" in sql
    assert "ADD COLUMN duplicate_resolution VARCHAR(30)" in sql
    assert "ADD COLUMN canonical_duplicate_audit_session_id VARCHAR(512)" in sql
    assert "ADD COLUMN canonical_duplicate_proposal_id VARCHAR(100)" in sql
    assert "ADD CONSTRAINT valid_audit_proposal_duplicate_link CHECK" in sql
    assert "ADD CONSTRAINT valid_audit_proposal_rejection_status CHECK" in sql
