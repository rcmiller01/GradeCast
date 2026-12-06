"""The wantlist on the server, with sign-in (alpha plan M2.5, gap G5, decision D10).

On 10 Nov 2026 the wantlist was three unconnected things: a list in the web browser's own database, an
always-empty screen on the phone, and ``/wantlist`` on the server, which is an older deal-alert
feature held in memory with no sign-in. None of them could show a wanted comic on a second device.

The wantlist is now part of the account's own collection: a comic in the state ``wishlist``. That
store is already per account, already tested for isolation, and already what the phone's change feed
reads, so a wanted comic added on one device is there on the others.

- ``POST /api/collection/wantlist`` adds a wanted comic. The same issue added again, from the same or
  another device, is the same entry.
- It is listed with ``GET /api/collection/?state=wishlist``, removed like any comic (30 days in
  Recently deleted) and moved into the collection with the ordinary edit (``state: owned``).
"""
import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.two_account_world import build_world

COLLECTION = "/api/collection"
ASM300 = {"title": "The Amazing Spider-Man", "issue_number": "300", "publisher": "Marvel", "year": 1988, "gcd_issue_id": 44700}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    try:
        yield build_world(tmp_path_factory.mktemp("wantlist"), patch)
    finally:
        patch.undo()


def want(world, who, **comic):
    return world.call(who, "POST", f"{COLLECTION}/wantlist", json=comic)


def wanted(world, who):
    return world.ok(who, "GET", f"{COLLECTION}/", params={"state": "wishlist", "limit": 1000}).json()["items"]


def ids(rows):
    return {row["id"] for row in rows}


def test_a_wanted_comic_is_saved_to_the_account_and_listed_for_it_only(world):
    response = want(world, world.alice, **ASM300, variant="Newsstand", notes="9.0 or better")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["created"] is True
    item = body["item"]
    assert item["state"] == "wishlist" and item["title"] == "The Amazing Spider-Man" and item["issue_number"] == "300"
    assert (item["publisher"], item["year"], item["variant"], item["gcd_issue_id"]) == ("Marvel", 1988, "Newsstand", 44700)
    assert item["notes"] == "9.0 or better" and item["grade"] is None
    assert item["id"] in ids(wanted(world, world.alice))
    assert item["id"] not in ids(wanted(world, world.bob))
    assert world.call(world.bob, "GET", f"{COLLECTION}/{item['id']}").status_code == 404


def test_the_same_issue_added_again_is_the_same_entry(world):
    first = want(world, world.alice, **{**ASM300, "gcd_issue_id": 50001}).json()
    again = want(world, world.alice, **{**ASM300, "gcd_issue_id": 50001, "title": "Amazing Spider-Man, The"}).json()
    assert (first["created"], again["created"]) == (True, False)
    assert again["item"]["id"] == first["item"]["id"]
    assert again["item"]["title"] == "The Amazing Spider-Man"               # the entry is as it was first saved

    # With no catalogue number, the title, issue and edition say whether it is the same comic.
    typed = want(world, world.alice, title="Detective Comics", issue_number="27").json()
    retyped = want(world, world.alice, title="  detective   COMICS ", issue_number="27").json()
    assert (typed["created"], retyped["created"]) == (True, False) and retyped["item"]["id"] == typed["item"]["id"]
    rows = wanted(world, world.alice)
    assert sum(row["gcd_issue_id"] == 50001 for row in rows) == 1
    assert sum(row["title"] == "Detective Comics" for row in rows) == 1


def test_another_edition_or_another_account_gets_its_own_entry(world):
    plain = want(world, world.alice, title="Action Comics", issue_number="1").json()
    reprint = want(world, world.alice, title="Action Comics", issue_number="1", variant="1988 reprint").json()
    other_issue = want(world, world.alice, title="Action Comics", issue_number="2").json()
    assert reprint["created"] and other_issue["created"]
    assert len({plain["item"]["id"], reprint["item"]["id"], other_issue["item"]["id"]}) == 3
    theirs = want(world, world.bob, **{**ASM300, "gcd_issue_id": 50001}).json()
    assert theirs["created"] is True                                        # bob's own, not alice's entry
    assert theirs["item"]["id"] not in ids(wanted(world, world.alice))


def test_a_comic_already_owned_can_still_be_wanted(world):
    owned = world.ok(world.alice, "POST", f"{COLLECTION}/", json={"title": "Batman", "issue_number": "404", "gcd_issue_id": 60001}).json()["item"]
    another = want(world, world.alice, title="Batman", issue_number="404", gcd_issue_id=60001).json()
    assert another["created"] is True and another["item"]["id"] != owned["id"]    # a better copy is a fair thing to want


def test_a_wanted_comic_reaches_the_phone_through_the_change_feed(world, monkeypatch):
    monkeypatch.setenv("COLLECTION_SYNC_DEFAULT", "read_only")
    item = want(world, world.alice, title="X-Men", issue_number="94", gcd_issue_id=70001).json()["item"]
    seen, cursor = {}, 0
    while True:
        page = world.ok(world.alice, "GET", f"{COLLECTION}/changes", params={"cursor": cursor}).json()
        seen.update({row["id"]: row for row in page["items"]})
        if not page.get("has_more"):
            break
        cursor = page["cursor"]
    assert seen[item["id"]]["state"] == "wishlist" and seen[item["id"]]["title"] == "X-Men"
    page = world.ok(world.bob, "GET", f"{COLLECTION}/changes", params={"cursor": 0}).json()
    assert item["id"] not in {row["id"] for row in page["items"]}


def test_getting_the_comic_moves_it_from_the_wantlist_into_the_collection(world):
    item = want(world, world.alice, title="Daredevil", issue_number="158").json()["item"]
    moved = world.ok(world.alice, "PATCH", f"{COLLECTION}/{item['id']}", json={"fields": {"state": "owned", "purchase_price": 60}}).json()["item"]
    assert moved["state"] == "owned" and moved["purchase_price"] == 60.0
    assert item["id"] not in ids(wanted(world, world.alice))
    owned = world.ok(world.alice, "GET", f"{COLLECTION}/", params={"state": "owned", "limit": 1000}).json()["items"]
    assert item["id"] in ids(owned)
    # It is not on the wantlist any more, so wanting it again is a new entry.
    assert want(world, world.alice, title="Daredevil", issue_number="158").json()["created"] is True


def test_a_removed_wanted_comic_goes_to_recently_deleted_and_can_come_back(world):
    item = want(world, world.alice, title="Swamp Thing", issue_number="37", gcd_issue_id=80001).json()["item"]
    world.ok(world.alice, "DELETE", f"{COLLECTION}/{item['id']}")
    assert item["id"] not in ids(wanted(world, world.alice))
    deleted = world.ok(world.alice, "GET", f"{COLLECTION}/deleted", params={"size": 200}).json()["items"]
    assert item["id"] in ids(deleted)
    again = want(world, world.alice, title="Swamp Thing", issue_number="37", gcd_issue_id=80001).json()
    assert again["created"] is True and again["item"]["id"] != item["id"]   # the deleted one is not on the wantlist
    world.ok(world.alice, "POST", f"{COLLECTION}/deleted/restore", json={"ids": [item["id"]]})
    assert {item["id"], again["item"]["id"]} <= ids(wanted(world, world.alice))


@pytest.mark.parametrize("comic", [
    {"title": ""}, {"title": "   "}, {"issue_number": "1"}, {"title": "T" * 301}, {"title": "T", "issue_number": "9" * 31},
    {"title": "T", "year": 1700}, {"title": "T", "year": "soon"}, {"title": "T", "gcd_issue_id": -3}, {"title": "T", "notes": "n" * 10_001},
])
def test_a_wanted_comic_needs_a_title_and_values_that_can_be_stored(world, comic):
    before = len(wanted(world, world.alice))
    assert want(world, world.alice, **comic).status_code == 422
    assert len(wanted(world, world.alice)) == before


def test_the_wantlist_needs_sign_in_and_ignores_an_account_named_in_the_body(world):
    assert want(world, None, title="Nobody's").status_code == 401
    item = want(world, world.alice, title="Named For Bob", user_id=world.bob.sub).json()["item"]
    assert item["id"] in ids(wanted(world, world.alice)) and item["id"] not in ids(wanted(world, world.bob))


def test_wanted_comics_are_in_the_export_marked_as_wanted(world):
    import csv
    import io

    item = want(world, world.alice, title="Exported Want", issue_number="5").json()["item"]
    rows = list(csv.DictReader(io.StringIO(world.ok(world.alice, "GET", "/api/export/csv").text)))
    assert next(row for row in rows if row["id"] == item["id"])["state"] == "wishlist"
    only = list(csv.DictReader(io.StringIO(world.ok(world.alice, "GET", "/api/export/csv", params={"state": "owned"}).text)))
    assert item["id"] not in {row["id"] for row in only}


def test_the_older_deal_alert_routes_are_not_the_wantlist_and_stay_closed(world):
    # ``/wantlist/*`` keeps rules and matches in memory and takes the account from the request itself.
    assert world.call(world.alice, "GET", "/wantlist/rules", params={"user_id": world.bob.sub}).status_code == 404
    assert world.call(world.alice, "POST", "/wantlist/rules", json={}).status_code == 404


@pytest.mark.skipif(not os.getenv("TWO_ACCOUNT_TEST_DATABASE_URL"), reason="needs PostgreSQL: SQLite has one connection")
def test_two_devices_adding_the_same_comic_at_once_make_one_entry(world):
    comic = {**ASM300, "gcd_issue_id": 90001}
    with ThreadPoolExecutor(max_workers=8) as pool:
        answers = list(pool.map(lambda _: want(world, world.alice, **comic), range(8)))
    assert {answer.status_code for answer in answers} == {200}
    assert len({answer.json()["item"]["id"] for answer in answers}) == 1
    assert sum(answer.json()["created"] for answer in answers) == 1
    assert sum(row["gcd_issue_id"] == 90001 for row in wanted(world, world.alice)) == 1
