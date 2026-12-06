"""Follow-up to #151: a maximum run time for a legacy capture run.

The #151 claim refresh keeps a live run's stream entry from being reclaimed.
A worker that hangs while alive would then hold the entry forever. Past
``CAPTURE_JOB_MAX_RUN_SECONDS`` the refresh thread stops refreshing, logs an
ERROR and ends the process, so Docker restarts the worker
(compose.gpu-worker.yml ``restart: unless-stopped``) and the redelivery goes
through the merged paths: the #152 attempt cap and the #153 republish.

A hung run cannot be interrupted from inside the process, and letting another
consumer take the entry while the hung run may still finish is the #151
duplicate run. So the watchdog ends the process instead of releasing the entry.

The process exit is stubbed (``_exit_process``); the stub ends the hung run by
raising ``ProcessKilled``, which nothing in process() catches, as a real exit
would. The stream tests reuse the #151 harness and need a real Redis 7
through ``CAPTURE_REDIS_TEST_URL``; without it they skip. Keys use the
``fmax-`` prefix.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time

import pytest

from app.services import job_store
from tests.test_capture_intake import create, db, store  # noqa: F401  (fixtures)
from tests.test_capture_reclaim import (  # noqa: F401  (harness is a fixture)
    PAST_IDLE_S,
    ProcessKilled,
    _heartbeat_threads,
    _load_capture_worker,
    _result,
    harness,
)

KEY_PREFIX = "fmax"
MAX_RUN_S = 1.0  # above the floor: 3 refreshes of 0.2 s at RECLAIM_IDLE_MS=600
EXIT_CODE = 75  # EX_TEMPFAIL: the worker ended a run past its max run time
HANG_GIVE_UP_S = 4.0  # a stub that never fires ends the "hung" run anyway


class Watchdog:
    """Stands in for os._exit and lets a hung stage see that the process ended."""

    def __init__(self) -> None:
        self.codes: list[int] = []
        self.at: list[float] = []
        self.exited = threading.Event()

    def __call__(self, code: int) -> None:
        self.codes.append(code)
        self.at.append(time.monotonic())
        self.exited.set()

    def reset(self) -> None:
        self.exited.clear()

    async def hang(self) -> None:
        """An alive run that makes no progress until the process ends."""
        deadline = time.monotonic() + HANG_GIVE_UP_S
        while not self.exited.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        raise ProcessKilled()

    def hang_sync(self) -> None:
        self.exited.wait(HANG_GIVE_UP_S)
        raise ProcessKilled()


@pytest.fixture
def watchdog(harness, monkeypatch):
    stub = Watchdog()
    monkeypatch.setattr(harness.worker, "_exit_process", stub, raising=False)
    monkeypatch.setenv("CAPTURE_JOB_MAX_RUN_SECONDS", str(MAX_RUN_S))
    return stub


def _errors(caplog):
    return [r for r in caplog.records if r.levelno >= logging.ERROR and "max run time" in r.getMessage()]


@pytest.mark.asyncio
async def test_hung_legacy_run_ends_the_process_after_max_run_time(harness, watchdog, caplog):
    h = harness
    msg_id = h.dispatch()
    first = h.read("gpu-A")

    async def hung(_jid, _uid):
        await watchdog.hang()

    h.inference = hung
    started = time.monotonic()
    with caplog.at_level(logging.INFO), pytest.raises(ProcessKilled):
        await h.worker.process(*first, consumer_name="gpu-A")

    assert watchdog.codes == [EXIT_CODE]
    elapsed = watchdog.at[0] - started
    assert MAX_RUN_S <= elapsed < MAX_RUN_S + 1.0  # within a refresh interval of the limit
    [record] = _errors(caplog)
    text = record.getMessage()
    assert h.job_id in text and msg_id in text and "elapsed_s=" in text
    assert _heartbeat_threads() == []

    # The entry is no longer kept alive: after the idle time the restarted
    # worker (same CAPTURE_WORKER_NAME) or another consumer gets it back.
    await asyncio.sleep(PAST_IDLE_S)
    second = h.read("gpu-B")
    assert second is not None and second[0] == msg_id
    [entry] = h.pending()
    assert entry["times_delivered"] == 2

    h.inference = None  # the redelivery runs normally
    await h.worker.process(*second, consumer_name="gpu-B")
    assert h.paid_calls == [h.job_id, h.job_id]
    events = h.completions()
    assert len(events) == 1 and events[0]["attempt_count"] == "2"  # the hung run counted
    assert h.ingest_all() == [("result", True)]
    assert h.db_job().state == "complete"


@pytest.mark.asyncio
async def test_repeated_hangs_dead_letter_at_the_attempt_cap(harness, watchdog):
    """Each run ended by the watchdog counts as an attempt (#152), so a job that
    always hangs is dead-lettered without a third paid run."""
    h = harness
    msg_id = h.dispatch()

    async def hung(_jid, _uid):
        await watchdog.hang()

    h.inference = hung
    delivery = h.read("gpu-A")
    for consumer in ("gpu-A", "gpu-B"):  # attempts 1 and 2 of CAPTURE_JOB_MAX_ATTEMPTS=2
        watchdog.reset()
        with pytest.raises(ProcessKilled):
            await h.worker.process(*delivery, consumer_name=consumer)
        await asyncio.sleep(PAST_IDLE_S)
        delivery = h.read("gpu-B" if consumer == "gpu-A" else "gpu-A")
        assert delivery is not None and delivery[0] == msg_id

    await h.worker.process(*delivery, consumer_name="gpu-A")  # attempt 3: past the cap
    assert watchdog.codes == [EXIT_CODE, EXIT_CODE]
    assert h.paid_calls == [h.job_id, h.job_id]
    [event] = h.completions()
    assert event["event_type"] == "failure" and event["state"] == "dead_letter"
    assert event["attempt_count"] == "3"
    assert h.pending() == []
    assert h.ingest_all() == [("failure", True)]
    assert h.db_job().state == "dead_letter"


@pytest.mark.asyncio
async def test_hang_after_the_result_is_written_republishes_without_paying_again(
    harness, watchdog, monkeypatch,
):
    """A hang in the completion publish, after the hash is FINAL_COMPLETE: the
    redelivery republishes the written result (#153), with no second paid run."""
    h = harness
    msg_id = h.dispatch()
    first = h.read("gpu-A")
    publish = job_store.complete_capture_job
    calls: list[str] = []

    def hung_publish(*args, **kwargs):
        calls.append(args[1])
        if len(calls) == 1:
            watchdog.hang_sync()  # blocks the event loop, as a stuck socket would
        return publish(*args, **kwargs)

    monkeypatch.setattr(job_store, "complete_capture_job", hung_publish)
    with pytest.raises(ProcessKilled):
        await h.worker.process(*first, consumer_name="gpu-A")
    assert watchdog.codes == [EXIT_CODE]
    assert job_store.get_job(h.job_id)["status_final"] == job_store.FinalStatus.FINAL_COMPLETE
    assert h.completions() == []

    await asyncio.sleep(PAST_IDLE_S)
    second = h.read("gpu-A")  # the restarted worker
    assert second is not None and second[0] == msg_id
    await h.worker.process(*second, consumer_name="gpu-A")
    assert h.paid_calls == [h.job_id]
    [event] = h.completions()
    assert event["attempt_count"] == "1"
    assert h.pending() == []
    assert h.ingest_all() == [("result", True)]
    assert h.db_job().state == "complete"


@pytest.mark.asyncio
async def test_run_inside_max_run_time_is_not_ended(harness, watchdog):
    h = harness
    h.dispatch()
    first = h.read("gpu-A")

    async def short(_jid, _uid):
        await asyncio.sleep(MAX_RUN_S * 0.4)
        return _result()

    h.inference = short
    await h.worker.process(*first, consumer_name="gpu-A")
    await asyncio.sleep(MAX_RUN_S)  # the watchdog must not fire after the run ended
    assert watchdog.codes == []
    assert len(h.completions()) == 1
    assert h.pending() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["0", "-30"])
async def test_zero_or_negative_max_run_time_disables_the_watchdog(harness, watchdog, monkeypatch, caplog, value):
    h = harness
    monkeypatch.setenv("CAPTURE_JOB_MAX_RUN_SECONDS", value)
    h.dispatch()
    first = h.read("gpu-A")

    async def long_run(_jid, _uid):
        await asyncio.sleep(1.5)  # past the 0.6 s floor and past PAST_IDLE_S
        return _result()

    h.inference = long_run
    with caplog.at_level(logging.WARNING):
        await h.worker.process(*first, consumer_name="gpu-A")
    assert watchdog.codes == []
    assert len(h.completions()) == 1
    assert any(
        r.levelno == logging.WARNING and "CAPTURE_JOB_MAX_RUN_SECONDS" in r.getMessage()
        and "disabled" in r.getMessage()
        for r in caplog.records
    )


@pytest.mark.parametrize(
    ("value", "interval", "expected"),
    [
        (None, 10.0, 18000.0),    # unset: the default, 5 h
        ("", 10.0, 18000.0),
        ("7200", 10.0, 7200.0),
        ("1", 10.0, 30.0),        # floor: never under 3 refresh intervals
        ("29.5", 10.0, 30.0),
        ("0.5", 0.2, 0.6),        # the stream tests' scale
        ("junk", 10.0, 18000.0),  # unparseable: the default, not disabled
        ("inf", 10.0, 18000.0),
        ("nan", 10.0, 18000.0),
        ("0", 10.0, None),        # disabled
        ("-5", 10.0, None),
    ],
)
def test_max_run_time_setting(monkeypatch, value, interval, expected):
    worker = _load_capture_worker()
    if value is None:
        monkeypatch.delenv("CAPTURE_JOB_MAX_RUN_SECONDS", raising=False)
    else:
        monkeypatch.setenv("CAPTURE_JOB_MAX_RUN_SECONDS", value)
    got = worker._legacy_max_run_s(interval)
    if expected is None:
        assert got is None
    else:
        assert got == pytest.approx(expected)


def test_watchdog_exit_code_is_distinct():
    worker = _load_capture_worker()
    assert worker.CAPTURE_RUN_TIMEOUT_EXIT_CODE == EXIT_CODE
    assert EXIT_CODE not in (0, 1, 2)  # not a clean exit, an exception or SystemExit(str)


@pytest.mark.asyncio
async def test_v1_delivery_has_no_refresh_and_no_watchdog(monkeypatch):
    """v1 is unchanged: its claim CAS rejects a second delivery, so it runs
    without the legacy refresh thread and so without a max run time."""
    worker = _load_capture_worker()
    seen: list[str] = []

    class Forbidden:
        def __init__(self, *_a, **_k):
            raise AssertionError("v1 must not start the legacy refresh/watchdog")

    async def delivery(message_id, _payload, **_kwargs):
        seen.append(message_id)

    monkeypatch.setattr(worker, "_LegacyClaimRefresh", Forbidden)
    monkeypatch.setattr(worker, "_process_delivery", delivery)
    monkeypatch.setenv("CAPTURE_JOB_MAX_RUN_SECONDS", "1")
    await worker.process("1-0", {"execution_protocol": "capture_execution_v1", "job_id": "j"})
    assert seen == ["1-0"]


def test_compose_restarts_the_worker_and_matches_the_default():
    """The watchdog's exit is only safe if Docker brings the worker back."""
    import re
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[2] / "compose.gpu-worker.yml").read_text()
    assert re.search(r"^    restart: (unless-stopped|always|on-failure)\b", compose, re.M)
    match = re.search(r"CAPTURE_JOB_MAX_RUN_SECONDS: \$\{CAPTURE_JOB_MAX_RUN_SECONDS:-(\d+)\}", compose)
    assert match is not None
    worker = _load_capture_worker()
    assert float(match.group(1)) == worker.CAPTURE_JOB_MAX_RUN_SECONDS_DEFAULT
