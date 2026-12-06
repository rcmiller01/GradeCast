"""The stop switch (alpha plan M1.8): one flip stops new grading jobs for testers, at once.

Robert, 10 Nov 2026: it stops testers only; the owner's own account keeps working. While it is on, an
ordinary account's submit, retry and retake are refused before anything is written, and the photos
stay saved. The state lives in the database, so it holds across restarts and needs no redeploy. An
operator flips it from the API or from the command line.
"""
import importlib.util
from pathlib import Path

import pytest

from app.models import db_models
from tests.test_accounts import join
from tests.test_two_account_isolation import changed, snapshot
from tests.two_account_world import build_world

CAPTURE = "/capture-submissions"


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    try:
        patch.setenv("APP_BASE_URL", "https://app.example.test")
        yield build_world(tmp_path_factory.mktemp("intake"), patch)
    finally:
        patch.undo()


@pytest.fixture(autouse=True)
def open_again(world):
    yield
    world.call(world.owner, "POST", "/admin/intake/resume")


def pause(world, reason="looking at the worker"):
    return world.call(world.owner, "POST", "/admin/intake/pause", json={"reason": reason})


def test_only_an_operator_can_see_or_flip_the_switch(world):
    for method, path in (("GET", "/admin/intake"), ("POST", "/admin/intake/pause"), ("POST", "/admin/intake/resume")):
        assert world.call(world.alice, method, path, json={"reason": "mine"}).status_code == 404
        assert world.call(None, method, path, json={"reason": "mine"}).status_code == 401
    assert world.ok(world.owner, "GET", "/admin/intake").json()["paused"] is False
    paused = pause(world, "spend is climbing")
    assert paused.status_code == 200
    state = world.ok(world.owner, "GET", "/admin/intake").json()
    assert (state["paused"], state["reason"], state["changed_by"]) == (True, "spend is climbing", world.owner.sub)
    assert state["changed_at"]
    assert world.call(world.owner, "POST", "/admin/intake/resume").json()["paused"] is False


def test_while_paused_a_testers_new_job_is_refused_and_nothing_is_written(world):
    alice = world.alice
    ready = world.book(alice, "paused-ready", "ready")
    failed = world.book(alice, "paused-failed", "failed")
    retaking = world.book(alice, "paused-retaking", "retaking")
    assert pause(world).status_code == 200
    before = snapshot(world, world.bob)
    attempts = {
        "submit": ("POST", f"{CAPTURE}/{ready.id}/complete", None),
        "retry": ("POST", f"{CAPTURE}/jobs/{failed.job}/retry", {}),
        "retake": ("POST", f"{CAPTURE}/{retaking.id}/retake-plan:complete",
                   {"plan_id": retaking.plan["plan_id"], "plan_hash": retaking.plan["plan_hash"]}),
    }
    for what, (method, path, body) in attempts.items():
        refused = world.call(alice, method, path, json=body)
        assert refused.status_code == 503, (what, refused.status_code, refused.text[:200])
        assert refused.json()["detail"]["code"] == "intake_paused", what
        assert "photos are saved" in refused.json()["detail"]["message"]
    assert changed(before, snapshot(world, world.bob)) == []            # no job, no manifest, no ledger row
    # Photos can still be uploaded and everything already there can still be read.
    assert world.call(alice, "GET", f"{CAPTURE}/{alice.graded.id}").status_code == 200
    draft = world.book(alice, "paused-draft", "draft")
    assert world.call(alice, "GET", f"{CAPTURE}/{draft.id}").status_code == 200

    assert world.call(world.owner, "POST", "/admin/intake/resume").status_code == 200
    for what, (method, path, body) in attempts.items():                # the same requests now go through
        assert world.call(alice, method, path, json=body).status_code == 200, what


def test_the_owner_keeps_working_while_testers_are_paused(world):
    assert pause(world).status_code == 200
    book = world.book(world.owner, "owner-while-paused", "ready")
    assert world.call(world.owner, "POST", f"{CAPTURE}/{book.id}/complete").status_code == 200
    with world.factory() as db:
        assert db.query(db_models.CaptureJob).filter_by(submission_id=book.id).one().billing_mode == "operator"


def test_a_tester_who_joins_while_paused_is_refused_too_and_the_pause_outlives_a_restart(world):
    assert pause(world, "backup failed twice").status_code == 200
    newcomer = join(world)
    book = world.book(newcomer, "newcomer-book", "ready")
    assert world.call(newcomer, "POST", f"{CAPTURE}/{book.id}/complete").status_code == 503
    from app.services import intake_switch

    with world.factory() as fresh:                                      # nothing is held in memory
        state = intake_switch.status(fresh)
        assert (state["paused"], state["reason"]) == (True, "backup failed twice")


def test_the_operator_command_line_flips_the_switch(world, capsys):
    spec = importlib.util.spec_from_file_location("intake_cli", Path(__file__).resolve().parents[1] / "scripts" / "intake.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    run = lambda *argv: (cli.main(list(argv)), capsys.readouterr().out)[1]

    assert "open" in run("status")
    assert "PAUSED" in run("pause", "--reason", "by hand")
    book = world.book(world.alice, "cli-paused", "ready")
    assert world.call(world.alice, "POST", f"{CAPTURE}/{book.id}/complete").status_code == 503
    out = run("status")
    assert "PAUSED" in out and "by hand" in out
    assert "open" in run("resume")
    assert world.call(world.alice, "POST", f"{CAPTURE}/{book.id}/complete").status_code == 200


def test_migration_033_goes_up_and_down(tmp_path):
    import os

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, inspect

    spec = importlib.util.spec_from_file_location(
        "m033", Path(__file__).resolve().parents[1] / "migrations" / "versions" / "033_service_switches.py")
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(os.getenv("MIGRATION_033_TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'm033.db'}")

    def apply(step):
        with engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                step()

    apply(migration.upgrade)
    for model in (db_models.ServiceSwitch, db_models.WatchAlert, db_models.BackupRun):
        assert {column["name"] for column in inspect(engine).get_columns(model.__tablename__)} == {
            column.name for column in model.__table__.columns}, model.__tablename__
    apply(migration.downgrade)
    assert not {"service_switches", "watch_alerts", "backup_runs"} & set(inspect(engine).get_table_names())
    engine.dispose()
