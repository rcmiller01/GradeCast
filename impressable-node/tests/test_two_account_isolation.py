"""Two accounts, zero crossings (alpha plan M1.4).

Alice and Bob are two ordinary accounts on the real app in strict mode, with real tokens and real data
(``two_account_world.py``). Every one of the routes an ordinary account can reach is tried by the wrong
account, and each test fails on a single unauthorised read or write:

- A route that names a record by id (a book, a photo, a job, a review, a collection item): Bob sends a
  request that is valid in every way except that the record is Alice's. He must get "not found", the
  same answer as for an id that does not exist, nothing of Alice's may appear in the answer, and
  nothing in the database or the photo store may change. Then Alice sends the very same request and it
  works, which proves the request was a real one.
- A route that lists the caller's own records: each account sees its own and nothing of the other's.
- A route that acts on the caller's own records: Bob's use of it changes nothing of Alice's.
- A route that takes ids in its body: Alice's ids in Bob's request do nothing.

Each of Bob's requests is sent twice, once plainly and once also claiming to be Alice (an ``X-User-Id``
header and a ``user_id`` parameter), and Alice's ids are tried combined with Bob's own records.

``test_every_route_an_ordinary_account_can_reach_has_a_case`` fails when a route is added to the
ordinary-account surface without a case here.
"""
import json
import re
from uuid import uuid4

import pytest
from fastapi.routing import APIRoute

from app.core import route_policy
from app.models import db_models
from tests.two_account_world import build_world, photos_for

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    from types import SimpleNamespace

    from app.api import routes_account_settings
    from app.services import gcd_lookup

    patch = pytest.MonkeyPatch()
    try:
        # The comics catalogue is shared reference data in another database; stand in for it.
        patch.setattr(routes_account_settings, "gcd_search", lambda query, issue_number: [])
        patch.setattr(gcd_lookup, "get_gcd_service", lambda: SimpleNamespace(match_comic=lambda *args, **kwargs: None))
        yield build_world(tmp_path_factory.mktemp("two-accounts"), patch)
    finally:
        patch.undo()


# --- what is compared ----------------------------------------------------------------------------

def snapshot(world, visitor):
    """Every database row and every stored file that does not belong to ``visitor``."""
    from app.services.capture_intake import _opaque_user_key

    theirs = {visitor.sub, visitor.db_id}
    rows = {}
    with world.engine.connect() as connection:
        for table in db_models.Base.metadata.sorted_tables:
            names = [column.name for column in table.columns]
            kept = []
            for values in connection.execute(table.select()):
                row = dict(zip(names, values))
                if row.get("user_id") in theirs or (table.name == "users" and row.get("id") == visitor.db_id):
                    continue
                kept.append(repr(sorted((name, repr(value)) for name, value in row.items())))
            rows[table.name] = sorted(kept)
    own_files = f"users/{_opaque_user_key(visitor.sub)}/"
    files = sorted((path.relative_to(world.store.objects_dir).as_posix(), path.stat().st_size)
                   for path in world.store.objects_dir.rglob("*") if path.is_file())
    return rows, [entry for entry in files if not entry[0].startswith(own_files)]


def changed(before, after):
    """A short description of what differs between two snapshots, for the failure message."""
    tables = [f"{name}: {len(set(after[0][name]) ^ set(before[0][name]))} row(s) differ"
              for name in before[0] if before[0][name] != after[0][name]]
    files = sorted(set(before[1]) ^ set(after[1]))
    return tables + [f"file {path}" for path, _size in files]


def send(world, who, method, spec, claiming=None):
    spec = dict(spec)
    path, headers = spec.pop("path"), {}
    if claiming is not None:
        headers = {"X-User-Id": claiming.sub, "X-Forwarded-User": claiming.sub}
        spec["params"] = {**(spec.get("params") or {}), "user_id": claiming.sub}
    return world.call(who, method, path, headers=headers, **spec)


def with_guessed_ids(spec):
    """The same request with every id replaced by a random one."""
    def swap(value):
        if isinstance(value, str):
            return UUID.sub(lambda _match: str(uuid4()), value)
        if isinstance(value, dict):
            return {key: swap(item) for key, item in value.items()}
        if isinstance(value, list):
            return [swap(item) for item in value]
        return value

    return {key: (value if key == "files" else swap(value)) for key, value in spec.items()}


def leaked(response, owner, spec):
    """Anything of ``owner``'s in the answer that the caller did not put in the request himself."""
    sent = json.dumps({key: value for key, value in spec.items() if key != "files"}, default=str)
    text = response.content.decode("latin-1")
    found = [secret for secret in owner.secrets if secret in text and secret not in sent]
    if response.content in photos_for(owner.name).values():
        found.append("a photo")
    return found


def answer(response):
    try:
        return response.status_code, response.json()
    except ValueError:
        return response.status_code, response.content


def refuse_then_allow(world, method, make_spec, owner=None, visitor=None):
    owner, visitor = owner or world.alice, visitor or world.bob
    spec = make_spec(world, owner)
    before = snapshot(world, visitor)
    refusals = []
    for claiming in (None, owner):
        refusal = send(world, visitor, method, spec, claiming)
        assert refusal.status_code == 404, (method, spec["path"], refusal.status_code, refusal.text[:300])
        assert leaked(refusal, owner, spec) == []
        refusals.append(answer(refusal))
    guess = send(world, visitor, method, with_guessed_ids(spec))
    assert answer(guess) == refusals[0], "an id that exists must be answered like one that does not"
    assert changed(before, snapshot(world, visitor)) == []
    allowed = send(world, owner, method, spec)
    assert allowed.status_code < 300, (method, spec["path"], allowed.status_code, allowed.text[:300])
    return allowed


# --- routes that name a record by id --------------------------------------------------------------

def _photo(who, kind="back_flat"):
    return {"file": ("capture.jpg", photos_for(who.name)[kind], "image/jpeg")}


def _event():
    return {"events": [{"event_id": f"event-{uuid4().hex}", "sequence": 0, "event_type": "capture_started", "payload": {}}]}


def _name():
    return f"book-{uuid4().hex[:10]}"


CAPTURE = "/capture-submissions"
COLLECTION = "/api/collection"
BY_ID = {
    ("GET", CAPTURE + "/{submission_id}"):
        lambda w, o: {"path": f"{CAPTURE}/{o.graded.id}"},
    ("GET", CAPTURE + "/jobs/{job_id}"):
        lambda w, o: {"path": f"{CAPTURE}/jobs/{o.graded.job}"},
    ("GET", CAPTURE + "/{submission_id}/assets/{asset_id}"):
        lambda w, o: {"path": f"{CAPTURE}/{o.graded.id}/assets/{o.graded.assets['front_flat']}"},
    ("GET", CAPTURE + "/{submission_id}/assets/{asset_id}/thumbnail"):
        lambda w, o: {"path": f"{CAPTURE}/{o.graded.id}/assets/{o.graded.assets['front_flat']}/thumbnail"},
    ("GET", CAPTURE + "/{submission_id}/audit-package"):
        lambda w, o: {"path": f"{CAPTURE}/{o.graded.id}/audit-package"},
    ("GET", CAPTURE + "/{submission_id}/retake-plan"):
        lambda w, o: {"path": f"{CAPTURE}/{o.blurred.id}/retake-plan", "params": {"job_id": o.blurred.job}},
    ("PUT", CAPTURE + "/{submission_id}/identity"):
        lambda w, o: {"path": f"{CAPTURE}/{o.graded.id}/identity", "json": {"title": "Renamed By Someone", "issue_number": "1"}},
    ("GET", CAPTURE + "/{submission_id}/result"):
        lambda w, o: {"path": f"{CAPTURE}/{o.graded.id}/result"},
    ("POST", CAPTURE + "/{submission_id}/result"):
        lambda w, o: {"path": f"{CAPTURE}/{o.graded.id}/result"},
    ("POST", CAPTURE + "/{submission_id}/problem-report"):       # a report about the other account's comic (M2.11)
        lambda w, o: {"path": f"{CAPTURE}/{o.graded.id}/problem-report",
                      "json": {"category": "other", "message": "Not my comic.", "client_report_id": f"report-{uuid4().hex}"}},
    ("GET", CAPTURE + "/{submission_id}/review"):
        lambda w, o: {"path": f"{CAPTURE}/{o.graded.id}/review"},
    ("PUT", CAPTURE + "/{submission_id}/review"):
        lambda w, o: {"path": f"{CAPTURE}/{o.graded.id}/review", "json": w.review_body(o, o.graded.id)},
    ("POST", CAPTURE + "/{submission_id}/review/reopen"):      # Bob cannot reopen Alice's locked audit
        lambda w, o: {"path": f"{CAPTURE}/{w.completed_review(o, _name()).id}/review/reopen"},
    ("POST", CAPTURE + "/{submission_id}/queue/remove"):        # Bob cannot take Alice's comic off her queue
        lambda w, o: {"path": f"{CAPTURE}/{w.book(o, _name(), 'graded').id}/queue/remove"},
    ("POST", CAPTURE + "/{submission_id}/grade-again"):        # nor grade her comic again on anyone's key
        lambda w, o: {"path": f"{CAPTURE}/{w.book(o, _name(), 'graded').id}/grade-again"},
    ("POST", CAPTURE + "/{submission_id}/lock-in"):             # nor lock in her graded comic
        lambda w, o: {"path": f"{CAPTURE}/{w.graded_result(o, _name()).id}/lock-in"},
    ("POST", CAPTURE + "/{submission_id}/queue/put-back"):      # nor put back one she removed
        lambda w, o: {"path": f"{CAPTURE}/{w.removed_from_queue(o, _name()).id}/queue/put-back"},
    ("PUT", CAPTURE + "/{submission_id}/slots/{slot}"):
        lambda w, o: {"path": f"{CAPTURE}/{w.book(o, _name(), 'draft').id}/slots/back_flat",
                      "data": {"client_asset_id": f"asset-{uuid4().hex}"}, "files": _photo(o)},
    ("POST", CAPTURE + "/{submission_id}/complete"):
        lambda w, o: {"path": f"{CAPTURE}/{w.book(o, _name(), 'ready').id}/complete"},
    ("POST", CAPTURE + "/{submission_id}/events:batch"):
        lambda w, o: {"path": f"{CAPTURE}/{w.book(o, _name(), 'draft').id}/events:batch", "json": _event()},
    ("POST", CAPTURE + "/{submission_id}/retake-plan:begin"):
        lambda w, o: (lambda book: {"path": f"{CAPTURE}/{book.id}/retake-plan:begin",
                                    "json": {"source_job_id": book.job}})(w.book(o, _name(), "blurred")),
    ("POST", CAPTURE + "/{submission_id}/retake-plan:complete"):
        lambda w, o: (lambda book: {"path": f"{CAPTURE}/{book.id}/retake-plan:complete",
                                    "json": {"plan_id": book.plan["plan_id"], "plan_hash": book.plan["plan_hash"]}}
                      )(w.book(o, _name(), "retaking")),
    ("POST", CAPTURE + "/jobs/{job_id}/retry"):
        lambda w, o: {"path": f"{CAPTURE}/jobs/{w.book(o, _name(), 'failed').job}/retry", "json": {}},
    ("GET", COLLECTION + "/{item_id}"):
        lambda w, o: {"path": f"{COLLECTION}/{o.owned}"},
    ("PUT", COLLECTION + "/{item_id}"):
        lambda w, o: {"path": f"{COLLECTION}/{w.item(o, 'Edited')}", "json": {"notes": "edited"}},
    ("DELETE", COLLECTION + "/{item_id}"):
        lambda w, o: {"path": f"{COLLECTION}/{w.item(o, 'Removed')}"},
    ("PATCH", COLLECTION + "/{item_id}"):
        lambda w, o: {"path": f"{COLLECTION}/{w.item(o, 'Patched')}", "json": {"fields": {"notes": "patched"}}},
    ("PUT", COLLECTION + "/{item_id}/owned-details"):
        lambda w, o: {"path": f"{COLLECTION}/{w.item(o, 'Bought')}/owned-details", "json": {"acquisition_cost": 12.5}},
    ("PUT", COLLECTION + "/{item_id}/wishlist-details"):
        lambda w, o: {"path": f"{COLLECTION}/{w.item(o, 'Wanted', state='wishlist')}/wishlist-details", "json": {"priority": 3}},
    ("POST", COLLECTION + "/{item_id}/transition/owned"):
        lambda w, o: {"path": f"{COLLECTION}/{w.item(o, 'Found', state='wishlist')}/transition/owned",
                      "params": {"acquisition_cost": 5}},
    ("POST", COLLECTION + "/{item_id}/transition/disposed"):
        lambda w, o: {"path": f"{COLLECTION}/{w.item(o, 'Sold')}/transition/disposed", "params": {"sale_price": 9}},
}


@pytest.mark.parametrize("route", sorted(BY_ID), ids=lambda route: " ".join(route))
def test_another_accounts_record_is_not_found_and_untouched(world, route):
    refuse_then_allow(world, route[0], BY_ID[route])


# --- routes that list the caller's own records ----------------------------------------------------

LISTS = {   # route -> (request, something of the viewer's own that the answer must contain, or None)
    ("GET", "/api/auth/me"): lambda w, v: ({"path": "/api/auth/me"}, v.email),
    ("GET", COLLECTION + "/"): lambda w, v: ({"path": f"{COLLECTION}/"}, v.owned),
    ("GET", COLLECTION + "/changes"): lambda w, v: ({"path": f"{COLLECTION}/changes"}, v.owned),
    ("GET", COLLECTION + "/deleted"): lambda w, v: ({"path": f"{COLLECTION}/deleted"}, w.deleted_item(v, "Binned")),
    ("GET", COLLECTION + "/portfolio"): lambda w, v: ({"path": f"{COLLECTION}/portfolio"}, None),
    ("GET", COLLECTION + "/stats"): lambda w, v: ({"path": f"{COLLECTION}/stats"}, None),
    ("GET", COLLECTION + "/sync-mode"): lambda w, v: ({"path": f"{COLLECTION}/sync-mode"}, None),
    ("GET", "/api/export/csv"): lambda w, v: ({"path": "/api/export/csv"}, v.owned),
    ("GET", "/api/export/json"): lambda w, v: ({"path": "/api/export/json"}, v.owned),
    ("GET", "/account-settings/capabilities"): lambda w, v: ({"path": "/account-settings/capabilities"}, None),
    ("GET", "/account-settings/entitlement"): lambda w, v: ({"path": "/account-settings/entitlement"}, None),
    ("GET", "/account-settings/gcd-search"):
        lambda w, v: ({"path": "/account-settings/gcd-search", "params": {"query": "Detective"}}, None),
    ("GET", "/account-settings/openrouter"): lambda w, v: ({"path": "/account-settings/openrouter"}, None),
    ("GET", "/account-settings/result-email"): lambda w, v: ({"path": "/account-settings/result-email"}, None),
    ("GET", "/account-settings/training-choice"): lambda w, v: ({"path": "/account-settings/training-choice"}, None),
    ("GET", CAPTURE): lambda w, v: ({"path": CAPTURE, "params": {"client_submission_id": v.graded.name}}, v.graded.id),
    ("GET", CAPTURE + "/audit-ready"): lambda w, v: ({"path": f"{CAPTURE}/audit-ready"}, v.graded.id),
    ("GET", CAPTURE + "/audit-queue"): lambda w, v: ({"path": f"{CAPTURE}/audit-queue", "params": {"state": "all"}}, v.graded.id),
    ("GET", CAPTURE + "/latest-job"): lambda w, v: ({"path": f"{CAPTURE}/latest-job"}, None),
    ("GET", CAPTURE + "/retake-plans/pending"):
        lambda w, v: ({"path": f"{CAPTURE}/retake-plans/pending"}, v.retaking.plan["plan_id"]),
}


@pytest.mark.parametrize("route", sorted(LISTS), ids=lambda route: " ".join(route))
def test_a_list_shows_the_callers_own_records_and_nothing_of_the_other_accounts(world, route):
    for viewer, other in ((world.bob, world.alice), (world.alice, world.bob)):
        spec, own = LISTS[route](world, viewer)
        for claiming in (None, other):
            response = send(world, viewer, route[0], spec, claiming)
            assert response.status_code == 200, (route, viewer.name, response.status_code, response.text[:300])
            assert leaked(response, other, spec) == [], (route, viewer.name)
            assert own is None or own in response.text, (route, viewer.name, "its own record is missing")


# --- routes that act on the caller's own records --------------------------------------------------

OWN = {
    ("POST", "/api/auth/logout-all"): lambda w, v, o: {"path": "/api/auth/logout-all"},
    ("DELETE", COLLECTION + "/deleted"): lambda w, v, o: {"path": f"{COLLECTION}/deleted"},
    ("POST", COLLECTION + "/"):       # the body names the other account; it must be ignored
        lambda w, v, o: {"path": f"{COLLECTION}/", "json": {"title": f"{v.name.upper()}-ONLY Added", "issue_number": "2",
                                                            "user_id": o.sub}},
    ("POST", COLLECTION + "/wantlist"):       # the body names the other account; it must be ignored
        lambda w, v, o: {"path": f"{COLLECTION}/wantlist", "json": {"title": f"{v.name.upper()}-ONLY Wanted", "issue_number": "7",
                                                                    "user_id": o.sub}},
    ("POST", COLLECTION + "/quick-add"):
        lambda w, v, o: {"path": f"{COLLECTION}/quick-add", "params": {"title": f"{v.name.upper()}-ONLY Quick", "issue_number": "3"}},
    ("DELETE", "/account-settings/openrouter"): lambda w, v, o: {"path": "/account-settings/openrouter"},
    ("POST", "/account-settings/openrouter/check"):     # checks the caller's own stored key, never the other account's
        lambda w, v, o: (w.ok(v, "PUT", "/account-settings/openrouter", json={"key": v.key}),
                         {"path": "/account-settings/openrouter/check"})[1],
    ("PUT", "/account-settings/openrouter"):
        lambda w, v, o: {"path": "/account-settings/openrouter", "json": {"key": v.key}},
    ("PUT", "/account-settings/result-email"):         # the body names the other account; it must be ignored
        lambda w, v, o: {"path": "/account-settings/result-email", "json": {"enabled": False, "user_id": o.sub}},
    ("PUT", "/account-settings/training-choice"):      # the body names the other account; it must be ignored
        lambda w, v, o: {"path": "/account-settings/training-choice", "json": {"opted_in": True, "user_id": o.sub}},
    ("POST", CAPTURE):                # the other account's own submission name; it must make a new, separate book
        lambda w, v, o: {"path": CAPTURE, "json": {"client_submission_id": o.graded.name}},
    ("POST", CAPTURE + "/quality-check"):
        lambda w, v, o: {"path": f"{CAPTURE}/quality-check", "data": {"view": "front_flat"}, "files": _photo(v, "front_flat")},
}


@pytest.mark.parametrize("route", sorted(OWN), ids=lambda route: " ".join(route))
def test_acting_on_your_own_records_changes_nothing_of_the_other_accounts(world, route):
    visitor, owner = world.bob, world.alice
    spec = OWN[route](world, visitor, owner)
    before = snapshot(world, visitor)
    for claiming in (None, owner):
        response = send(world, visitor, route[0], spec, claiming)
        assert response.status_code < 300, (route, response.status_code, response.text[:300])
        assert leaked(response, owner, spec) == []
        if route == ("POST", "/api/auth/logout-all"):        # it ended the caller's own sessions
            world.sign_in_again(visitor)
    assert changed(before, snapshot(world, visitor)) == []


def test_signing_out_everywhere_leaves_the_other_account_signed_in(world):
    from app.services import local_auth_service

    assert send(world, world.bob, "POST", {"path": "/api/auth/logout-all"}, claiming=world.alice).status_code == 200
    with world.factory() as db:
        revoked = {who.name: db.query(db_models.RefreshToken).filter_by(
            token_hash=local_auth_service.hash_token(who.refresh)).one().revoked_at is not None
            for who in (world.alice, world.bob)}
    assert revoked == {"alice": False, "bob": True}
    assert send(world, world.bob, "GET", {"path": "/api/auth/me"}).status_code == 401
    assert send(world, world.alice, "GET", {"path": "/api/auth/me"}).json()["email"] == world.alice.email
    world.sign_in_again(world.bob)


# --- routes that take ids in the body -------------------------------------------------------------

def _ops(*ops):
    return {"path": f"{COLLECTION}/ops", "json": {"ops": [{"op_id": uuid4().hex, **op} for op in ops]}}


BULK = {
    ("POST", COLLECTION + "/delete"): lambda w, o: {"path": f"{COLLECTION}/delete", "json": {"ids": [w.item(o, "Kept")]}},
    ("POST", COLLECTION + "/deleted/restore"):
        lambda w, o: {"path": f"{COLLECTION}/deleted/restore", "json": {"ids": [w.deleted_item(o, "Stays deleted")]}},
    ("POST", COLLECTION + "/deleted/purge"):
        lambda w, o: {"path": f"{COLLECTION}/deleted/purge", "json": {"ids": [w.deleted_item(o, "Stays recoverable")]}},
    ("POST", COLLECTION + "/ops"):
        lambda w, o: _ops({"type": "delete", "item_id": w.item(o, "Op delete")},
                          {"type": "edit", "item_id": w.item(o, "Op edit"), "fields": {"notes": "taken over"}},
                          {"type": "restore", "item_id": w.deleted_item(o, "Op restore")},
                          {"type": "purge", "ids": [w.deleted_item(o, "Op purge")]},
                          {"type": "create", "item_id": w.item(o, "Op create"),
                           "fields": {"title": "Overwritten", "issue_number": "9"}}),
}


@pytest.mark.parametrize("route", sorted(BULK), ids=lambda route: " ".join(route))
def test_another_accounts_ids_in_the_body_do_nothing(world, route):
    visitor, owner = world.bob, world.alice
    spec = BULK[route](world, owner)
    before = snapshot(world, visitor)
    for claiming in (None, owner):
        response = send(world, visitor, route[0], spec, claiming)
        assert response.status_code < 500, (route, response.status_code, response.text[:300])
        assert leaked(response, owner, spec) == []
    assert changed(before, snapshot(world, visitor)) == []
    allowed = send(world, owner, route[0], spec)                 # the same body is a real request for its owner
    assert allowed.status_code == 200, (route, allowed.status_code, allowed.text[:300])
    assert changed(before, snapshot(world, visitor)) != []


# --- the other account's ids combined with the caller's own records --------------------------------

def test_another_accounts_ids_do_not_work_inside_your_own_records(world):
    alice, bob = world.alice, world.bob
    retaking = world.book(bob, _name(), "retaking")
    draft = world.book(bob, _name(), "draft")
    attempts = {
        "her photo under his book": ("GET", {"path": f"{CAPTURE}/{bob.graded.id}/assets/{alice.graded.assets['front_flat']}"}),
        "her thumbnail under his book": ("GET", {"path": f"{CAPTURE}/{bob.graded.id}/assets/{alice.graded.assets['front_flat']}/thumbnail"}),
        "her failed job for his retake plan": ("GET", {"path": f"{CAPTURE}/{bob.blurred.id}/retake-plan", "params": {"job_id": alice.blurred.job}}),
        "her job to start his retake": ("POST", {"path": f"{CAPTURE}/{bob.blurred.id}/retake-plan:begin", "json": {"source_job_id": alice.blurred.job}}),
        "her plan to finish his retake": ("POST", {"path": f"{CAPTURE}/{retaking.id}/retake-plan:complete",
                                                   "json": {"plan_id": alice.retaking.plan["plan_id"], "plan_hash": alice.retaking.plan["plan_hash"]}}),
        "her plan on his upload": ("PUT", {"path": f"{CAPTURE}/{draft.id}/slots/back_flat", "files": _photo(bob),
                                           "data": {"client_asset_id": f"asset-{uuid4().hex}", "retake_plan_id": alice.retaking.plan["plan_id"]}}),
        "her job in his review": ("PUT", {"path": f"{CAPTURE}/{bob.graded.id}/review",
                                          "json": {**world.review_body(bob, bob.graded.id), "job_id": alice.graded.job}}),
        "her review cases in his review": ("PUT", {"path": f"{CAPTURE}/{bob.graded.id}/review",
                                                   "json": {**world.review_body(bob, bob.graded.id),
                                                            "cases": world.review_body(alice, alice.graded.id)["cases"]}}),
    }
    before = snapshot(world, bob)
    for what, (method, spec) in attempts.items():
        response = send(world, bob, method, spec)
        assert 400 <= response.status_code < 500, (what, response.status_code, response.text[:300])
        assert leaked(response, alice, spec) == [], what
    assert changed(before, snapshot(world, bob)) == []


def test_names_the_other_account_chose_do_not_reach_its_records(world):
    """Ids the client makes up. A submission name is scoped to the account, so Alice's name gives Bob a
    new, separate book. An event id is unique across all accounts: reusing Alice's is refused with the
    same answer as an unknown submission, says nothing about her record and changes nothing."""
    alice, bob = world.alice, world.bob
    before = snapshot(world, bob)
    lookup = {"path": CAPTURE, "params": {"client_submission_id": alice.draft.name}}
    assert send(world, bob, "GET", lookup).json() == {**lookup["params"], "submission_id": None}
    made = send(world, bob, "POST", {"path": CAPTURE, "json": {"client_submission_id": alice.draft.name}})
    assert made.status_code == 201 and made.json()["submission_id"] != alice.draft.id
    mine = made.json()["submission_id"]
    assert send(world, bob, "GET", lookup).json() == {**lookup["params"], "submission_id": mine}
    assert send(world, alice, "GET", lookup).json() == {**lookup["params"], "submission_id": alice.draft.id}
    spec = {"path": f"{CAPTURE}/{mine}/events:batch", "json": {"events": [
        {"event_id": "alice-event-1", "sequence": 0, "event_type": "capture_started", "payload": {}}]}}
    collision = send(world, bob, "POST", spec)
    unknown = send(world, bob, "POST", {**spec, "path": f"{CAPTURE}/{uuid4()}/events:batch"})
    assert answer(collision) == answer(unknown) == (404, {"detail": "submission not found"})
    assert leaked(collision, alice, spec) == []
    assert changed(before, snapshot(world, bob)) == []


# --- a book started by one account cannot be continued by another ---------------------------------

def test_a_book_started_by_one_account_cannot_be_continued_by_the_other(world):
    alice, bob = world.alice, world.bob
    book = world.ok(alice, "POST", CAPTURE, json={"client_submission_id": _name()}).json()["submission_id"]
    step = lambda who, method, path, **kw: world.call(who, method, f"{CAPTURE}/{book}{path}", **kw)
    upload = lambda who, slot: step(who, "PUT", f"/slots/{slot}", files=_photo(who, slot),
                                    data={"client_asset_id": f"asset-{uuid4().hex}"})
    assert upload(bob, "front_flat").status_code == 404           # Bob cannot add a photo to it
    assert upload(alice, "front_flat").status_code < 300
    assert upload(bob, "back_flat").status_code == 404
    assert step(bob, "POST", "/complete").status_code == 404       # nor submit it half done
    assert upload(alice, "back_flat").status_code < 300
    assert step(bob, "POST", "/complete").status_code == 404       # nor submit it complete
    job = step(alice, "POST", "/complete").json()["job_id"]
    assert world.call(bob, "GET", f"{CAPTURE}/jobs/{job}").status_code == 404
    world.deliver(job, comic="ALICE-ONLY continued comic")
    for path in ("", "/audit-package", "/review"):
        assert step(bob, "GET", path).status_code == 404
        assert step(alice, "GET", path).status_code == 200
    with world.factory() as db:                                    # and every row of it is still Alice's
        assert db.get(db_models.CaptureSubmission, book).user_id == alice.sub
        for model in (db_models.CaptureAsset, db_models.CaptureJob, db_models.CaptureArtifact,
                      db_models.PremiumGradeRecord):
            owners = {row.user_id for row in db.query(model).filter_by(submission_id=book)}
            assert owners == {alice.sub}, (model.__name__, owners)


def test_a_request_without_a_token_cannot_borrow_an_account(world):
    alice = world.alice
    for headers in ({"X-User-Id": alice.sub}, {"Authorization": "Bearer not-a-token", "X-User-Id": alice.sub},
                    {"Authorization": f"Bearer {alice.token[:-4]}AAAA"}):
        for path in (f"{CAPTURE}/{alice.graded.id}", f"{COLLECTION}/", "/account-settings/openrouter", "/api/auth/me"):
            response = world.client.get(path, headers=headers)
            assert response.status_code == 401, (headers.keys(), path, response.status_code)
            assert leaked(response, alice, {"path": path}) == []


# --- nothing is left out --------------------------------------------------------------------------

# Deleting an account ends it, so it cannot share this module's two accounts. It has its own test.
TESTED_ELSEWHERE = {
    ("POST", "/api/auth/delete-account"):
        "test_accounts.py::test_deleting_an_account_removes_everything_of_it_and_nothing_else",
    # PriceCharting values answer only accounts listed in PRICECHARTING_VIEWER_IDS, which this module's
    # world does not set; the two-account cases are there.
    **{key: "test_market_values.py::test_a_listed_account_cannot_reach_another_accounts_comic" for key in (
        ("GET", "/api/collection/{item_id}/market-value"),
        ("POST", "/api/collection/{item_id}/market-value/search"),
        ("PUT", "/api/collection/{item_id}/market-value/match"),
        ("POST", "/api/collection/{item_id}/market-value/refresh"),
        ("GET", "/api/collection/market-values"))},
    ("GET", "/api/collection/{item_id}/front-cover"):
        "test_market_values.py::test_the_owner_sees_the_front_photo_of_their_comic_and_nobody_else_does",
}


def test_every_route_an_ordinary_account_can_reach_has_a_case(world):
    from app.main import app

    reachable = {(method, route.path) for route in app.routes if isinstance(route, APIRoute)
                 for method in route.methods - {"HEAD", "OPTIONS"}
                 if route_policy.classify(method, route.path) == "user"}
    covered = set(BY_ID) | set(LISTS) | set(OWN) | set(BULK) | set(TESTED_ELSEWHERE)
    assert reachable - covered == set(), "a route ordinary accounts can reach has no isolation case"
    assert covered - reachable == set(), "a case names a route that no longer exists"
    assert len(reachable) == 74
