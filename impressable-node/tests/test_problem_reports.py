"""Report a problem (alpha plan M2.11).

"Feedback: 'report a problem' on each result carrying the job id, and one support address. Done when:
a report reaches you with enough to find the job."

A tester writes what went wrong about one of their own comics. The server keeps the report with the
comic, its latest job and what had become of that job, so nothing has to be copied by hand. It reaches
the owner three ways, each of which works without the others:

- a list only an operator can read (``GET /admin/problem-reports``), always;
- the watch's phone alert, which says how many are unread and nothing about whose they are;
- an email to the one support address (``SUPPORT_EMAIL``), when a real mail service is set up.

Synthetic data only: the real app in strict mode with two ordinary accounts and one operator.
"""
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest

from app.models import db_models
from tests.two_account_world import _account, build_world

SUPPORT = "help@gradecast.example"
HEALTHY = {"redis_ok": True, "worker_silent_seconds": 4.0, "queued_jobs": 0, "oldest_queued_minutes": None,
           "hosted_jobs_today": 1, "daily_job_cap": 10, "dead_letter_jobs_24h": 0, "intake_paused": False,
           "disks": [{"path": "/data", "free_gb": 400.0, "free_percent": 62.0}],
           "backup": {"configured": True, "age_hours": 9.0, "last_ok": True, "consecutive_failures": 0}}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    try:
        patch.setenv("APP_BASE_URL", "https://app.example.test")
        yield build_world(tmp_path_factory.mktemp("reports"), patch)
    finally:
        patch.undo()


@pytest.fixture(autouse=True)
def clean(world, monkeypatch):
    """Every test starts with no reports, no support address and no mail service."""
    for name in ("SUPPORT_EMAIL", "EMAIL_BACKEND", "PROBLEM_REPORTS_PER_DAY"):
        monkeypatch.delenv(name, raising=False)
    with world.factory() as db:
        db.query(db_models.ProblemReport).delete()
        db.commit()
    world.outbox.clear()


def send(world, who, submission_id, **body):
    payload = {"category": "grade", "message": "The grade looks far too low.", "client_report_id": uuid4().hex, **body}
    return world.call(who, "POST", f"/capture-submissions/{submission_id}/problem-report", json=payload)


def kept(world):
    with world.factory() as db:
        return db.query(db_models.ProblemReport).order_by(db_models.ProblemReport.created_at, db_models.ProblemReport.id).all()


def code(response):
    return response.json()["detail"]["code"]


# --- what a tester sends, and what is kept ---------------------------------------------------------

def test_a_report_is_kept_with_the_comic_its_job_and_what_became_of_the_job(world):
    alice = world.alice
    sent = send(world, alice, alice.failed.id, category="stuck", message="  It says it failed. I did nothing wrong.  ", page_state="failed")
    assert sent.status_code == 201, sent.text[:300]
    answer = sent.json()
    assert set(answer) == {"reference", "received_at", "support_email"}
    assert answer["reference"].startswith("PR-") and len(answer["reference"]) == 11
    assert answer["support_email"] is None                     # no support address is set
    assert sent.headers["cache-control"] == "no-store"
    [row] = kept(world)
    assert (row.user_id, row.submission_id, row.job_id) == (alice.sub, alice.failed.id, alice.failed.job)
    assert (row.category, row.message, row.page_state) == ("stuck", "It says it failed. I did nothing wrong.", "failed")
    assert (row.job_state, row.failure_code) == ("failed", "pipeline_error")      # read from the job, not sent by the page
    assert row.reference == answer["reference"] and row.read_at is None and row.emailed_at is None


def test_the_job_is_the_comics_latest_one_and_a_comic_with_no_job_can_still_be_reported(world):
    alice = world.alice
    assert send(world, alice, alice.graded.id).status_code == 201
    assert send(world, alice, alice.draft.id, category="other", message="I cannot add the back cover.").status_code == 201
    graded, draft = kept(world)
    assert (graded.job_id, graded.job_state, graded.failure_code) == (alice.graded.job, "complete", None)
    assert (draft.job_id, draft.job_state, draft.failure_code) == (None, None, None)


def test_only_the_comics_owner_can_report_it(world):
    assert send(world, world.bob, world.alice.graded.id).status_code == 404      # the same answer as a comic that does not exist
    assert send(world, world.alice, str(uuid4())).status_code == 404
    assert send(world, None, world.alice.graded.id).status_code == 401
    assert kept(world) == []


@pytest.mark.parametrize("body, expected", [
    ({"message": "   "}, "message_required"),
    ({"message": "x" * 2001}, "message_too_long"),
    ({"category": "refund"}, "category_unknown"),
])
def test_a_report_that_cannot_be_used_is_refused_with_a_sentence(world, body, expected):
    refused = send(world, world.alice, world.alice.graded.id, **body)
    assert refused.status_code == 422 and code(refused) == expected
    assert len(refused.json()["detail"]["message"]) > 20
    assert kept(world) == []


def test_what_the_page_claims_about_itself_is_kept_only_when_it_is_a_known_state(world):
    assert send(world, world.alice, world.alice.graded.id, page_state="<script>").status_code == 201
    assert kept(world)[0].page_state is None


def test_a_report_sent_twice_is_kept_once(world):
    again = {"client_report_id": "retry-" + uuid4().hex}
    first = send(world, world.alice, world.alice.graded.id, **again)
    second = send(world, world.alice, world.alice.graded.id, **again)                # the page tried again after a lost answer
    assert (first.status_code, second.status_code) == (201, 201)
    assert first.json()["reference"] == second.json()["reference"]
    assert len(kept(world)) == 1
    assert send(world, world.bob, world.bob.graded.id, **again).status_code == 201   # the id is the account's own
    assert len(kept(world)) == 2


def test_one_account_cannot_flood_the_list(world, monkeypatch):
    monkeypatch.setenv("PROBLEM_REPORTS_PER_DAY", "2")
    alice = world.alice
    assert [send(world, alice, alice.graded.id).status_code for _ in range(2)] == [201, 201]
    refused = send(world, alice, alice.graded.id)
    assert refused.status_code == 429 and code(refused) == "too_many_reports"
    assert "24 hours" in refused.json()["detail"]["message"]
    assert send(world, world.bob, world.bob.graded.id).status_code == 201           # another account is not held back
    with world.factory() as db:                                                      # yesterday's reports do not count
        old = db.query(db_models.ProblemReport).filter_by(user_id=alice.sub).first()
        old.created_at = datetime.now(timezone.utc) - timedelta(hours=25)
        db.commit()
    assert send(world, alice, alice.graded.id).status_code == 201


# --- how it reaches the owner ----------------------------------------------------------------------

def test_an_operator_reads_the_reports_with_enough_to_find_the_job_and_marks_them_read(world):
    alice, bob = world.alice, world.bob
    first = send(world, alice, alice.failed.id, category="stuck", message="It failed.", page_state="failed").json()
    second = send(world, bob, bob.graded.id, category="grade", message="Too low.").json()
    assert world.call(alice, "GET", "/admin/problem-reports").status_code == 404     # not an ordinary account's to read
    seen = world.ok(world.owner, "GET", "/admin/problem-reports").json()
    assert seen["unread"] == 2
    assert [row["reference"] for row in seen["reports"]] == [second["reference"], first["reference"]]      # newest first
    row = seen["reports"][1]
    assert {name: row[name] for name in ("account_email", "user_id", "submission_id", "job_id", "job_state", "failure_code",
                                         "page_state", "category", "message")} == {
        "account_email": alice.email, "user_id": alice.sub, "submission_id": alice.failed.id, "job_id": alice.failed.job,
        "job_state": "failed", "failure_code": "pipeline_error", "page_state": "failed", "category": "stuck", "message": "It failed."}
    assert row["category_label"] and row["created_at"] and row["read_at"] is None
    assert "comic" in row

    assert world.call(alice, "POST", f"/admin/problem-reports/{row['id']}/read").status_code == 404
    assert world.ok(world.owner, "POST", f"/admin/problem-reports/{row['id']}/read").json()["read_at"]
    unread = world.ok(world.owner, "GET", "/admin/problem-reports").json()
    assert unread["unread"] == 1 and [item["reference"] for item in unread["reports"]] == [second["reference"]]
    everything = world.ok(world.owner, "GET", "/admin/problem-reports", params={"state": "all"}).json()
    assert len(everything["reports"]) == 2 and everything["unread"] == 1
    assert world.call(world.owner, "POST", f"/admin/problem-reports/{uuid4()}/read").status_code == 404


def test_the_watch_says_how_many_are_unread_and_nothing_about_whose(world):
    from app.services import alpha_watch, problem_reports

    assert [finding.key for finding in alpha_watch.findings({**HEALTHY, "problem_reports": {"unread": 0, "oldest_hours": None}})] == []
    send(world, world.alice, world.alice.graded.id, message="SECRET-TEXT about my comic")
    send(world, world.bob, world.bob.graded.id)
    with world.factory() as db:
        reading = problem_reports.watch_reading(db, datetime.now(timezone.utc) + timedelta(hours=3))
    assert reading["unread"] == 2 and 2.9 < reading["oldest_hours"] < 3.2
    [finding] = alpha_watch.findings({**HEALTHY, "problem_reports": reading})
    assert finding.key == "problem_reports_unread" and "2" in finding.detail
    said = finding.title + finding.detail                        # it goes to a phone through a public service
    assert "SECRET-TEXT" not in said and world.alice.email not in said and world.alice.sub not in said
    with world.factory() as db:
        assert "problem_reports" in alpha_watch.readings(db)


def test_a_report_is_emailed_to_the_support_address_when_a_mail_service_is_set_up(world, monkeypatch):
    monkeypatch.setenv("SUPPORT_EMAIL", SUPPORT)
    monkeypatch.setenv("EMAIL_BACKEND", "smtp")
    alice = world.alice
    answer = send(world, alice, alice.failed.id, category="stuck", message="It <b>failed</b> & I am stuck.").json()
    assert answer["support_email"] == SUPPORT
    [mail] = world.outbox
    assert mail.to == SUPPORT
    assert answer["reference"] in mail.subject and "failed" not in mail.subject     # the tester's words are not in the subject
    for needed in (answer["reference"], alice.failed.job, alice.failed.id, alice.email, "pipeline_error"):
        assert needed in mail.html and needed in mail.text
    assert "It &lt;b&gt;failed&lt;/b&gt; &amp; I am stuck." in mail.html and "<b>failed</b>" not in mail.html
    assert "It <b>failed</b> & I am stuck." in mail.text
    assert kept(world)[0].emailed_at is not None


def test_with_no_mail_service_or_no_address_the_report_is_kept_and_nothing_is_sent(world, monkeypatch):
    monkeypatch.setenv("SUPPORT_EMAIL", SUPPORT)                 # an address, but mail only goes to the log
    assert send(world, world.alice, world.alice.graded.id).status_code == 201
    monkeypatch.delenv("SUPPORT_EMAIL")
    monkeypatch.setenv("EMAIL_BACKEND", "smtp")                  # a mail service, but nowhere to send
    assert send(world, world.alice, world.alice.graded.id).status_code == 201
    assert world.outbox == [] and [row.emailed_at for row in kept(world)] == [None, None]


@pytest.mark.parametrize("outcome", ["refused", "raises"])
def test_a_mail_service_that_fails_does_not_lose_the_report(world, monkeypatch, outcome):
    from app.services import email_service

    async def broken(*_args, **_kwargs):
        if outcome == "raises":
            raise RuntimeError("mail server said no to help@gradecast.example")
        return False

    monkeypatch.setenv("SUPPORT_EMAIL", SUPPORT)
    monkeypatch.setenv("EMAIL_BACKEND", "smtp")
    monkeypatch.setattr(email_service, "send_email", broken)
    assert send(world, world.alice, world.alice.graded.id).status_code == 201
    [row] = kept(world)
    assert row.emailed_at is None and row.read_at is None        # still in the operator's list and the watch's count


@pytest.mark.parametrize("value, shown", [(SUPPORT, SUPPORT), ("  " + SUPPORT + " ", SUPPORT), ("", None), ("not an address", None)])
def test_the_one_support_address_is_told_to_signed_in_accounts(world, monkeypatch, value, shown):
    monkeypatch.setenv("SUPPORT_EMAIL", value)
    answer = world.ok(world.alice, "GET", "/account-settings/capabilities").json()
    assert answer == {"dealer_import": False, "support_email": shown}


@pytest.mark.parametrize("value, shown", [(SUPPORT, SUPPORT), ("", None)])
def test_the_support_address_is_told_before_sign_in_too(world, monkeypatch, value, shown):
    """Robert, 12 Nov (end of M2): someone who cannot sign in can still find where to write."""
    monkeypatch.setenv("SUPPORT_EMAIL", value)
    answer = world.client.get("/api/auth/status")
    assert answer.status_code == 200 and answer.json()["support_email"] == shown


# --- the rest of the system ------------------------------------------------------------------------

def test_reports_go_when_their_account_is_deleted(world):
    from app.services import accounts

    carol = _account(world, "carol-" + uuid4().hex[:6])
    draft = world.book(carol, "carol-draft", "draft")
    assert send(world, carol, draft.id).status_code == 201
    assert send(world, world.alice, world.alice.graded.id).status_code == 201
    with world.factory() as db:
        accounts.delete_account(db, world.store, carol.sub)
        db.commit()
    assert [row.user_id for row in kept(world)] == [world.alice.sub]


def test_the_routes_are_classed_for_the_right_people():
    from app.core import route_policy

    assert route_policy.classify("POST", "/capture-submissions/{submission_id}/problem-report") == "user"
    assert route_policy.classify("GET", "/admin/problem-reports") == "operator"
    assert route_policy.classify("POST", "/admin/problem-reports/{report_id}/read") == "operator"


def test_the_migration_makes_the_table_the_code_expects(tmp_path):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, inspect

    path = Path(__file__).resolve().parents[1] / "migrations/versions/038_problem_reports.py"
    spec = importlib.util.spec_from_file_location("problem_reports_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert (migration.revision, migration.down_revision) == ("038_problem_reports", "037_own_key")
    engine = create_engine(f"sqlite:///{tmp_path / 'migration.sqlite'}")
    with engine.begin() as connection:
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        assert {column["name"] for column in inspect(connection).get_columns("problem_reports")} == set(
            db_models.ProblemReport.__table__.columns.keys())
        unique = {tuple(item["column_names"]) for item in inspect(connection).get_unique_constraints("problem_reports")}
        assert ("user_id", "client_report_id") in unique and ("reference",) in unique
        migration.downgrade()
        assert inspect(connection).get_table_names() == []
