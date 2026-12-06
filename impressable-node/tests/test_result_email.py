"""An email when an uploaded comic is ready for its owner (alpha plan M2.3).

"'Your grade is ready' by email. Done when: an email arrives with a link that opens the result."

A grade is locked from the tester's own audit (M2.1), so what is ready when the worker finishes is
the comic, waiting for that audit. The email says so and links to the result page, which follows the
book from there. A book that could not be graded gets an email too: the tester left and would
otherwise wait for nothing.

- The emails are sent by their own small process (``scripts/result_mailer.py``), which reads finished
  jobs and never touches the code that takes in a worker's result.
- One email per job at most. A send that fails is tried three times and then given up; the watch
  says so.
- No email to a tester who is still there: nothing goes out for two minutes, and none at all once the
  tester has started the audit or tried the book again.
- An account can turn the emails off, and a server that has no mail service says so.
"""
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest

from app.models import db_models
from tests.two_account_world import build_world

ORIGIN = "https://app.example.test"


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    try:
        patch.setenv("APP_BASE_URL", ORIGIN)
        yield build_world(tmp_path_factory.mktemp("result-email"), patch)
    finally:
        patch.undo()


def mailer():
    from app.services import result_email

    return result_email


def later(minutes=5.0):
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)


def run(world, minutes=5.0, **kwargs):
    return mailer().run_once(world.factory, now=later(minutes), **kwargs)


def mails(world, book):
    return [mail for mail in world.outbox if f"/results/{book.id}" in mail.html]


def row(world, book):
    with world.factory() as db:
        return db.query(db_models.CaptureResultEmail).filter_by(job_id=book.job).first()


def graded(world, who, name):
    return world.book(who, f"{name}-{uuid4().hex[:6]}", "graded")


def failed(world, who, name):
    return world.book(who, f"{name}-{uuid4().hex[:6]}", "failed")


# --- the email ------------------------------------------------------------------------------------

def test_a_finished_comic_gets_one_email_with_a_link_that_opens_its_result(world):
    book = graded(world, world.alice, "ready")
    run(world)
    [mail] = mails(world, book)
    assert mail.to == world.alice.email
    assert mail.subject == "Your comic is ready to check"
    assert f'href="{ORIGIN}/results/{book.id}"' in mail.html
    assert f"{ORIGIN}/results/{book.id}" in mail.text                  # a plain-text part, for mail apps that show it
    assert f"{ORIGIN}/settings" in mail.html                           # where to turn these emails off
    assert "8.5" not in mail.html and "9.0" not in mail.html           # the worker's grade is a proposal: never mailed
    assert "$" not in mail.html
    sent = row(world, book)
    assert (sent.kind, sent.state, sent.attempts) == ("ready", "sent", 1) and sent.sent_at is not None
    assert sent.user_id == world.alice.sub and sent.submission_id == book.id

    run(world), run(world, minutes=60)
    assert len(mails(world, book)) == 1                                # once


def test_a_comic_that_could_not_be_graded_gets_an_email_too(world):
    book = failed(world, world.alice, "failed")
    run(world)
    [mail] = mails(world, book)
    assert mail.subject == "Your comic could not be graded"
    assert f'href="{ORIGIN}/results/{book.id}"' in mail.html
    assert "model timed out" not in mail.html                          # what went wrong is on the page, not in the mail
    assert row(world, book).kind == "failed"


def test_the_email_names_the_comic_when_it_is_known_and_what_the_cover_said_cannot_inject_markup(world):
    book = graded(world, world.alice, "named")
    with world.factory() as db:
        submission = db.get(db_models.CaptureSubmission, book.id)
        submission.identity_snapshot = {"identity": {"series_name": 'Tales <b>of</b> "Suspense"', "issue_number": "39"}}
        db.commit()
    run(world)
    [mail] = mails(world, book)
    assert "Tales &lt;b&gt;of&lt;/b&gt; &quot;Suspense&quot; #39" in mail.html
    assert "<b>of</b>" not in mail.html
    assert 'Tales <b>of</b> "Suspense" #39' in mail.text


# --- when no email goes out -----------------------------------------------------------------------

def test_nothing_is_sent_while_the_tester_may_still_be_at_the_page(world):
    book = graded(world, world.alice, "watching")
    mailer().run_once(world.factory, now=later(minutes=1))
    assert mails(world, book) == [] and row(world, book) is None       # not decided yet
    mailer().run_once(world.factory, now=later(minutes=3))
    assert len(mails(world, book)) == 1


def test_a_tester_who_has_started_the_audit_gets_no_email(world):
    book = graded(world, world.alice, "started")
    world.ok(world.alice, "PUT", f"/capture-submissions/{book.id}/review", json=world.review_body(world.alice, book.id))
    run(world)
    assert mails(world, book) == []
    assert (row(world, book).state, row(world, book).reason) == ("skipped", "audit_started")
    run(world, minutes=30)
    assert mails(world, book) == []


def test_a_failed_comic_that_was_tried_again_gets_no_failure_email(world):
    book = failed(world, world.alice, "retried")
    with world.factory() as db:
        old = db.get(db_models.CaptureJob, book.job)
        db.add(db_models.CaptureJob(submission_id=book.id, user_id=old.user_id, state="queued",
                                    manifest_object_key=old.manifest_object_key,
                                    created_at=datetime.now(timezone.utc) + timedelta(seconds=30)))
        db.commit()
    run(world)
    assert mails(world, book) == []
    assert (row(world, book).state, row(world, book).reason) == ("skipped", "superseded")


def test_a_comic_finished_before_the_emails_were_switched_on_is_never_mailed(world):
    book = graded(world, world.alice, "old")
    with world.factory() as db:
        db.get(db_models.CaptureJob, book.job).completed_at = datetime.now(timezone.utc) - timedelta(days=3)
        db.commit()
    run(world)
    assert mails(world, book) == [] and row(world, book) is None


@pytest.mark.parametrize("change, reason", [
    ({"enabled": False}, "account_off"),
    ({"email_verified": False}, "address_unconfirmed"),
])
def test_an_account_that_is_switched_off_or_never_confirmed_its_address_gets_none(world, change, reason):
    book = graded(world, world.bob, reason)
    with world.factory() as db:
        user = db.get(db_models.User, world.bob.db_id)
        before = {key: getattr(user, key) for key in change}
        for key, value in change.items():
            setattr(user, key, value)
        db.commit()
    try:
        run(world)
    finally:
        with world.factory() as db:
            user = db.get(db_models.User, world.bob.db_id)
            for key, value in before.items():
                setattr(user, key, value)
            db.commit()
    assert mails(world, book) == []
    assert (row(world, book).state, row(world, book).reason) == ("skipped", reason)


# --- the account's own switch ---------------------------------------------------------------------

def test_an_account_can_turn_the_emails_off_and_on_again(world, monkeypatch):
    monkeypatch.setenv("RESULT_EMAIL_ENABLED", "true")
    monkeypatch.setenv("EMAIL_BACKEND", "smtp")
    monkeypatch.setenv("EMAIL_FROM_ADDRESS", "hello@example.test")
    path = "/account-settings/result-email"
    assert world.ok(world.bob, "GET", path).json() == {"enabled": True, "available": True}     # on unless turned off
    assert world.call(None, "GET", path).status_code == 401
    assert world.call(world.bob, "PUT", path, json={"enabled": "no"}).status_code == 422
    assert world.ok(world.bob, "PUT", path, json={"enabled": False}).json() == {"enabled": False, "available": True}
    assert world.ok(world.alice, "GET", path).json()["enabled"] is True                         # only the caller's

    quiet = graded(world, world.bob, "quiet")
    run(world)
    assert mails(world, quiet) == []
    assert (row(world, quiet).state, row(world, quiet).reason) == ("skipped", "opted_out")

    assert world.ok(world.bob, "PUT", path, json={"enabled": True}).json()["enabled"] is True
    again = graded(world, world.bob, "again")
    run(world)
    assert len(mails(world, again)) == 1
    assert mails(world, quiet) == []                                   # the one that was skipped stays skipped


def test_the_result_page_is_told_whether_an_email_will_follow(world, monkeypatch):
    waiting = world.book(world.alice, f"waiting-{uuid4().hex[:6]}", "ready")
    world.submit(world.alice, waiting.id)
    path = f"/capture-submissions/{waiting.id}/result"
    assert world.ok(world.alice, "GET", path).json()["email_when_ready"] is False               # emails are off on this server
    monkeypatch.setenv("RESULT_EMAIL_ENABLED", "true")
    monkeypatch.setenv("EMAIL_BACKEND", "smtp")
    monkeypatch.setenv("EMAIL_FROM_ADDRESS", "hello@example.test")
    answer = world.ok(world.alice, "GET", path).json()
    assert answer["state"] == "processing" and answer["email_when_ready"] is True
    world.ok(world.alice, "PUT", "/account-settings/result-email", json={"enabled": False})
    assert world.ok(world.alice, "GET", path).json()["email_when_ready"] is False
    world.ok(world.alice, "PUT", "/account-settings/result-email", json={"enabled": True})


# --- sends that fail ------------------------------------------------------------------------------

def test_a_send_that_fails_is_tried_three_times_and_then_given_up(world, monkeypatch):
    from app.services import email_service

    book = graded(world, world.alice, "bounces")
    tries = []

    async def refuse(to_email, subject, html_body, text_body=None):
        tries.append(to_email)
        if len(tries) == 2:
            raise OSError("connection refused")                        # a send that raises counts the same
        return False

    monkeypatch.setattr(email_service, "send_email", refuse)
    run(world, minutes=5)
    assert len(tries) == 1 and (row(world, book).state, row(world, book).attempts) == ("failed", 1)
    run(world, minutes=5.5)
    assert len(tries) == 1                                             # not at once: the mail service gets a pause
    run(world, minutes=9)
    assert len(tries) == 2 and row(world, book).attempts == 2
    assert row(world, book).reason == "OSError"                        # the kind of error, never the address
    run(world, minutes=12)
    assert len(tries) == 2                                             # a longer pause before the last try
    run(world, minutes=25)
    assert len(tries) == 3 and (row(world, book).state, row(world, book).attempts) == ("failed", 3)
    monkeypatch.undo()
    run(world, minutes=120)
    assert mails(world, book) == []                                    # given up; the watch reports it


def test_a_send_cut_off_part_way_is_picked_up_again(world):
    book = graded(world, world.alice, "cut-off")
    with world.factory() as db:
        job = db.get(db_models.CaptureJob, book.job)
        stale = datetime.now(timezone.utc) - timedelta(minutes=20)
        db.add(db_models.CaptureResultEmail(job_id=job.id, submission_id=book.id, user_id=job.user_id, kind="ready",
                                            state="sending", attempts=1, created_at=stale, updated_at=stale))
        db.commit()
    run(world)
    assert len(mails(world, book)) == 1
    assert (row(world, book).state, row(world, book).attempts) == ("sent", 2)


def test_a_comic_another_mailer_has_just_taken_is_left_to_it(world):
    book = graded(world, world.alice, "taken")
    with world.factory() as db:
        job = db.get(db_models.CaptureJob, book.job)
        now = later(minutes=5)
        db.add(db_models.CaptureResultEmail(job_id=job.id, submission_id=book.id, user_id=job.user_id, kind="ready",
                                            state="sending", attempts=1, created_at=now, updated_at=now))
        db.commit()
    run(world)
    assert mails(world, book) == [] and row(world, book).state == "sending"


def test_one_job_can_hold_only_one_email_row(world):
    from sqlalchemy.exc import IntegrityError

    book = graded(world, world.alice, "unique")
    run(world)
    with world.factory() as db:
        job = db.get(db_models.CaptureJob, book.job)
        db.add(db_models.CaptureResultEmail(job_id=job.id, submission_id=book.id, user_id=job.user_id, kind="ready",
                                            state="sending", attempts=1, created_at=later(), updated_at=later()))
        with pytest.raises(IntegrityError):
            db.commit()


def test_a_mail_server_that_stops_answering_cannot_hold_the_mailer_for_ever(monkeypatch):
    import smtplib

    from app.services import email_service

    waits = []

    class Silent:
        def __init__(self, host, port, timeout=None):
            waits.append(timeout)
            raise TimeoutError("timed out")

    def send():       # the SMTP sender itself: this module's world stands in for ``send_email``
        return email_service._send_smtp_email("sam@example.test", "s", "<p>h</p>", "t", email_service.get_email_config())

    monkeypatch.setattr(smtplib, "SMTP", Silent)
    monkeypatch.delenv("SMTP_TIMEOUT_SECONDS", raising=False)
    assert send() is False
    monkeypatch.setenv("SMTP_TIMEOUT_SECONDS", "5")
    assert send() is False
    assert waits == [20, 5]                                            # a limit every time; none meant waiting for ever


# --- the server's own switch, and saying why it cannot work ----------------------------------------

def test_switched_on_without_what_it_needs_it_says_what_is_missing(monkeypatch):
    m = mailer()
    for name in ("RESULT_EMAIL_ENABLED", "RESULT_EMAIL_ALLOW_CONSOLE", "EMAIL_BACKEND", "EMAIL_FROM_ADDRESS", "APP_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    assert m.enabled() is False and m.available() is False
    monkeypatch.setenv("RESULT_EMAIL_ENABLED", "true")
    assert m.enabled() is True
    assert "PUBLIC_WEB_APP_ORIGIN" in m.config_problem()               # the link would point nowhere
    monkeypatch.setenv("APP_BASE_URL", ORIGIN)
    assert "EMAIL_BACKEND" in m.config_problem()                       # the default only writes emails to the log
    monkeypatch.setenv("EMAIL_BACKEND", "smtp")
    monkeypatch.setenv("EMAIL_FROM_ADDRESS", "")
    assert "EMAIL_FROM_ADDRESS" in m.config_problem()
    monkeypatch.setenv("EMAIL_FROM_ADDRESS", "hello@example.test")
    assert m.config_problem() is None and m.available() is True
    monkeypatch.setenv("EMAIL_BACKEND", "console")
    monkeypatch.setenv("RESULT_EMAIL_ALLOW_CONSOLE", "true")           # a developer's own machine
    assert m.config_problem() is None


def script():
    spec = importlib.util.spec_from_file_location(
        "result_mailer", Path(__file__).resolve().parents[1] / "scripts" / "result_mailer.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_mailer_refuses_to_start_when_it_cannot_work_and_stays_quiet_when_it_is_off(world, monkeypatch, capsys):
    cli = script()
    monkeypatch.delenv("RESULT_EMAIL_ENABLED", raising=False)
    book = graded(world, world.alice, "off")
    with world.factory() as db:
        db.get(db_models.CaptureJob, book.job).completed_at = datetime.now(timezone.utc) - timedelta(minutes=10)
        db.commit()
    assert cli.main(["--once"]) == 0
    assert "off" in capsys.readouterr().out and mails(world, book) == []

    monkeypatch.setenv("RESULT_EMAIL_ENABLED", "true")
    monkeypatch.setenv("EMAIL_BACKEND", "console")
    monkeypatch.delenv("RESULT_EMAIL_ALLOW_CONSOLE", raising=False)
    assert cli.main(["--once"]) == 2
    assert "EMAIL_BACKEND" in capsys.readouterr().out and mails(world, book) == []

    monkeypatch.setenv("EMAIL_BACKEND", "smtp")
    monkeypatch.setenv("EMAIL_FROM_ADDRESS", "hello@example.test")
    assert cli.main(["--once"]) == 0
    out = capsys.readouterr().out
    assert len(mails(world, book)) == 1 and "sent" in out
    assert world.alice.email not in out and "example.com" not in out   # the log names no one


def test_the_operator_can_read_how_the_emails_are_going_without_seeing_an_address(world, capsys):
    cli = script()
    assert cli.main(["--status"]) == 0
    out = capsys.readouterr().out
    assert "sent" in out and "skipped" in out and "audit_started" in out
    assert "@" not in out


# --- the watch ------------------------------------------------------------------------------------

def test_the_watch_says_when_the_emails_stop_or_keep_failing(world, monkeypatch):
    from app.services import alpha_watch

    healthy = {"redis_ok": True, "worker_silent_seconds": 4.0, "queued_jobs": 0, "oldest_queued_minutes": None,
               "hosted_jobs_today": 0, "daily_job_cap": 10, "dead_letter_jobs_24h": 0, "intake_paused": False, "disks": [],
               "backup": {"configured": True, "age_hours": 9.0, "last_ok": True, "consecutive_failures": 0}}
    keys = lambda mail: [f.key for f in alpha_watch.findings({**healthy, "result_emails": mail})]
    assert keys({"enabled": True, "overdue": 0, "gave_up_24h": 0}) == []
    assert keys({"enabled": True, "overdue": 2, "gave_up_24h": 0}) == ["result_emails_stalled"]
    assert keys({"enabled": True, "overdue": 0, "gave_up_24h": 2}) == ["result_emails_failing"]
    assert keys({"enabled": True, "overdue": 0, "gave_up_24h": 1}) == []            # one bad address is not an outage
    assert keys({"enabled": False, "overdue": 5, "gave_up_24h": 0}) == []           # off is the owner's choice

    monkeypatch.setenv("RESULT_EMAIL_ENABLED", "true")
    run(world, minutes=5)                                              # nothing left waiting
    late = graded(world, world.alice, "overdue")
    with world.factory() as db:
        db.get(db_models.CaptureJob, late.job).completed_at = datetime.now(timezone.utc) - timedelta(minutes=40)
        db.commit()
    with world.factory() as db:
        reading = mailer().watch_reading(db)
    assert reading["enabled"] is True and reading["overdue"] == 1
    assert reading["gave_up_24h"] >= 1                                 # the one given up above
    run(world)
    with world.factory() as db:
        assert mailer().watch_reading(db)["overdue"] == 0


# --- deleting an account --------------------------------------------------------------------------

def test_deleting_an_account_removes_its_email_records(world):
    from app.services import accounts

    with world.factory() as db:
        assert db.query(db_models.CaptureResultEmail).filter_by(user_id=world.bob.sub).count() >= 2
        accounts.delete_account(db, world.store, world.bob.sub)
        db.commit()
    with world.factory() as db:
        assert db.query(db_models.CaptureResultEmail).filter_by(user_id=world.bob.sub).count() == 0
        assert db.query(db_models.CaptureResultEmail).filter_by(user_id=world.alice.sub).count() >= 5
