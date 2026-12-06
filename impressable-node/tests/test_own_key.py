"""Grading on the account's own model key (alpha plan M2.10, docs/PLAN_20261110_alpha_and_open_source.md).

"Own-key setup: paste a key, check it live, store it encrypted, never log it or show it back in full.
Separate messages for no key, bad key, no credit, rate limit and provider down. Show the expected cost
before a book is submitted and the actual cost after. A key failure pauses the job. Done when: a tester
is asked for a key only after the 10 books run out, and can see what each book cost them."

Until now a key could be stored and nothing used it: an account with no included books left was
refused, and its key sat in the database. This file covers the control plane:

- the key is checked against the provider before it is stored, and each outcome has its own state;
- an account's included books are always used first; after them its job runs on its own key, marked
  ``own_key``, uncounted and outside the daily cap on our key;
- the key travels to the worker sealed for that one job (the worker has no database): never in the
  clear in Redis, never in a log, never in a response;
- what a book cost is kept on its job and shown to its owner.

The worker's side (using the key, and pausing a job whose key fails) is in ``test_own_key_worker.py``.
No test here calls the provider.
"""
import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from cryptography.fernet import Fernet

from app.models import db_models
from app.models.db_models import CaptureJob, ProviderCredential
from app.services import capture_intake, entitlements, hosted_limits, job_model_key, job_store, model_usage, own_key
from app.services.capture_retry import CaptureRetryRequest, retry_capture_job
from tests.test_hosted_limits import book, books, db, deliver, fail, ledger, refused, store, strict, submit  # noqa: F401

KEY = "sk-or-v1-" + "a1B2c3D4" * 6          # the right shape for a provider key; made up
OTHER_KEY = "sk-or-v1-" + "z9Y8x7W6" * 6
run = asyncio.run
REAL_PROBE = own_key.probe             # the fixture below replaces it with a stand-in


class FakeRedis:
    """Only what the sealed-key helper uses."""
    def __init__(self):
        self.values, self.expiry, self.calls = {}, {}, []

    def set(self, name, value, ex=None):
        self.calls.append(("set", name)); self.values[name] = value; self.expiry[name] = ex
        return True

    def get(self, name):
        self.calls.append(("get", name))
        return self.values.get(name)

    def expire(self, name, seconds):
        self.calls.append(("expire", name))
        if seconds <= 0:
            self.values.pop(name, None)
        return 1


@pytest.fixture
def keys(monkeypatch, db):  # noqa: F811
    """Encrypted storage and the worker seal configured, and the provider answering "this key is good"."""
    db_models.ProviderCredential.__table__.create(db.get_bind(), checkfirst=True)
    monkeypatch.setenv("PROVIDER_KEY_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("OWN_KEY_SEAL_KEY", Fernet.generate_key().decode())
    redis = FakeRedis()
    monkeypatch.setattr(job_store, "_get_redis", lambda: redis)
    answers = {"next": own_key.Check("valid")}
    monkeypatch.setattr(own_key, "probe", lambda key: answers["next"])
    return type("Keys", (), {"redis": redis, "answers": answers})


def sealed(keys):
    """The jobs a key is sealed for. (The stand-in Redis also holds the job store's own names.)"""
    return sorted(name for name in keys.redis.values if name.startswith("capture_job_model_key:"))


def provider_says(keys, state, **more):
    keys.answers["next"] = own_key.Check(state, **more)


async def use_up_the_books(db, store, user):  # noqa: F811
    """Ten books delivered, so the account has none left."""
    for index in range(10):
        deliver(db, store, (await submit(db, store, user, f"{user}-free-{index}")).job_id)
    assert books(db, user)["remaining"] == 0


def job_of(db, response):  # noqa: F811
    return db.get(CaptureJob, response.job_id)


# --- the key: checked live, stored encrypted, never shown ------------------------------------------

def test_a_key_the_provider_accepts_is_stored_encrypted_and_never_shown_back(db, strict, keys):  # noqa: F811
    status = own_key.save(db, "alice", KEY)
    db.commit()
    assert status["state"] == "valid" and status["configured"] is True and status["suffix"] == KEY[-4:]
    assert KEY not in json.dumps(status)
    row = db.get(ProviderCredential, ("alice", "openrouter"))
    assert KEY not in row.ciphertext and row.state == "valid" and row.checked_at is not None
    assert own_key.stored_key(db, "alice") == KEY                       # readable only with the storage key


def test_a_key_the_provider_rejects_is_not_stored_and_an_earlier_key_is_kept(db, strict, keys):  # noqa: F811
    own_key.save(db, "alice", KEY)
    db.commit()
    provider_says(keys, "invalid")
    error = refused(lambda: own_key.save(db, "alice", OTHER_KEY))
    assert error.status_code == 422 and error.detail["code"] == "key_invalid"
    assert OTHER_KEY not in json.dumps(error.detail)
    assert own_key.stored_key(db, "alice") == KEY
    assert own_key.status(db, "alice")["state"] == "valid"


@pytest.mark.parametrize("state", ["no_credit", "limit_reached", "rate_limited", "unreachable"])
def test_a_real_key_that_cannot_be_used_or_checked_right_now_is_stored_with_its_own_state(db, strict, keys, state):  # noqa: F811
    provider_says(keys, state)
    status = own_key.save(db, "alice", KEY)
    assert status["state"] == state and status["configured"] is True
    assert status["message"] and status["message"] != own_key.MESSAGES["valid"]     # each state says its own thing


def test_every_state_has_its_own_words(db, strict, keys):  # noqa: F811
    assert set(own_key.MESSAGES) == {"absent", "valid", "invalid", "no_credit", "limit_reached", "rate_limited", "unreachable"}
    assert len(set(own_key.MESSAGES.values())) == len(own_key.MESSAGES)
    assert own_key.status(db, "alice")["state"] == "absent"


def test_checking_again_updates_the_state_without_the_key_being_sent_again(db, strict, keys):  # noqa: F811
    provider_says(keys, "no_credit")
    own_key.save(db, "alice", KEY)
    db.commit()
    provider_says(keys, "valid", limit_remaining=4.25)
    status = own_key.recheck(db, "alice")
    assert status["state"] == "valid" and status["limit_remaining"] == 4.25
    assert refused(lambda: own_key.recheck(db, "bob")).status_code == 404      # nothing stored: nothing to check


def test_removing_the_key_removes_it_and_changes_no_graded_work(db, store, strict, keys):  # noqa: F811
    run(use_up_the_books(db, store, "alice"))
    own_key.save(db, "alice", KEY)
    db.commit()
    before = db.query(CaptureJob).count()
    assert own_key.remove(db, "alice")["state"] == "absent"
    db.commit()
    assert db.get(ProviderCredential, ("alice", "openrouter")) is None
    assert db.query(CaptureJob).count() == before


@pytest.mark.parametrize("status_code, body, expected", [
    (200, {"data": {"limit": None, "limit_remaining": None, "effective_budget": None}}, "valid"),
    (200, {"data": {"limit": 5, "limit_remaining": 1.5, "effective_budget": None}}, "valid"),
    (200, {"data": {"limit": 5, "limit_remaining": 0, "effective_budget": None}}, "limit_reached"),
    (200, {"data": {"limit": None, "limit_remaining": None, "effective_budget": {"remaining_usd": -0.5}}}, "limit_reached"),
    (401, {"error": {"code": 401, "message": "No auth credentials found"}}, "invalid"),
    (402, {"error": {"code": 402, "message": "Insufficient credits"}}, "no_credit"),
    (403, {"error": {"code": 403, "message": "Budget limit exceeded", "metadata": {"limit_source": "openrouter_key_limit"}}}, "limit_reached"),
    (429, {"error": {"code": 429, "message": "Rate limited"}}, "rate_limited"),
    (500, {"error": {"code": 500, "message": "Internal"}}, "unreachable"),
    (503, {"error": {"code": 503, "message": "No provider"}}, "unreachable"),
])
def test_the_live_check_reads_each_answer_of_the_provider(status_code, body, expected):
    seen = {}

    def handler(request):
        seen["url"], seen["auth"] = str(request.url), request.headers.get("authorization")
        return httpx.Response(status_code, json=body)
    check = REAL_PROBE(KEY, transport=httpx.MockTransport(handler))
    assert check.state == expected
    assert seen["url"] == "https://openrouter.ai/api/v1/key" and seen["auth"] == f"Bearer {KEY}"


def test_a_provider_that_does_not_answer_is_unreachable_not_a_bad_key():
    def handler(request):
        raise httpx.ConnectTimeout("timed out", request=request)
    assert REAL_PROBE(KEY, transport=httpx.MockTransport(handler)).state == "unreachable"


def test_the_key_is_in_no_log_line(db, strict, keys, caplog, monkeypatch):  # noqa: F811
    def handler(request):
        raise httpx.ConnectError(f"cannot connect with {request.headers.get('authorization')}", request=request)
    monkeypatch.setattr(own_key, "probe", lambda key: REAL_PROBE(key, transport=httpx.MockTransport(handler)))
    with caplog.at_level(logging.DEBUG):
        own_key.save(db, "alice", KEY)
        db.commit()
        job_model_key.seal("job-1", KEY)
        refused(lambda: own_key.save(db, "alice", "not a key"))
    assert KEY not in caplog.text and KEY[9:] not in caplog.text


@pytest.mark.parametrize("text", ["", "sk-or-v1-short", "sk-live-" + "a" * 40, "  " + KEY + "\n$(rm)", 12345, None])
def test_only_something_shaped_like_a_provider_key_is_checked_at_all(db, strict, keys, text, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(own_key, "probe", lambda key: asked.append(key) or own_key.Check("valid"))
    error = refused(lambda: own_key.save(db, "alice", text))
    assert error.status_code == 422 and error.detail["code"] == "key_format" and asked == []


# --- whose key a book runs on ----------------------------------------------------------------------

def test_included_books_are_used_first_even_when_a_key_is_stored(db, store, strict, keys):  # noqa: F811
    own_key.save(db, "alice", KEY)
    db.commit()
    job = job_of(db, run(submit(db, store, "alice", "first")))
    assert job.billing_mode == "hosted"
    assert sealed(keys) == []                                               # our key: nothing of theirs is sent anywhere


def test_with_no_books_left_and_no_key_the_account_is_told_to_add_one(db, store, strict, keys):  # noqa: F811
    run(use_up_the_books(db, store, "alice"))
    sid = run(book(db, store, "alice", "eleventh"))
    error = refused(lambda: capture_intake.complete_submission(db, store, "alice", sid))
    assert error.status_code == 402 and error.detail["code"] == "hosted_books_used_up"
    assert "Add your own model key in Settings" in error.detail["message"]
    assert "not available yet" not in error.detail["message"]
    assert error.detail["own_key"] == "absent"


def test_after_the_included_books_a_job_runs_on_the_accounts_own_key(db, store, strict, keys, monkeypatch):  # noqa: F811
    run(use_up_the_books(db, store, "alice"))
    own_key.save(db, "alice", KEY)
    db.commit()
    monkeypatch.setenv("HOSTED_DAILY_JOB_CAP", "0")                         # the cap on OUR key does not apply to theirs
    response = run(submit(db, store, "alice", "eleventh"))
    job = job_of(db, response)
    assert job.billing_mode == "own_key"
    before = ledger(db)
    deliver(db, store, job.id)
    assert ledger(db) == before and books(db, "alice")["remaining"] == 0     # not counted against included books


@pytest.mark.parametrize("state, code", [("no_credit", "own_key_no_credit"), ("limit_reached", "own_key_limit_reached")])
def test_a_key_known_to_have_nothing_left_does_not_start_a_job(db, store, strict, keys, state, code):  # noqa: F811
    run(use_up_the_books(db, store, "alice"))
    provider_says(keys, state)
    own_key.save(db, "alice", KEY)
    db.commit()
    sid = run(book(db, store, "alice", "eleventh"))
    error = refused(lambda: capture_intake.complete_submission(db, store, "alice", sid))
    assert error.status_code == 402 and error.detail["code"] == code
    assert db.query(CaptureJob).filter_by(billing_mode="own_key").count() == 0


@pytest.mark.parametrize("state", ["rate_limited", "unreachable"])
def test_a_key_that_could_not_be_checked_still_starts_a_job(db, store, strict, keys, state):  # noqa: F811
    run(use_up_the_books(db, store, "alice"))
    provider_says(keys, state)
    own_key.save(db, "alice", KEY)
    db.commit()
    assert job_of(db, run(submit(db, store, "alice", "eleventh"))).billing_mode == "own_key"


def test_the_two_jobs_at_a_time_limit_holds_on_an_own_key(db, store, strict, keys):  # noqa: F811
    run(use_up_the_books(db, store, "alice"))
    own_key.save(db, "alice", KEY)
    db.commit()
    run(submit(db, store, "alice", "a")), run(submit(db, store, "alice", "b"))
    sid = run(book(db, store, "alice", "c"))
    assert refused(lambda: capture_intake.complete_submission(db, store, "alice", sid)).detail["code"] == "job_limit_reached"


def test_one_accounts_key_never_pays_for_anothers_book(db, store, strict, keys, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HOSTED_DAILY_JOB_CAP", "100")                       # two accounts' included books in one day
    run(use_up_the_books(db, store, "alice")), run(use_up_the_books(db, store, "bob"))
    own_key.save(db, "alice", KEY)
    db.commit()
    sid = run(book(db, store, "bob", "bobs"))
    assert refused(lambda: capture_intake.complete_submission(db, store, "bob", sid)).detail["code"] == "hosted_books_used_up"
    assert sealed(keys) == []


# --- how the key reaches the worker ----------------------------------------------------------------

def test_an_own_key_job_says_so_in_its_manifest_and_a_hosted_one_is_unchanged(db, store, strict, keys):  # noqa: F811
    hosted = job_of(db, run(submit(db, store, "alice", "first")))
    assert "model_key" not in json.loads(store.read(hosted.manifest_object_key))
    deliver(db, store, hosted.id)
    for index in range(9):
        deliver(db, store, run(submit(db, store, "alice", f"more-{index}")).job_id)
    own_key.save(db, "alice", KEY)
    db.commit()
    own = job_of(db, run(submit(db, store, "alice", "eleventh")))
    assert json.loads(store.read(own.manifest_object_key))["model_key"] == "own"


def test_the_key_is_sealed_for_that_one_job_and_is_never_in_redis_in_the_clear(db, store, strict, keys):  # noqa: F811
    run(use_up_the_books(db, store, "alice"))
    own_key.save(db, "alice", KEY)
    db.commit()
    job = job_of(db, run(submit(db, store, "alice", "eleventh")))
    name = f"capture_job_model_key:{job.id}"
    token = keys.redis.values[name]
    assert KEY not in token and KEY[9:] not in token
    assert 0 < keys.redis.expiry[name] <= 36 * 3600                          # it does not outlive the job by long
    assert job_model_key.unseal(job.id) == KEY                               # the worker, holding the seal key, reads it
    keys.redis.values[f"capture_job_model_key:other-job"] = token
    assert job_model_key.unseal("other-job") is None                         # a token moved to another job is refused
    job_model_key.forget(job.id)
    assert name not in keys.redis.values and job_model_key.unseal(job.id) is None
    assert {call[0] for call in keys.redis.calls} <= {"set", "get", "expire"}   # all the worker's Redis user may run


def test_without_the_seal_key_nothing_is_sent_and_the_job_is_still_dispatched(db, store, strict, keys, monkeypatch):  # noqa: F811
    run(use_up_the_books(db, store, "alice"))
    own_key.save(db, "alice", KEY)
    db.commit()
    monkeypatch.delenv("OWN_KEY_SEAL_KEY")
    job = job_of(db, run(submit(db, store, "alice", "eleventh")))
    assert sealed(keys) == [] and job.dispatch_state == "dispatched"           # the worker will pause it, loudly


def test_resuming_a_paused_own_key_job_is_admitted_again_and_sealed_again(db, store, strict, keys):  # noqa: F811
    run(use_up_the_books(db, store, "alice"))
    own_key.save(db, "alice", KEY)
    db.commit()
    parent = job_of(db, run(submit(db, store, "alice", "eleventh")))
    from app.services.capture_result_ingester import ingest_capture_failure
    assert ingest_capture_failure(db, {
        "job_id": parent.id, "state": "failed", "error_class": "OwnKeyProblem", "attempt_count": "1", "failed_at": "1",
        "failure_json": json.dumps(own_key.pause_failure("no_credit")),
    })
    child = retry_capture_job(db, store, "alice", parent.id, CaptureRetryRequest())
    row = db.get(CaptureJob, child.job_id)
    assert row.billing_mode == "own_key" and json.loads(store.read(row.manifest_object_key))["model_key"] == "own"
    assert job_model_key.unseal(row.id) == KEY


@pytest.mark.parametrize("kind", ["invalid", "no_credit", "limit_reached", "unavailable"])
def test_a_pause_is_a_failure_the_owner_can_resume_with_words_for_its_cause(kind):
    failure = own_key.pause_failure(kind)
    assert failure["code"] == f"own_key_{kind}" and failure["retryable"] is True
    assert "Your photos are saved" in failure["message"]
    assert len({own_key.pause_failure(k)["message"] for k in ("invalid", "no_credit", "limit_reached", "unavailable")}) == 4


# --- what a book cost ------------------------------------------------------------------------------

USAGE = {"schema_version": "openrouter_job_usage.v1", "calls": 31, "failures": 1, "cost_usd": 0.41250000,
         "key_source": "own",              # what the worker says it ran on; "service" is GradeCast's key
         "provider_cost_usd": 0.02, "cost_reported_calls": 30, "cost_telemetry_complete": True,
         "models": {"google/gemini-3.8-flash": {"calls": 29, "cost_usd": 0.4, "providers": ["Google AI Studio"]},
                    "anthropic/claude-sonnet-5": {"calls": 2, "cost_usd": 0.0125, "providers": ["Anthropic"]}}}


def test_the_cost_of_a_book_is_summed_with_the_models_and_providers_that_ran():
    summary = model_usage.summarize({"openrouter_usage": USAGE}, "own_key")
    assert summary == {"paid_by": "you", "cost_usd": 0.4325, "cost_complete": True, "calls": 31, "models": [
        {"model": "google/gemini-3.8-flash", "providers": ["Google AI Studio"], "calls": 29, "cost_usd": 0.4},
        {"model": "anthropic/claude-sonnet-5", "providers": ["Anthropic"], "calls": 2, "cost_usd": 0.0125}]}


@pytest.mark.parametrize("billing_mode", ["hosted", "operator", None])
def test_a_book_on_our_key_costs_its_owner_nothing_and_shows_no_figure(billing_mode):
    summary = model_usage.summarize({"openrouter_usage": USAGE}, billing_mode)
    assert summary["paid_by"] == "gradecast" and "cost_usd" not in summary and summary["calls"] == 31


@pytest.mark.parametrize("key_source", ["service", None])
def test_a_job_admitted_on_its_owners_key_that_ran_on_ours_is_not_called_paid_by_its_owner(key_source, caplog):
    """A worker older than this release ignores the manifest's marker and grades on the service key.

    The control plane cannot stop that; the runbook's deploy order does. If it happens, the owner is
    not told they paid, no figure is shown, and the operator gets an error that names the job.
    """
    usage = {name: value for name, value in USAGE.items() if name != "key_source"}
    if key_source:
        usage["key_source"] = key_source
    with caplog.at_level("ERROR"):
        summary = model_usage.summarize({"openrouter_usage": usage}, "own_key", job_id="job-9")
    assert summary["paid_by"] == "gradecast" and "cost_usd" not in summary and "cost_complete" not in summary
    assert all("cost_usd" not in row for row in summary["models"])
    assert "job-9" in caplog.text and "service key" in caplog.text


def test_a_job_that_ran_on_its_owners_key_raises_no_alarm(caplog):
    with caplog.at_level("ERROR"):
        assert model_usage.summarize({"openrouter_usage": USAGE}, "own_key", job_id="job-9")["paid_by"] == "you"
    assert caplog.text == ""


def test_a_cost_the_provider_did_not_fully_report_is_marked_incomplete():
    partial = {**USAGE, "cost_reported_calls": 12, "cost_telemetry_complete": False}
    assert model_usage.summarize({"openrouter_usage": partial}, "own_key")["cost_complete"] is False
    assert model_usage.summarize({}, "own_key") is None                      # an older result with no usage: nothing claimed
    assert model_usage.summarize(None, "own_key") is None


def test_the_cost_is_kept_on_the_job_when_its_result_arrives(db, store, strict, keys):  # noqa: F811
    from app.models.premium import PremiumGradeResult
    from app.services.capture_result_ingester import ingest_capture_result
    import hashlib

    run(use_up_the_books(db, store, "alice"))
    own_key.save(db, "alice", KEY)
    db.commit()
    job = job_of(db, run(submit(db, store, "alice", "eleventh")))
    body = json.dumps(PremiumGradeResult(comic_id="c", current_grade="8.5", potential_grade="9.0", grade_confidence=0.9,
                                         telemetry_snapshot={"openrouter_usage": USAGE}).model_dump(mode="json"), sort_keys=True).encode()
    digest, key = hashlib.sha256(body).hexdigest(), f"results/{job.id}-usage.json"
    handle, path = store.staging_file()
    with handle:
        handle.write(body)
    store.put_immutable(path, key, digest, len(body), "application/json")
    path.unlink(missing_ok=True)
    assert ingest_capture_result(db, store, job.id, key, digest, attempt_count=1)
    db.refresh(job)
    assert job.model_usage["paid_by"] == "you" and job.model_usage["cost_usd"] == 0.4325
    hosted_job = db.query(CaptureJob).filter_by(billing_mode="hosted").first()
    assert hosted_job.model_usage is None or hosted_job.model_usage["paid_by"] == "gradecast"


def own_comic(db, index, cost, user="alice"):
    db.add(CaptureJob(id=f"own-{user}-{index}", submission_id=f"s-{user}-{index}", user_id=user, job_type="premium_grade",
                      state="complete", attempt_count=1, max_attempts=2, manifest_object_key=f"m-{user}-{index}",
                      created_at=datetime(2026, 11, 1, tzinfo=timezone.utc) + timedelta(minutes=index),
                      billing_mode="own_key", model_usage={"paid_by": "you", "cost_usd": cost, "cost_complete": True, "calls": 9, "models": []}))


def test_the_expected_cost_is_a_running_average_of_the_accounts_own_comics(db, store, strict, keys):  # noqa: F811
    """Robert, 12 Nov (end of M2): "keep a running average from the user's OpenRouter key. Average cost
    measurements will be different per user depending on model choices once we offer more models."
    Our 25 Oct measurement stands in only until the account's first comic on its own key is done."""
    assert own_key.cost_estimate(db, "alice") == {"low_usd": 0.97, "typical_usd": 1.40, "high_usd": 2.18, "basis": "measured", "books": 0}
    own_comic(db, 0, 0.62)
    db.commit()
    assert own_key.cost_estimate(db, "alice") == {"low_usd": 0.62, "typical_usd": 0.62, "high_usd": 0.62, "basis": "your_books", "books": 1}
    for index, cost in enumerate([0.30, 0.50, 0.42], start=1):                # with 0.62: an average of 0.46
        own_comic(db, index, cost)
    db.commit()
    assert own_key.cost_estimate(db, "alice") == {"low_usd": 0.30, "typical_usd": 0.46, "high_usd": 0.62, "basis": "your_books", "books": 4}
    assert own_key.cost_estimate(db, "bob")["basis"] == "measured"            # one account's bills are not another's estimate


def test_the_running_average_follows_the_last_twenty_comics(db, store, strict, keys):  # noqa: F811
    own_comic(db, 0, 9.00)                                                  # an old, dear comic, before a cheaper model
    for index in range(1, 21):
        own_comic(db, index, 1.00)
    db.commit()
    assert own_key.cost_estimate(db, "alice") == {"low_usd": 1.00, "typical_usd": 1.00, "high_usd": 1.00, "basis": "your_books", "books": 20}


def test_the_account_is_told_what_its_next_book_runs_on(db, store, strict, keys):  # noqa: F811
    assert own_key.next_book(db, "alice")["paid_by"] == "gradecast"
    run(use_up_the_books(db, store, "alice"))
    assert own_key.next_book(db, "alice") == {"paid_by": "nobody", "reason": "own_key_absent"}
    own_key.save(db, "alice", KEY)
    db.commit()
    assert own_key.next_book(db, "alice") == {"paid_by": "you", "reason": None}
    assert own_key.next_book(db, "robert") == {"paid_by": "gradecast", "reason": None}     # an operator is never asked
    summary = entitlements.summary(db, "alice")
    assert summary["own_key"]["state"] == "valid" and summary["next_book"]["paid_by"] == "you"
    assert summary["cost_estimate"]["basis"] == "measured"
    assert hosted_limits.OWN_KEY == "own_key"
