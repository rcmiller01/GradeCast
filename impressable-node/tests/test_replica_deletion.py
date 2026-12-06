"""A deleted book leaves the Mac capture replica too, and the node can prove it.

The Mac pulls every captured book of one account (``CAPTURE_SYNC_USER_ID``) over the LAN with
``scripts/sync_capture_archive.py`` and keeps the photos, manifests, artifacts and the bundle under
``<replica>/submissions/<submission id>/``. Delete forever, the 30-day purge and account deletion
removed the node's copies only; the replica kept its own.

Now each of those deletes leaves a tombstone row (``capture_replica_deletions``): the submission id
and an opaque key of its owner, no account id, so the account sweep that follows cannot remove it.
The sync API serves the tombstones still waiting; the replica removes that submission's folder and
posts a receipt, which the node records on the tombstone (replica id, files removed, time).

Both sides run here for real: the app on SQLite in strict mode (``two_account_world``) and the sync
script, whose HTTP calls go to the app's test client instead of the LAN.
"""
import importlib.util
import json
import urllib.error
from pathlib import Path

import pytest

from app.models import db_models
from tests.two_account_world import build_world

TOKEN = "replica-test-token-" + "x" * 32
REPLICA = "mac-test-replica"


@pytest.fixture
def world(tmp_path, monkeypatch):
    return build_world(tmp_path / "node", monkeypatch)


@pytest.fixture
def replica(world, tmp_path, monkeypatch):
    """The Mac's sync script, pointed at the app and syncing Alice's books into ``tmp_path/replica``."""
    monkeypatch.setenv("CAPTURE_SYNC_TOKEN", TOKEN)
    monkeypatch.setenv("CAPTURE_SYNC_USER_ID", world.alice.sub)
    monkeypatch.setenv("CAPTURE_REPLICA_ID", REPLICA)
    path = Path(__file__).resolve().parents[1] / "scripts/sync_capture_archive.py"
    spec = importlib.util.spec_from_file_location("sync_capture_archive_replica_deletion", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    folder = tmp_path / "replica"
    monkeypatch.setattr(module, "BASE_URL", "http://127.0.0.1:5032")
    monkeypatch.setattr(module, "TOKEN", TOKEN)
    monkeypatch.setattr(module, "REPLICA_ID", REPLICA)
    monkeypatch.setattr(module, "REPLICA_DIR_RAW", str(folder))
    monkeypatch.setattr(module, "REPLICA_DIR", folder)

    def request(path, method="GET", payload=None):
        response = world.client.request(method, path, json=payload,
                                        headers={"Authorization": f"Bearer {TOKEN}"})
        if response.status_code >= 300:
            raise urllib.error.HTTPError(path, response.status_code, response.text[:300], {}, None)
        return response.content

    monkeypatch.setattr(module, "request", request)
    module.folder = folder
    return module


def held(replica, submission_id):
    root = replica.folder / "submissions" / submission_id
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()) if root.exists() else []


def tombstones(world):
    with world.factory() as db:
        return {row.submission_id: row for row in db.query(db_models.CaptureReplicaDeletion).all()}


def replicated(world, replica, who, name):
    """A graded book of ``who`` whose audit its owner finished (so it is a comic in the collection),
    synced to the Mac. Returns the book and its comic's id."""
    from app.services.capture_collection import sync_completed_capture_collection

    from datetime import datetime, timezone

    book = world.completed_review(who, name)
    with world.factory() as db:          # what finishing the audit does: the comic enters the collection
        db.query(db_models.CaptureAuditReview).filter_by(submission_id=book.id).one().completed_at = \
            datetime.now(timezone.utc)
        db.flush()
        item_id = sync_completed_capture_collection(db, world.store, submission_id=book.id, user_id=who.sub).id
        db.commit()
    assert replica.main() == 0
    assert any(path.startswith("originals/") for path in held(replica, book.id)), held(replica, book.id)
    with world.factory() as db:
        assert db.query(db_models.CaptureReplicationReceipt).filter_by(submission_id=book.id).count() == 1
    return book, item_id


def test_delete_forever_reaches_the_replica_and_the_node_records_its_receipt(world, replica):
    alice = world.alice
    book, item_id = replicated(world, replica, alice, "replica-forever-book")
    kept, _ = replicated(world, replica, alice, "replica-kept-book")
    kept_files = held(replica, kept.id)

    world.ok(alice, "POST", "/api/collection/delete", json={"ids": [item_id]})
    assert replica.main() == 0
    assert held(replica, book.id), "Recently deleted keeps the book: the replica keeps it too"
    assert tombstones(world) == {}

    assert world.ok(alice, "POST", "/api/collection/deleted/purge", json={"ids": [item_id]}).json() == {"purged": 1}
    waiting = tombstones(world)[book.id]
    assert waiting.confirmed_at is None and waiting.reason == "comic_deleted"

    assert replica.main() == 0
    assert held(replica, book.id) == []
    assert not (replica.folder / "submissions" / book.id).exists()
    assert held(replica, kept.id) == kept_files              # the other book is untouched
    done = tombstones(world)[book.id]
    assert done.replica_id == REPLICA and done.confirmed_at is not None and done.files_removed >= 4
    assert alice.sub not in repr(vars(done))                 # the tombstone names no account

    assert replica.main() == 0                               # nothing waits now: a second run is a no-op
    listing = world.client.get("/capture-sync/deletions", headers={"Authorization": f"Bearer {TOKEN}"})
    assert listing.status_code == 200 and listing.json() == {"deletions": []}


def test_the_daily_purge_reaches_the_replica(world, replica):
    from datetime import datetime, timedelta, timezone

    from app.services import recently_deleted

    book, item_id = replicated(world, replica, world.alice, "replica-expired-book")
    world.ok(world.alice, "POST", "/api/collection/delete", json={"ids": [item_id]})
    assert recently_deleted.purge_expired(datetime.now(timezone.utc) + timedelta(days=31)) >= 1   # the world has others
    assert replica.main() == 0
    assert held(replica, book.id) == []
    assert tombstones(world)[book.id].confirmed_at is not None


def test_account_deletion_reaches_the_replica(world, replica, monkeypatch):
    who = world.bob                                         # an ordinary account, synced to the Mac here
    monkeypatch.setenv("CAPTURE_SYNC_USER_ID", who.sub)
    books = [world.book(who, "gone-graded", "graded").id, world.book(who, "gone-failed", "failed").id]
    assert replica.main() == 0
    assert all(held(replica, sid) for sid in books)

    gone = world.call(who, "POST", "/api/auth/delete-account", json={"password": "correct horse"})
    assert gone.status_code == 200, gone.text[:300]
    waiting = tombstones(world)
    assert set(books) <= set(waiting) and {waiting[sid].reason for sid in books} == {"account_deleted"}

    assert replica.main() == 0
    assert [held(replica, sid) for sid in books] == [[], []]
    assert all(tombstones(world)[sid].confirmed_at is not None for sid in books)


def test_only_books_the_replica_may_hold_get_a_tombstone(world, replica):
    """Bob's books are never synced (the replica follows Alice), so deleting Bob leaves no tombstone."""
    bob_book = world.book(world.bob, "bob-never-synced", "graded")
    with world.factory() as db:
        from app.services import accounts
        from app.services.capture_object_store import get_capture_object_store

        accounts.delete_account(db, get_capture_object_store(), world.bob.sub)
    assert bob_book.id not in tombstones(world)


def test_a_receipt_is_refused_from_another_replica_or_for_another_owner(world, replica):
    book, item_id = replicated(world, replica, world.alice, "replica-guarded-book")
    world.ok(world.alice, "POST", "/api/collection/delete", json={"ids": [item_id]})
    world.ok(world.alice, "POST", "/api/collection/deleted/purge", json={"ids": [item_id]})
    deletion = world.client.get("/capture-sync/deletions", headers={"Authorization": f"Bearer {TOKEN}"}).json()
    [entry] = deletion["deletions"]
    assert entry["submission_id"] == book.id
    body = {"replica_id": "someone-else", "files_removed": 0, "verified_at": "2026-12-05T12:00:00Z"}
    wrong = world.client.post(entry["receipt_path"], json=body, headers={"Authorization": f"Bearer {TOKEN}"})
    assert wrong.status_code == 403
    no_token = world.client.post(entry["receipt_path"], json={**body, "replica_id": REPLICA})
    assert no_token.status_code == 401
    assert tombstones(world)[book.id].confirmed_at is None


def test_the_replica_refuses_a_submission_id_that_is_not_a_plain_id(world, replica, monkeypatch):
    outside = replica.folder.parent / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("not the replica's")
    posted = []

    def request(path, method="GET", payload=None):
        if method == "POST":
            posted.append(path)
            return b"{}"
        return json.dumps({"deletions": [{"deletion_id": "d1", "submission_id": "../../outside",
                                          "receipt_path": "/capture-sync/deletions/d1/receipt"}]}).encode()

    monkeypatch.setattr(replica, "request", request)
    with pytest.raises(RuntimeError, match="submission id"):
        replica.apply_deletions()
    assert (outside / "keep.txt").exists() and posted == []


# --- the watch (Robert, 5 Dec 2026: alert when a deletion waits for the Mac more than 24 hours) -----

def test_the_watch_alerts_when_a_deletion_waits_for_the_mac_more_than_a_day(world, replica, monkeypatch):
    from datetime import datetime, timedelta, timezone

    from app.services import alpha_watch

    monkeypatch.setattr(alpha_watch, "queue_state", lambda: {"redis_ok": True, "worker_silent_seconds": 1.0})
    book, item_id = replicated(world, replica, world.alice, "replica-watched-book")
    world.ok(world.alice, "POST", "/api/collection/delete", json={"ids": [item_id]})
    world.ok(world.alice, "POST", "/api/collection/deleted/purge", json={"ids": [item_id]})

    def stalled():
        with world.factory() as db:
            reading = alpha_watch.readings(db)
        return reading["replica_deletions"], [f for f in alpha_watch.findings(reading)
                                              if f.key == "replica_deletions_stalled"]

    waiting, found = stalled()
    assert waiting["unconfirmed"] == 1 and waiting["overdue"] == 0 and found == []   # a fresh one is not late

    with world.factory() as db:
        db.query(db_models.CaptureReplicaDeletion).filter_by(submission_id=book.id).one().deleted_at = \
            datetime.now(timezone.utc) - timedelta(hours=25)
        db.commit()
    waiting, found = stalled()
    assert waiting["overdue"] == 1 and 24.9 <= waiting["oldest_hours"] <= 25.1
    [finding] = found
    assert "1 deleted book" in finding.detail and "25 hours" in finding.detail
    assert book.id not in finding.detail and world.alice.sub not in finding.detail   # counts and times only

    assert replica.main() == 0                                                       # the Mac catches up
    waiting, found = stalled()
    assert waiting == {"unconfirmed": 0, "overdue": 0, "oldest_hours": None} and found == []


def test_the_day_is_the_default_and_the_owner_can_change_it(monkeypatch):
    from app.services import capture_replica_deletions

    assert capture_replica_deletions.overdue_after_hours() == 24.0
    monkeypatch.setenv("WATCH_REPLICA_DELETION_HOURS", "48")
    assert capture_replica_deletions.overdue_after_hours() == 48.0
