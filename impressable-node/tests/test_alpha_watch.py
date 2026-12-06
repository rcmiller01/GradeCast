"""The watch (alpha plan M1.8): a few readings of the running service and a phone alert when one is wrong.

"Alerts for worker down, oldest queued job, spend and disk", plus a failed backup, which the plan's
stop rule names. Robert, 10 Nov 2026: alerts go to his phone through ntfy.

- ``readings`` looks at the database, the job queue in Redis, the disks and what the nightly backup
  reported about itself (it reports each run through ``scripts/record_backup.py``).
- ``findings`` turns readings into the short list of things that need attention.
- ``run_once`` sends an alert when a problem starts, repeats it only now and then while it lasts, and
  says so once when it clears. Alerts carry counts and times, never an account or an email address.
"""
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.models import db_models
from tests.two_account_world import build_world

NOW = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
HEALTHY = {"redis_ok": True, "worker_silent_seconds": 4.0, "queued_jobs": 0, "oldest_queued_minutes": None,
           "hosted_jobs_today": 1, "daily_job_cap": 10, "dead_letter_jobs_24h": 0, "intake_paused": False,
           "disks": [{"path": "/data", "free_gb": 400.0, "free_percent": 62.0}],
           "backup": {"configured": True, "age_hours": 9.0, "last_ok": True, "consecutive_failures": 0}}


def watch():
    from app.services import alpha_watch

    return alpha_watch


def keys(readings):
    return [finding.key for finding in watch().findings(readings)]


# --- what counts as a problem ---------------------------------------------------------------------

def test_a_healthy_service_raises_nothing():
    assert keys(HEALTHY) == []
    assert keys({**HEALTHY, "queued_jobs": 2, "oldest_queued_minutes": 12.0, "hosted_jobs_today": 7}) == []


@pytest.mark.parametrize("change, key", [
    ({"worker_silent_seconds": 900.0}, "worker_down"),
    ({"worker_silent_seconds": None, "queued_jobs": 1, "oldest_queued_minutes": 3.0}, "worker_down"),   # never seen, work waiting
    ({"redis_ok": False, "worker_silent_seconds": None}, "queue_unreachable"),
    ({"queued_jobs": 3, "oldest_queued_minutes": 50.0}, "job_waiting"),
    ({"hosted_jobs_today": 8}, "daily_cap_near"),
    ({"hosted_jobs_today": 10}, "daily_cap_reached"),
    ({"dead_letter_jobs_24h": 3}, "jobs_failing"),
    ({"disks": [{"path": "/data", "free_gb": 400.0, "free_percent": 62.0}, {"path": "/backups", "free_gb": 6.0, "free_percent": 4.0}]}, "disk_low"),
    ({"backup": {"configured": True, "age_hours": 40.0, "last_ok": True, "consecutive_failures": 0}}, "backup_stale"),
    ({"backup": {"configured": True, "age_hours": 5.0, "last_ok": False, "consecutive_failures": 2}}, "backup_failing"),
    ({"replica_deletions": {"unconfirmed": 2, "overdue": 1, "oldest_hours": 30.0}}, "replica_deletions_stalled"),
])
def test_each_condition_is_noticed(change, key):
    assert keys({**HEALTHY, **change}) == [key]


def test_a_worker_never_seen_with_nothing_waiting_is_not_a_problem_and_a_missing_backup_setup_is_said_once():
    assert keys({**HEALTHY, "worker_silent_seconds": None}) == []
    assert keys({**HEALTHY, "backup": {"configured": False}}) == ["backup_not_set_up"]
    assert keys({**HEALTHY, "daily_job_cap": 0, "hosted_jobs_today": 0}) == []          # a cap of 0 is the owner's own stop


def test_two_backup_failures_running_and_a_down_worker_are_urgent():
    found = {f.key: f for f in watch().findings({
        **HEALTHY, "worker_silent_seconds": 900.0,
        "backup": {"configured": True, "age_hours": 5.0, "last_ok": False, "consecutive_failures": 2}})}
    assert found["worker_down"].urgent and found["backup_failing"].urgent
    assert "stop rule" in found["backup_failing"].detail


# --- reading the real thing -----------------------------------------------------------------------

@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    try:
        patch.setenv("APP_BASE_URL", "https://app.example.test")
        yield build_world(tmp_path_factory.mktemp("watch"), patch)
    finally:
        patch.undo()


def test_readings_come_from_the_database_the_disks_and_the_backups_own_reports(world, tmp_path, monkeypatch):
    w = watch()
    monkeypatch.setattr(w, "queue_state", lambda: {"redis_ok": True, "worker_silent_seconds": 7.5})
    with world.factory() as db:
        db.query(db_models.BackupRun).delete()
        db.add(db_models.BackupRun(finished_at=datetime.now(timezone.utc) - timedelta(hours=3), ok=True, offsite=True,
                                   size_bytes=1_000_000, free_gb=512.5))
        db.commit()
    monkeypatch.setenv("WATCH_DISK_PATHS", str(tmp_path))
    monkeypatch.setenv("HOSTED_DAILY_JOB_CAP", "100")
    waiting = world.book(world.alice, "watch-waiting", "ready")
    job_id = world.submit(world.alice, waiting.id)
    with world.factory() as db:
        job = db.get(db_models.CaptureJob, job_id)
        job.queued_at = datetime.now(timezone.utc) - timedelta(minutes=50)
        db.commit()
    with world.factory() as db:
        got = w.readings(db)
    assert got["redis_ok"] is True and got["worker_silent_seconds"] == 7.5
    assert got["queued_jobs"] >= 1 and 49 <= got["oldest_queued_minutes"] <= 52
    with world.factory() as db:
        hosted = db.query(db_models.CaptureJob).filter_by(billing_mode="hosted").count()
    assert got["daily_job_cap"] == 100 and got["hosted_jobs_today"] == hosted    # testers' jobs, all made today
    assert got["intake_paused"] is False
    assert got["disks"][0]["path"] == str(tmp_path) and got["disks"][0]["free_percent"] > 0
    assert got["backup"]["configured"] and 2.9 <= got["backup"]["age_hours"] <= 3.1 and got["backup"]["last_ok"]
    assert got["backup"]["free_gb"] == 512.5
    assert [f.key for f in w.findings(got)] == ["job_waiting"]
    world.deliver(job_id, comic="watch test")                                     # leave nothing waiting


def test_the_backup_reports_each_run_and_the_watch_counts_failures_in_a_row(world, monkeypatch, capsys):
    w = watch()
    monkeypatch.setattr(w, "queue_state", lambda: {"redis_ok": True, "worker_silent_seconds": 1.0})
    spec = importlib.util.spec_from_file_location("record_backup", Path(__file__).resolve().parents[1] / "scripts" / "record_backup.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    with world.factory() as db:
        db.query(db_models.BackupRun).delete()
        db.commit()
        assert w.readings(db)["backup"] == {"configured": False}            # nothing has ever reported

    def backup():
        with world.factory() as db:
            return w.readings(db)["backup"]

    assert cli.main(["--ok", "--size-bytes", "5000", "--free-gb", "300", "--detail", "local only"]) == 0
    first = backup()                                                        # a backup that never left the house
    assert first["configured"] and first["last_ok"] and first["age_hours"] is None
    assert keys({**HEALTHY, "backup": first}) == ["backup_stale"]
    assert cli.main(["--ok", "--offsite", "--size-bytes", "5000", "--free-gb", "300"]) == 0
    assert keys({**HEALTHY, "backup": backup()}) == []
    assert cli.main(["--failed", "--detail", "upload failed"]) == 0
    once = backup()
    assert (once["last_ok"], once["consecutive_failures"]) == (False, 1)
    assert keys({**HEALTHY, "backup": once}) == ["backup_stale"]            # one failure: said, not urgent
    assert cli.main(["--failed", "--offsite", "--detail", "upload failed again"]) == 0
    twice = backup()
    assert twice["consecutive_failures"] == 2 and keys({**HEALTHY, "backup": twice}) == ["backup_failing"]
    assert cli.main(["--ok", "--offsite", "--free-gb", "12"]) == 0          # recovered, but the backup disk is filling
    assert keys({**HEALTHY, "backup": backup()}) == ["disk_low"]
    assert "recorded" in capsys.readouterr().out


def test_the_worker_is_judged_by_when_it_last_touched_the_queue(monkeypatch):
    """A stand-in with the shapes redis-py returns. An idle worker asks for work every few seconds
    (consumer idle time); a busy one refreshes its claim on the job it is grading (pending idle time).
    Not run against a real Redis here."""
    from app.services import job_store

    w = watch()

    class Queue:
        def __init__(self, consumers=(), pending=(), exists=True, up=True):
            self.consumers, self.pending, self._exists, self.up = list(consumers), list(pending), exists, up

        def ping(self): return self.up
        def exists(self, _stream): return self._exists
        def xinfo_consumers(self, _stream, _group): return self.consumers
        def xpending_range(self, _stream, _group, min, max, count): return self.pending

    def state(queue):
        monkeypatch.setattr(job_store, "_get_redis", lambda: queue)
        return w.queue_state()

    assert state(Queue(consumers=[{"name": "gpu-1", "pending": 0, "idle": 2_500}])) == {"redis_ok": True, "worker_silent_seconds": 2.5}
    busy = Queue(consumers=[{"name": "gpu-1", "pending": 1, "idle": 240_000}],
                 pending=[{"message_id": "1-0", "consumer": "gpu-1", "time_since_delivered": 8_000, "times_delivered": 1}])
    assert state(busy)["worker_silent_seconds"] == 8.0                  # grading: the claim refresh shows it is alive
    dead = Queue(consumers=[{"name": "gpu-1", "pending": 1, "idle": 900_000}],
                 pending=[{"message_id": "1-0", "consumer": "gpu-1", "time_since_delivered": 880_000, "times_delivered": 1}])
    assert state(dead)["worker_silent_seconds"] == 880.0
    assert state(Queue(exists=False)) == {"redis_ok": True, "worker_silent_seconds": None}     # nothing ever queued
    assert state(Queue()) == {"redis_ok": True, "worker_silent_seconds": None}                 # no worker ever seen
    assert state(Queue(up=False)) == {"redis_ok": False, "worker_silent_seconds": None}
    assert state(None) == {"redis_ok": False, "worker_silent_seconds": None}

    class Broken(Queue):
        def xinfo_consumers(self, _stream, _group): raise ConnectionError("gone")

    assert state(Broken()) == {"redis_ok": False, "worker_silent_seconds": None}


# --- telling the owner ----------------------------------------------------------------------------

def test_an_alert_is_sent_when_a_problem_starts_repeated_rarely_and_cleared_once(world, monkeypatch):
    w = watch()
    sent = []
    monkeypatch.setattr(w, "notify", lambda title, message, urgent=False: sent.append((title, message, urgent)) or True)
    state = {"reading": {**HEALTHY, "worker_silent_seconds": 900.0}}
    monkeypatch.setattr(w, "readings", lambda db: state["reading"])
    step = lambda minutes: w.run_once(world.factory, now=NOW + timedelta(minutes=minutes))

    assert [f.key for f in step(0)] == ["worker_down"] and len(sent) == 1
    assert sent[0][2] is True and "worker" in sent[0][0].lower()
    step(5); step(10)
    assert len(sent) == 1                                              # not again on every check
    step(6 * 60 + 1)
    assert len(sent) == 2 and "still" in sent[1][0].lower()            # a reminder after six hours
    state["reading"] = dict(HEALTHY)
    assert step(6 * 60 + 6) == [] and len(sent) == 3
    assert "cleared" in sent[2][0].lower()
    step(6 * 60 + 11)
    assert len(sent) == 3                                              # cleared is said once
    for title, message, _urgent in sent:                               # counts and times only
        for account in (world.alice, world.bob, world.owner):
            assert account.email not in title + message and account.sub not in title + message


def test_a_phone_alert_goes_to_the_ntfy_topic_and_nowhere_when_none_is_set(monkeypatch):
    w = watch()
    calls = []

    class Reply:
        status = 200

        def __enter__(self): return self
        def __exit__(self, *args): return False

    def fake_urlopen(request, timeout=0):
        calls.append(request)
        return Reply()

    monkeypatch.setattr(w.urllib.request, "urlopen", fake_urlopen)
    for name in ("NTFY_TOPIC", "NTFY_SERVER", "NTFY_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    assert w.notify("Worker down", "No check for 15 minutes.") is False and calls == []
    monkeypatch.setenv("NTFY_TOPIC", "gradecast-private-topic")
    monkeypatch.setenv("NTFY_TOKEN", "tk_example")
    assert w.notify("Worker down", "No check for 15 minutes.", urgent=True) is True
    request = calls[0]
    assert request.full_url == "https://ntfy.sh/gradecast-private-topic" and request.get_method() == "POST"
    assert request.data == b"No check for 15 minutes."
    headers = {key.lower(): value for key, value in request.header_items()}
    assert headers["title"] == "Worker down" and headers["priority"] == "high"
    assert headers["authorization"] == "Bearer tk_example"
    monkeypatch.setenv("NTFY_SERVER", "https://ntfy.example.test/")
    w.notify("Disk low", "6 GB left.")
    assert calls[1].full_url == "https://ntfy.example.test/gradecast-private-topic"
    assert {key.lower(): value for key, value in calls[1].header_items()}["priority"] == "default"


def test_only_an_operator_can_read_the_watch_and_the_script_runs_one_check(world, monkeypatch, capsys):
    w = watch()
    monkeypatch.setattr(w, "queue_state", lambda: {"redis_ok": True, "worker_silent_seconds": 2.0})
    monkeypatch.setattr(w, "notify", lambda *args, **kwargs: True)
    assert world.call(world.alice, "GET", "/admin/watch").status_code == 404
    seen = world.ok(world.owner, "GET", "/admin/watch").json()
    assert set(seen) == {"readings", "findings"} and seen["readings"]["redis_ok"] is True

    spec = importlib.util.spec_from_file_location("watch_cli", Path(__file__).resolve().parents[1] / "scripts" / "alpha_watch.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    assert cli.main(["--once"]) == 0
    assert "checked" in capsys.readouterr().out
