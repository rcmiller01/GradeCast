"""Market values from PriceCharting for comics in the collection (2026-11-14).

Robert's plan, agreed in the session of 14 Nov:

- **Matching.** The owner picks the PriceCharting item that is their comic, from the closest comics
  (the plain edition first). A comic is matched without asking only when exactly one plain-edition
  item has the same title, issue and year.
- **The value for a locked grade.** PriceCharting publishes prices at a ladder of grades. The owner
  sees the published price at the nearest grade below theirs, the nearest grade above, and the
  average of the two; the average is the comic's value (the one to chart). At or below 2.0 the price
  is set at 2.0, and the owner is told so.
- **Where.** The book's own page shows the three lines; the collection list shows the average.
- **Who.** PriceCharting's licence is internal use only, so only accounts listed in
  ``PRICECHARTING_VIEWER_IDS`` see values or can match. Every other account gets "not found".
- Values live in their own tables, named by source, never on the collection row (prices are off for
  the alpha otherwise: ``tests/test_prices_off.py``).

No test reaches PriceCharting: a stand-in answers with the shapes the real API returned on 14 Nov.
"""
import logging
import os
from decimal import Decimal

import httpx
import pytest

from app.models import db_models
from app.services import market_values
from tests.two_account_world import build_world

COLLECTION = "/api/collection"
FAKE_KEY = "pc-test-key-0123456789abcdef0123456789ab"

# What /api/products and /api/product answered for "uncanny x-men 241" on 14 Nov (trimmed).
SEARCH = {
    "status": "success",
    "products": [
        {"id": "5639338", "product-name": "X-Men: Legacy [Mayhew] #241 (2010)", "console-name": "Comic Books X-Men: Legacy"},
        {"id": "3470779", "product-name": "Uncanny X-Men [Newsstand] #241 (1989)", "console-name": "Comic Books Uncanny X-Men"},
        {"id": "9885227", "product-name": "Enchantress [Blue Green Shimmer] #43", "console-name": "Marvel 2025 Topps Chrome"},
        {"id": "2317611", "product-name": "Uncanny X-Men #241 (1989)", "console-name": "Comic Books Uncanny X-Men"},
    ],
}
PRODUCT = {
    "status": "success", "id": "2317611", "product-name": "Uncanny X-Men #241 (1989)",
    "console-name": "Comic Books Uncanny X-Men", "release-date": "1989-02-01", "genre": "Comic Book",
    "loose-price": 840, "condition-9-price": 600, "condition-13-price": 800, "cib-price": 974,
    "new-price": 2072, "graded-price": 5318, "condition-16-price": 4999, "box-only-price": 6900,
    "condition-17-price": 8000, "condition-10-price": 9000, "manual-only-price": 30000, "bgs-10-price": 39000,
    "condition-18-price": 33000, "retail-loose-sell": 919, "sales-volume": "22",
    # condition-14 (5.0) and condition-15 (7.0) are left out, as they were for this book.
}


class FakePriceCharting:
    """Stands in for the PriceCharting client: records what was asked."""

    def __init__(self, search=SEARCH, product=PRODUCT):
        self.searches, self.products = [], []
        self._search, self._product = search, product

    def search(self, query):
        self.searches.append(query)
        return [p for p in self._search["products"]]

    def product(self, product_id):
        self.products.append(product_id)
        return {**self._product, "id": product_id}

    covers_by_id = {}           # product id -> cover image URL, as PriceCharting's search page shows them
    covers_fail = False

    def covers(self, query):
        if self.covers_fail:
            raise market_values.PriceChartingError("PriceCharting answered 503")
        return dict(self.covers_by_id)

    def image(self, url):
        return url.encode()     # the stand-in likeness below reads the URL back out of the "bytes"


# --- the grade ladder and the bracket ------------------------------------------------------------

def ladder():
    return market_values.ladder_from_product(PRODUCT)


def test_the_ladder_reads_the_comics_columns_in_pennies_and_skips_missing_grades():
    got = ladder()
    assert got == {"2.0": 600, "3.0": 800, "4.0": 974, "6.0": 2072, "8.0": 5318, "9.0": 4999, "9.2": 6900,
                   "9.4": 8000, "9.6": 9000, "9.8": 30000, "10.0": 39000}
    assert "5.0" not in got and "7.0" not in got            # not published for this book
    assert "condition-18-price" not in str(got)             # undocumented column, not a grade we know


def test_a_grade_between_two_published_grades_gets_both_and_their_average():
    got = market_values.bracket(ladder(), Decimal("7.0"))      # 7.0 is not published: 6.0 and 8.0, each 1 away
    assert (got["low_grade"], got["low_cents"], got["high_grade"], got["high_cents"]) == ("6.0", 2072, "8.0", 5318)
    assert got["average_cents"] == 3695
    assert got["floored"] is False and got["exact"] is False and got["one_side"] is False


# Robert, 14 Nov: "if the grade is more than 1 point off from our grade i wouldn't list a price. for marvel family
# 34 our comic is a .5 and the only charted price is 7.0. for that comic the price difference isn't huge but it
# could be massive". Each side counts only within 1 point of the locked grade.

def test_a_published_grade_more_than_1_point_away_is_left_out_and_the_other_side_alone_is_the_value():
    got = market_values.bracket(ladder(), Decimal("5.5"))      # 5.0 missing: 4.0 is 1.5 below, 6.0 is 0.5 above
    assert (got["low_grade"], got["high_grade"], got["average_cents"]) == ("6.0", "6.0", 2072)
    assert got["one_side"] is True and got["exact"] is False
    got = market_values.bracket(ladder(), Decimal("6.5"))      # 7.0 missing: 6.0 is 0.5 below, 8.0 is 1.5 above
    assert (got["low_grade"], got["high_grade"], got["average_cents"]) == ("6.0", "6.0", 2072)
    assert got["one_side"] is True


def test_with_no_published_grade_within_1_point_there_is_no_price_and_the_nearest_grade_is_named():
    marvel_family = {"7.0": 4500}                               # live: The Marvel Family #34, locked 0.5
    assert market_values.bracket(marvel_family, Decimal("0.5")) is None
    assert market_values.nearest_published(marvel_family, Decimal("0.5")) == "7.0"
    assert market_values.bracket(ladder(), Decimal("0.5")) is None   # 2.0 is 1.5 above
    assert market_values.nearest_published(ladder(), Decimal("0.5")) == "2.0"


def test_a_published_grade_is_its_own_price():
    got = market_values.bracket(ladder(), Decimal("3.0"))
    assert (got["low_grade"], got["high_grade"], got["average_cents"]) == ("3.0", "3.0", 800)
    assert got["exact"] is True


@pytest.mark.parametrize("grade", ["1.0", "1.5", "2.0"])
def test_within_1_point_below_2_the_price_is_set_at_2(grade):
    got = market_values.bracket(ladder(), Decimal(grade))
    assert (got["low_grade"], got["high_grade"], got["average_cents"]) == ("2.0", "2.0", 600)
    assert got["floored"] is True


def test_no_grade_or_no_prices_is_no_value():
    assert market_values.bracket(ladder(), None) is None
    assert market_values.bracket({}, Decimal("5.0")) is None


# --- reading PriceCharting's names and choosing the closest comics -------------------------------

def test_a_product_name_is_read_into_series_edition_issue_and_year():
    assert market_values.parse_name("Uncanny X-Men [Newsstand] #241 (1989)") == ("Uncanny X-Men", "Newsstand", "241", 1989)
    assert market_values.parse_name("Detective Comics #396 (1970)") == ("Detective Comics", None, "396", 1970)
    assert market_values.parse_name("Enchantress [Blue Green Shimmer] #43") == ("Enchantress", "Blue Green Shimmer", "43", None)


def test_only_comics_are_offered_with_the_plain_edition_of_the_same_issue_first():
    ranked = market_values.rank(SEARCH["products"], title="X-MEN", issue="241", year=None)
    ids = [c["product_id"] for c in ranked]
    assert "9885227" not in ids                               # a trading card is not a comic
    assert ids[0] == "2317611"                                # plain edition, issue matches, closest name
    assert {"product_id", "product_name", "series", "edition", "issue", "year"} <= set(ranked[0])


def test_a_title_read_with_a_space_too_many_still_finds_its_series():
    products = [{"id": "1", "product-name": "T.H.U.N.D.E.R. Agents #4 (1966)", "console-name": "Comic Books T.H.U.N.D.E.R. Agents"},
                {"id": "2", "product-name": "Thunderstrike #4 (1994)", "console-name": "Comic Books Thunderstrike"}]
    assert market_values.rank(products, title="THUNDER STRIKE", issue="4", year=None)[0]["product_id"] == "2"


def test_a_comic_is_matched_without_asking_only_when_one_plain_item_fits_title_issue_and_year():
    products = [{"id": "1", "product-name": "Green Lantern #36 (2015)", "console-name": "Comic Books Green Lantern"},
                {"id": "2", "product-name": "Green Lantern [Newsstand] #36 (2015)", "console-name": "Comic Books Green Lantern"},
                {"id": "3", "product-name": "Green Lantern #36 (1965)", "console-name": "Comic Books Green Lantern"}]
    ranked = market_values.rank(products, title="GREEN LANTERN", issue="36", year=2015)
    assert market_values.sure_match(ranked, title="GREEN LANTERN", issue="36", year=2015)["product_id"] == "1"
    ranked = market_values.rank(products, title="GREEN LANTERN", issue="36", year=None)
    assert market_values.sure_match(ranked, title="GREEN LANTERN", issue="36", year=None) is None   # no year: ask


# --- the client ----------------------------------------------------------------------------------

def test_the_client_sends_a_user_agent_and_never_logs_the_key(caplog):
    seen = []

    def answer(request):
        seen.append(request)
        if request.url.path == "/api/products":
            return httpx.Response(200, json=SEARCH)
        return httpx.Response(403, text="Forbidden")

    client = market_values.PriceChartingClient(FAKE_KEY, transport=httpx.MockTransport(answer), min_interval=0)
    caplog.set_level(logging.DEBUG)
    assert [p["id"] for p in client.search("x-men 241")][:1] == ["5639338"]
    with pytest.raises(market_values.PriceChartingError):
        client.product("2317611")
    assert all(r.headers.get("user-agent") for r in seen)
    assert seen[0].url.params["t"] == FAKE_KEY and seen[0].url.params["q"] == "x-men 241"
    assert FAKE_KEY not in caplog.text


# --- the routes ----------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    try:
        yield build_world(tmp_path_factory.mktemp("values"), patch)
    finally:
        patch.undo()


NAME_FIELDS = ("title", "issue_number", "publisher", "year", "gcd_issue_id", "variant")


@pytest.fixture()
def pc(world, monkeypatch):
    """Alice may see PriceCharting values; Bob may not. A fresh stand-in and no stored values."""
    monkeypatch.setenv("PRICING_PROVIDER_KEY", FAKE_KEY)
    monkeypatch.setenv("PRICECHARTING_VIEWER_IDS", world.alice.sub)
    fake = FakePriceCharting()
    monkeypatch.setattr(market_values, "client", lambda: fake)
    with world.factory() as db:
        db.query(db_models.MarketValueReading).delete()
        db.query(db_models.MarketValueMatch).delete()
        # A pick names the comic from GCD (14 Nov), and the world is shared by the whole file: put each comic's
        # name back as the world made it, or a later test sees an earlier pick's title and year (found 15 Nov:
        # the backfill test matched "The Uncanny X-Men" #241 (1989) without asking, as the rule says it should).
        if not hasattr(world, "_names"):
            world._names = {item_id: {field: getattr(db.get(db_models.Collection, item_id), field) for field in NAME_FIELDS}
                            for item_id in (world.alice.owned, world.bob.owned)}
        for item_id, grade in ((world.alice.owned, "7.0"), (world.bob.owned, "7.0")):
            item = db.get(db_models.Collection, item_id)
            item.grade = Decimal(grade)
            for field, value in world._names[item_id].items():
                setattr(item, field, value)
        db.commit()
    return fake


def test_an_account_not_listed_sees_no_values_and_cannot_match(world, pc):
    bob = world.bob
    for method, path, body in (("GET", f"{COLLECTION}/{bob.owned}/market-value", None),
                               ("POST", f"{COLLECTION}/{bob.owned}/market-value/search", {}),
                               ("PUT", f"{COLLECTION}/{bob.owned}/market-value/match", {"product_id": "2317611"}),
                               ("GET", f"{COLLECTION}/market-values", None)):
        answer = world.call(bob, method, path, **({"json": body} if body is not None else {}))
        assert answer.status_code == 404, (method, path, answer.text[:200])
    assert pc.searches == [] and pc.products == []


def test_without_a_key_nobody_sees_values(world, pc, monkeypatch):
    monkeypatch.delenv("PRICING_PROVIDER_KEY")
    assert world.call(world.alice, "GET", f"{COLLECTION}/{world.alice.owned}/market-value").status_code == 404


def test_a_listed_account_cannot_reach_another_accounts_comic(world, pc, monkeypatch):
    monkeypatch.setenv("PRICECHARTING_VIEWER_IDS", f"{world.alice.sub},{world.bob.sub}")
    bob = world.bob
    world.ok(bob, "POST", f"{COLLECTION}/{bob.owned}/market-value/search", json={})
    world.ok(bob, "PUT", f"{COLLECTION}/{bob.owned}/market-value/match", json={"product_id": "2317611"})
    pc.searches.clear(), pc.products.clear()
    for method, path, body in (("GET", f"{COLLECTION}/{bob.owned}/market-value", None),
                               ("POST", f"{COLLECTION}/{bob.owned}/market-value/search", {}),
                               ("PUT", f"{COLLECTION}/{bob.owned}/market-value/match", {"product_id": "2317611"}),
                               ("POST", f"{COLLECTION}/{bob.owned}/market-value/refresh", {})):
        answer = world.call(world.alice, method, path, **({"json": body} if body is not None else {}))
        assert answer.status_code == 404, (method, path, answer.text[:200])
        assert "2317611" not in answer.text
    assert world.ok(world.alice, "GET", f"{COLLECTION}/market-values").json()["values"] == {}   # Bob's value is not in Alice's list
    assert pc.searches == [] and pc.products == []


def test_searching_keeps_the_closest_comics_and_picking_one_stores_and_shows_the_value(world, pc):
    alice = world.alice
    before = world.ok(alice, "GET", f"{COLLECTION}/{alice.owned}/market-value").json()
    assert before["match"]["state"] == "unmatched" and before["value"] is None

    found = world.ok(alice, "POST", f"{COLLECTION}/{alice.owned}/market-value/search", json={"query": "uncanny x-men 241"}).json()
    assert pc.searches == ["uncanny x-men 241"]
    assert found["match"]["state"] == "candidates"
    assert "9885227" not in [c["product_id"] for c in found["match"]["candidates"]]

    chosen = world.ok(alice, "PUT", f"{COLLECTION}/{alice.owned}/market-value/match", json={"product_id": "2317611"}).json()
    assert pc.products == ["2317611"]
    assert chosen["match"]["state"] == "matched" and chosen["match"]["product_name"] == "Uncanny X-Men #241 (1989)"
    value = chosen["value"]
    assert value["source"] == "pricecharting"
    assert (value["grade"], value["low_grade"], value["high_grade"]) == ("7.0", "6.0", "8.0")
    assert (value["low"], value["high"], value["average"]) == (20.72, 53.18, 36.95)
    assert value["floored"] is False and value["fetched_at"]
    assert value["published_grades"][0] == "2.0" and "5.0" not in value["published_grades"]

    # Read again later: served from the stored copy, PriceCharting is not asked again.
    again = world.ok(alice, "GET", f"{COLLECTION}/{alice.owned}/market-value").json()
    assert again["value"]["average"] == 36.95 and pc.products == ["2317611"]

    # The list carries the average for each matched comic.
    listing = world.ok(alice, "GET", f"{COLLECTION}/market-values").json()
    assert listing["values"][alice.owned]["average"] == 36.95

    # Nothing lands on the collection row: prices stay off there.
    with world.factory() as db:
        assert db.get(db_models.Collection, alice.owned).fmv_value is None
        [reading] = db.query(db_models.MarketValueReading).filter_by(collection_id=alice.owned).all()
        assert reading.user_id == alice.sub and reading.average_cents == 3695 and str(reading.grade) == "7.0"


def test_the_value_follows_the_locked_grade_and_a_low_grade_is_set_at_2(world, pc):
    alice = world.alice
    world.ok(alice, "POST", f"{COLLECTION}/{alice.owned}/market-value/search", json={})
    world.ok(alice, "PUT", f"{COLLECTION}/{alice.owned}/market-value/match", json={"product_id": "2317611"})
    with world.factory() as db:
        db.get(db_models.Collection, alice.owned).grade = Decimal("1.5")
        db.commit()
    value = world.ok(alice, "GET", f"{COLLECTION}/{alice.owned}/market-value").json()["value"]
    assert (value["grade"], value["low_grade"], value["high_grade"], value["average"]) == ("1.5", "2.0", "2.0", 6.0)
    assert value["floored"] is True


def test_a_grade_more_than_1_point_from_every_published_grade_lists_no_price_and_says_why(world, pc):
    alice = world.alice
    world.ok(alice, "POST", f"{COLLECTION}/{alice.owned}/market-value/search", json={})
    world.ok(alice, "PUT", f"{COLLECTION}/{alice.owned}/market-value/match", json={"product_id": "2317611"})
    with world.factory() as db:
        db.get(db_models.Collection, alice.owned).grade = Decimal("0.5")
        db.commit()
    answer = world.ok(alice, "GET", f"{COLLECTION}/{alice.owned}/market-value").json()
    assert answer["value"] is None
    assert answer["no_price"] == {"grade": "0.5", "nearest_grade": "2.0"}
    listing = world.ok(alice, "GET", f"{COLLECTION}/market-values").json()
    assert alice.owned not in listing["values"]
    assert listing["no_price"][alice.owned] == {"grade": "0.5", "nearest_grade": "2.0"}


def test_a_product_that_was_not_offered_cannot_be_picked(world, pc):
    alice = world.alice
    world.ok(alice, "POST", f"{COLLECTION}/{alice.owned}/market-value/search", json={})
    answer = world.call(alice, "PUT", f"{COLLECTION}/{alice.owned}/market-value/match", json={"product_id": "999"})
    assert answer.status_code == 400 and pc.products == []


def test_none_of_these_is_kept_and_a_new_pick_can_follow(world, pc):
    alice = world.alice
    world.ok(alice, "POST", f"{COLLECTION}/{alice.owned}/market-value/search", json={})
    none = world.ok(alice, "PUT", f"{COLLECTION}/{alice.owned}/market-value/match", json={"product_id": None}).json()
    assert none["match"]["state"] == "no_match" and none["value"] is None
    world.ok(alice, "POST", f"{COLLECTION}/{alice.owned}/market-value/search", json={"query": "uncanny x-men 241"})
    chosen = world.ok(alice, "PUT", f"{COLLECTION}/{alice.owned}/market-value/match", json={"product_id": "2317611"}).json()
    assert chosen["value"]["average"] == 36.95


def test_refresh_fetches_a_new_reading_and_keeps_the_old_one_for_the_chart(world, pc):
    alice = world.alice
    world.ok(alice, "POST", f"{COLLECTION}/{alice.owned}/market-value/search", json={})
    world.ok(alice, "PUT", f"{COLLECTION}/{alice.owned}/market-value/match", json={"product_id": "2317611"})
    world.ok(alice, "POST", f"{COLLECTION}/{alice.owned}/market-value/refresh", json={})
    assert pc.products == ["2317611", "2317611"]
    with world.factory() as db:
        assert db.query(db_models.MarketValueReading).filter_by(collection_id=alice.owned).count() == 2


def test_backfill_searches_every_graded_comic_of_the_listed_accounts_once(world, pc):
    with world.factory() as db:
        done = market_values.backfill(db, pc, [world.alice.sub])
        db.commit()
    assert done["searched"] >= 1 and done["matched"] == 0      # X-MEN with no year: Robert picks
    assert pc.products == []
    with world.factory() as db:
        match = db.query(db_models.MarketValueMatch).filter_by(collection_id=world.alice.owned).one()
        assert match.state == "candidates" and match.candidates
        assert not db.query(db_models.MarketValueMatch).filter_by(user_id=world.bob.sub).count()
    with world.factory() as db:                                # a second run leaves searched comics alone
        again = market_values.backfill(db, pc, [world.alice.sub])
    assert again["searched"] == 0


def test_the_purge_removes_every_pricecharting_row_and_nothing_else(world, pc, monkeypatch, capsys):
    import importlib.util
    from pathlib import Path

    alice = world.alice
    world.ok(alice, "POST", f"{COLLECTION}/{alice.owned}/market-value/search", json={})
    world.ok(alice, "PUT", f"{COLLECTION}/{alice.owned}/market-value/match", json={"product_id": "2317611"})
    spec = importlib.util.spec_from_file_location("purge_market_values", Path(__file__).resolve().parents[1] / "scripts" / "purge_market_values.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    import app.core.database as database
    monkeypatch.setattr(database, "get_session_factory", lambda: world.factory)
    monkeypatch.setattr("sys.argv", ["purge", "--source", "pricecharting"])
    script.main()
    assert "would remove market_value_matches=1 market_value_readings=1" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", ["purge", "--source", "pricecharting", "--yes"])
    script.main()
    with world.factory() as db:
        assert db.query(db_models.MarketValueMatch).count() == 0 and db.query(db_models.MarketValueReading).count() == 0
        assert db.get(db_models.Collection, alice.owned) is not None


# --- covers: the owner matches the cover, not the name (Robert, 14 Nov) -------------------------------
# "where you put the search that should be an image search so the user can match the cover to their own.
# especially when we consider modern variants the image is going to be a big differentiator in price."

SEARCH_PAGE = """
<table><tbody>
<tr id="product-3470779" data-product="3470779">
  <td class="image"><div><a href="https://www.pricecharting.com/game/comic-books-uncanny-x-men/uncanny-x-men-newsstand-241-1989" title="3470779">
    <img class="photo" loading="lazy" src="https://storage.googleapis.com/images.pricecharting.com/8d9b2631cdfb31d67705592f853b8903bb1b3d0552e53a9fd1072642828b23ac/60.jpg" />
  </a></div></td><td class="title"><a href="#">Uncanny X-Men [Newsstand] #241</a></td></tr>
<tr id="product-2517968" data-product="2517968">
  <td class="image"><div><a href="#" title="2517968"></a></div></td><td class="title"><a href="#">X-Men: Legacy #241</a></td></tr>
<tr id="product-2317611" data-product="2317611">
  <td class="image"><div><a href="#" title="2317611">
    <img class="photo" loading="lazy" src="https://storage.googleapis.com/images.pricecharting.com/37681c48a66cc98a11a5e3016a7cea5aff6a4c9b20907d92ec4ab288884c646a/60.jpg" />
  </a></div></td><td class="title"><a href="#">Uncanny X-Men #241</a></td></tr>
</tbody></table>
"""
IMG = "https://storage.googleapis.com/images.pricecharting.com/{}/240.jpg"
NEWSSTAND_IMG = IMG.format("8d9b2631cdfb31d67705592f853b8903bb1b3d0552e53a9fd1072642828b23ac")
DIRECT_IMG = IMG.format("37681c48a66cc98a11a5e3016a7cea5aff6a4c9b20907d92ec4ab288884c646a")


def test_the_search_page_gives_each_products_cover_at_240_pixels():
    assert market_values.covers_from_search_page(SEARCH_PAGE) == {"3470779": NEWSSTAND_IMG, "2317611": DIRECT_IMG}


def _cover(seed, size=(360, 240)):
    """A made-up cover: random shapes and lines, enough texture for feature matching."""
    import numpy as np
    import cv2

    rng = np.random.default_rng(seed)
    art = np.full((*size, 3), 235, np.uint8)
    for _ in range(60):
        x, y = int(rng.integers(0, size[1])), int(rng.integers(0, size[0]))
        colour = tuple(int(c) for c in rng.integers(0, 255, 3))
        if rng.random() < 0.5:
            cv2.rectangle(art, (x, y), (x + int(rng.integers(5, 60)), y + int(rng.integers(5, 60))), colour, -1)
        else:
            cv2.line(art, (x, y), (int(rng.integers(0, size[1])), int(rng.integers(0, size[0]))), colour, 2)
    return art


def _jpeg(array):
    import cv2

    ok, data = cv2.imencode(".jpg", array)
    assert ok
    return data.tobytes()


def _photographed(art):
    """The same cover as an owner's photo: larger, slightly turned, on a table."""
    import numpy as np
    import cv2

    h, w = art.shape[:2]
    table = np.full((1200, 900, 3), (60, 90, 120), np.uint8)
    corners = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    placed = np.float32([[130, 90], [770, 120], [760, 1080], [110, 1050]])
    warp = cv2.getPerspectiveTransform(corners, placed)
    cv2.warpPerspective(art, warp, (900, 1200), dst=table, borderMode=cv2.BORDER_TRANSPARENT)
    return table


def test_the_same_cover_photographed_scores_far_above_a_different_cover():
    art, other = _cover(1), _cover(2)
    photo = _jpeg(_photographed(art))
    same = market_values.cover_likeness(photo, _jpeg(art))
    different = market_values.cover_likeness(photo, _jpeg(other))
    assert same >= market_values.LIKENESS_STRONG > different
    assert market_values.cover_likeness(b"not an image", _jpeg(art)) == 0


@pytest.fixture()
def covered(world, pc, monkeypatch):
    """Alice's comic carries her captured book's front photo; the stand-in likeness reads the cover URL."""
    with world.factory() as db:
        db.get(db_models.Collection, world.alice.owned).extra_data = {"capture_submission_id": world.alice.graded.id}
        db.commit()
    pc.covers_by_id = {"3470779": NEWSSTAND_IMG, "2317611": DIRECT_IMG}
    scores = {NEWSSTAND_IMG: 60, DIRECT_IMG: 55}
    seen = []

    def likeness(photo, image):
        seen.append(photo[:2])
        return scores.get(image.decode(), 0)

    monkeypatch.setattr(market_values, "cover_likeness", likeness)
    yield seen
    with world.factory() as db:
        db.get(db_models.Collection, world.alice.owned).extra_data = None
        db.commit()


def test_candidates_carry_their_cover_and_the_closest_covers_to_the_owners_photo_come_first(world, pc, covered):
    alice = world.alice
    found = world.ok(alice, "POST", f"{COLLECTION}/{alice.owned}/market-value/search", json={}).json()
    candidates = found["match"]["candidates"]
    assert [c["product_id"] for c in candidates][:2] == ["3470779", "2317611"]
    first, second = candidates[0], candidates[1]
    assert (first["image"], first["likeness"], first["closest"]) == (NEWSSTAND_IMG, 60, True)
    assert (second["image"], second["likeness"], second["closest"]) == (DIRECT_IMG, 55, True)   # same art: both close
    rest = {c["product_id"]: c for c in candidates[2:]}
    assert rest["5639338"]["image"] is None and rest["5639338"]["likeness"] is None and rest["5639338"]["closest"] is False
    assert covered and covered[0] == b"\xff\xd8"                      # compared with her own front photo (a JPEG)
    assert found["match"]["has_front_photo"] is True


def test_without_a_front_photo_the_covers_are_still_shown_in_name_order(world, pc, monkeypatch):
    pc.covers_by_id = {"3470779": NEWSSTAND_IMG, "2317611": DIRECT_IMG}
    monkeypatch.setattr(market_values, "cover_likeness", lambda *_: pytest.fail("nothing to compare"))
    found = world.ok(world.alice, "POST", f"{COLLECTION}/{world.alice.owned}/market-value/search", json={}).json()
    candidates = found["match"]["candidates"]
    assert candidates[0]["product_id"] == "2317611"                      # plain edition first, as before
    assert {c["product_id"]: c["image"] for c in candidates}["3470779"] == NEWSSTAND_IMG
    assert all(c["likeness"] is None and c["closest"] is False for c in candidates)
    assert found["match"]["has_front_photo"] is False


def test_a_search_page_that_fails_still_offers_the_comics_by_name(world, pc, covered):
    pc.covers_fail = True
    found = world.ok(world.alice, "POST", f"{COLLECTION}/{world.alice.owned}/market-value/search", json={}).json()
    assert found["match"]["candidates"] and all(c["image"] is None for c in found["match"]["candidates"])


# --- the owner's own front cover on the comic's page ---------------------------------------------

def test_the_owner_sees_the_front_photo_of_their_comic_and_nobody_else_does(world, pc, covered, monkeypatch):
    monkeypatch.delenv("PRICECHARTING_VIEWER_IDS")             # the photo is the owner's own: no viewer list needed
    alice, bob = world.alice, world.bob
    answer = world.call(alice, "GET", f"{COLLECTION}/{alice.owned}/front-cover")
    assert answer.status_code == 200 and answer.headers["content-type"] == "image/jpeg"
    assert "no-store" in answer.headers["cache-control"]
    from PIL import Image
    import io

    with Image.open(io.BytesIO(answer.content)) as image:
        assert max(image.size) <= 1000
    assert world.call(bob, "GET", f"{COLLECTION}/{alice.owned}/front-cover").status_code == 404
    assert world.call(alice, "GET", f"{COLLECTION}/{alice.wanted}/front-cover").status_code == 404   # no capture


def test_the_collection_list_gets_a_small_front_photo_for_its_thumbnail_column(world, pc, covered, monkeypatch):
    # Robert, 14 Nov: "none of the images carry over". The list rows ask for a thumbnail, not the 1000 px photo.
    monkeypatch.delenv("PRICECHARTING_VIEWER_IDS")
    alice, bob = world.alice, world.bob
    answer = world.call(alice, "GET", f"{COLLECTION}/{alice.owned}/front-cover?size=thumb")
    assert answer.status_code == 200 and answer.headers["content-type"] == "image/jpeg"
    assert "private" in answer.headers["cache-control"]                  # never kept by a shared cache
    from PIL import Image
    import io

    with Image.open(io.BytesIO(answer.content)) as image:
        assert max(image.size) <= 160
    assert world.call(bob, "GET", f"{COLLECTION}/{alice.owned}/front-cover?size=thumb").status_code == 404
    assert world.call(alice, "GET", f"{COLLECTION}/{alice.owned}/front-cover?size=huge").status_code == 422


def test_backfill_can_search_again_so_earlier_searches_get_their_covers(world, pc):
    alice = world.alice
    with world.factory() as db:
        market_values.backfill(db, pc, [alice.sub])
        db.commit()
    pc.covers_by_id = {"2317611": DIRECT_IMG}
    pc.searches.clear()
    with world.factory() as db:
        done = market_values.backfill(db, pc, [alice.sub], search_again=True)
        db.commit()
        match = db.query(db_models.MarketValueMatch).filter_by(collection_id=alice.owned).one()
        assert {c["product_id"]: c["image"] for c in match.candidates}["2317611"] == DIRECT_IMG
    assert done["searched"] >= 1 and pc.searches                 # the stored query, asked again


PRODUCT_PAGE = """
<div id="product_details" data-product-id="2316840">
  <img src="https://storage.googleapis.com/images.pricecharting.com/cad1e1009f017e918bc3eff77861ad6628e15bde266e381055c445cebfd97cff/1600.jpg" />
</div>
"""


def test_a_search_with_one_result_is_redirected_to_the_product_page_and_its_cover_is_read(caplog):
    """Found live 14 Nov: "Detective Comics 396" has one result, and PriceCharting answers the search page with
    307 to that product's page."""
    asked = []

    def answer(request):
        asked.append(request.url.path)
        if request.url.path == "/search-products":
            return httpx.Response(307, headers={"Location": "https://www.pricecharting.com/game/comic-books-detective-comics/detective-comics-396-1970?q=x"})
        if request.url.path.startswith("/game/"):
            return httpx.Response(200, text=PRODUCT_PAGE)
        return httpx.Response(404)

    client = market_values.PriceChartingClient(FAKE_KEY, transport=httpx.MockTransport(answer), min_interval=0)
    assert client.covers("detective comics 396") == {"2316840": IMG.format("cad1e1009f017e918bc3eff77861ad6628e15bde266e381055c445cebfd97cff")}
    assert asked == ["/search-products", "/game/comic-books-detective-comics/detective-comics-396-1970"]


def test_a_redirect_off_pricecharting_is_not_followed():
    def answer(request):
        return httpx.Response(307, headers={"Location": "https://example.com/elsewhere"})

    client = market_values.PriceChartingClient(FAKE_KEY, transport=httpx.MockTransport(answer), min_interval=0)
    with pytest.raises(market_values.PriceChartingError):
        client.covers("anything")


def test_every_cover_with_the_same_art_is_marked_closest_however_the_scores_spread(world, pc, covered, monkeypatch):
    """Live 14 Nov, X-Men #241: newsstand and Jeweler 71, the direct edition 51, other covers 6 or less. All
    three are the owner's art; the edition is told by the barcode box, so none may be left unmarked."""
    monkeypatch.setattr(market_values, "cover_likeness",
                        lambda photo, image: {NEWSSTAND_IMG: 71, DIRECT_IMG: 51}.get(image.decode(), 0))
    found = world.ok(world.alice, "POST", f"{COLLECTION}/{world.alice.owned}/market-value/search", json={}).json()
    closest = {c["product_id"] for c in found["match"]["candidates"] if c["closest"]}
    assert closest == {"3470779", "2317611"}


# --- the pick names the comic, from the GCD copy (Robert, 14 Nov: "yes, build it with the GCD lookup") ----------
# The owner's pick is the best evidence of what the comic is. Its series, issue and year find the issue in the
# Grand Comics Database copy; GCD's name (not PriceCharting's, which must be purged with the subscription) is
# recorded as the owner's correction. Rows below are what the live GCD copy held on 14 Nov.

GCD_XMEN_241 = [
    {"id": 45886, "series_name": "The Uncanny X-Men", "number": "241", "key_date": "1989-02-00", "publication_date": "February 1989",
     "variant_name": "Direct", "variant_of_id": None, "publisher": "Marvel"},
    {"id": 1352340, "series_name": "The Uncanny X-Men", "number": "241", "key_date": "1989-02-00", "publication_date": "February 1989",
     "variant_name": "Newsstand", "variant_of_id": 45886, "publisher": "Marvel"},
    {"id": 783443, "series_name": "X-Men: Legacy", "number": "241", "key_date": "2010-12-00", "publication_date": "December 2010",
     "variant_name": "Direct Edition", "variant_of_id": None, "publisher": "Marvel"},
]
GCD_MARVEL_FAMILY_34 = [
    {"id": 7473, "series_name": "The Marvel Family", "number": "34", "key_date": "1949-04-00", "publication_date": "April 1949",
     "variant_name": "", "variant_of_id": None, "publisher": "Fawcett"},
    {"id": 1034867, "series_name": "The Marvel Family", "number": "34", "key_date": "", "publication_date": "",
     "variant_name": "", "variant_of_id": None, "publisher": "Cleland"},
]


def pick(name):
    series, edition, issue, year = market_values.parse_name(name)
    return {"series": series, "edition": edition, "issue": issue, "year": year}


@pytest.mark.parametrize("name, gcd_id, edition", [
    ("Uncanny X-Men #241 (1989)", 45886, None),                      # the plain edition is GCD's base issue
    ("Uncanny X-Men [Newsstand] #241 (1989)", 1352340, None),        # GCD lists the newsstand variant
    ("Uncanny X-Men [Jeweler] #241 (1989)", 45886, "Jeweler"),       # GCD does not: base issue, edition kept
])
def test_the_pick_finds_its_gcd_issue_by_series_issue_year_and_edition(name, gcd_id, edition):
    found = market_values.gcd_issue_for(GCD_XMEN_241, **pick(name))
    assert (found["gcd_issue_id"], found["edition_note"]) == (gcd_id, edition)
    assert (found["title"], found["issue_number"], found["publisher"], found["year"]) == ("The Uncanny X-Men", "241", "Marvel", 1989)


def test_the_year_tells_the_original_from_an_undated_reprint():
    found = market_values.gcd_issue_for(GCD_MARVEL_FAMILY_34, **pick("Marvel Family #34 (1949)"))
    assert (found["gcd_issue_id"], found["publisher"], found["year"]) == (7473, "Fawcett", 1949)


def test_no_gcd_issue_or_more_than_one_left_names_nothing():
    assert market_values.gcd_issue_for([], **pick("Uncanny X-Men #241 (1989)")) is None
    assert market_values.gcd_issue_for(GCD_MARVEL_FAMILY_34, **pick("Marvel Family #34")) is None   # no year: two left


@pytest.fixture()
def gcd(monkeypatch):
    """The GCD copy, standing in: the rows for whatever series and issue are asked."""
    from types import SimpleNamespace

    state = SimpleNamespace(asked=[], down=False)

    def rows(series, issue):
        state.asked.append((series, issue))
        if state.down:
            raise RuntimeError("GCD catalog is unavailable")
        return GCD_XMEN_241 if issue == "241" else []

    monkeypatch.setattr(market_values, "gcd_rows", rows)
    return state


def test_picking_a_captured_comic_names_it_from_gcd_as_the_owners_correction(world, pc, covered, gcd):
    alice = world.alice
    world.ok(alice, "POST", f"{COLLECTION}/{alice.owned}/market-value/search", json={})
    chosen = world.ok(alice, "PUT", f"{COLLECTION}/{alice.owned}/market-value/match", json={"product_id": "3470779"}).json()
    assert chosen["named"] == {"state": "named", "gcd_issue_id": 1352340, "title": "The Uncanny X-Men", "issue_number": "241",
                               "publisher": "Marvel", "year": 1989, "edition": "Newsstand"}
    with world.factory() as db:
        row = db.get(db_models.Collection, alice.owned)
        assert (row.title, row.issue_number, row.publisher, row.year, row.gcd_issue_id, row.variant) == (
            "The Uncanny X-Men", "241", "Marvel", 1989, 1352340, "Newsstand")
        correction = db.get(db_models.CaptureSubmission, alice.graded.id).identity_correction
        assert (correction["series_name"], correction["gcd_issue_id"]) == ("The Uncanny X-Men", 1352340)
        assert db.get(db_models.CaptureSubmission, alice.graded.id).identity_snapshot is not None   # the reading stays
        assert "pricecharting" not in str(correction).lower()


def test_an_edition_gcd_does_not_list_is_kept_on_the_comic(world, pc, gcd, monkeypatch):
    jeweler = {"id": "3470775", "product-name": "Uncanny X-Men [Jeweler] #241 (1989)", "console-name": "Comic Books Uncanny X-Men"}
    monkeypatch.setattr(pc, "_search", {"products": [jeweler]})
    alice = world.alice
    world.ok(alice, "POST", f"{COLLECTION}/{alice.owned}/market-value/search", json={})
    chosen = world.ok(alice, "PUT", f"{COLLECTION}/{alice.owned}/market-value/match", json={"product_id": "3470775"}).json()
    assert (chosen["named"]["gcd_issue_id"], chosen["named"]["edition"]) == (45886, "Jeweler")
    with world.factory() as db:
        assert db.get(db_models.Collection, alice.owned).variant == "Jeweler"


def test_with_gcd_down_or_no_issue_the_pick_still_counts_and_the_name_stays(world, pc, gcd):
    alice = world.alice
    with world.factory() as db:
        before = db.get(db_models.Collection, alice.owned).title
    gcd.down = True
    world.ok(alice, "POST", f"{COLLECTION}/{alice.owned}/market-value/search", json={})
    chosen = world.ok(alice, "PUT", f"{COLLECTION}/{alice.owned}/market-value/match", json={"product_id": "2317611"}).json()
    assert chosen["match"]["state"] == "matched" and chosen["value"] is not None
    assert chosen["named"] == {"state": "unavailable"}
    with world.factory() as db:
        assert db.get(db_models.Collection, alice.owned).title == before


def test_backfill_names_the_comics_already_matched_once(world, pc, gcd):
    alice = world.alice
    with world.factory() as db:                                  # earlier tests in this module named it
        db.get(db_models.Collection, alice.owned).gcd_issue_id = None
        db.commit()
    world.ok(alice, "POST", f"{COLLECTION}/{alice.owned}/market-value/search", json={})
    gcd.down = True
    world.ok(alice, "PUT", f"{COLLECTION}/{alice.owned}/market-value/match", json={"product_id": "2317611"})
    gcd.down = False
    with world.factory() as db:
        done = market_values.name_matched(db, [alice.sub])
        db.commit()
        assert done == {"named": 1, "not_found": 0, "unavailable": 0, "already": 0}
        assert db.get(db_models.Collection, alice.owned).gcd_issue_id == 45886
    with world.factory() as db:
        assert market_values.name_matched(db, [alice.sub])["already"] == 1


# --- the daily refresh (15 Nov). Robert: "now do the pricecharting daily refresh". Values were only fetched when the
# owner pressed the button, so the chart had nothing to draw. Once a day the API fetches today's prices for every
# matched comic of the listed accounts; a comic read in the last 20 hours is left alone, so a restart's catch-up run
# or a press of the button does not spend a second call that day.

def _age_readings(world, collection_id, hours):
    from datetime import timedelta
    with world.factory() as db:
        for reading in db.query(db_models.MarketValueReading).filter_by(collection_id=collection_id):
            reading.fetched_at = reading.fetched_at - timedelta(hours=hours)
        db.commit()


def test_the_daily_refresh_reads_each_matched_comic_once_a_day_and_only_for_listed_accounts(world, pc):
    alice = world.alice
    world.ok(alice, "POST", f"{COLLECTION}/{alice.owned}/market-value/search", json={})
    world.ok(alice, "PUT", f"{COLLECTION}/{alice.owned}/market-value/match", json={"product_id": "2317611"})
    with world.factory() as db:                                 # read minutes ago by the pick: nothing to fetch
        assert market_values.daily_refresh(db, pc, [alice.sub]) == {"refreshed": 0, "fresh": 1, "failed": 0}
    _age_readings(world, alice.owned, 25)
    with world.factory() as db:
        assert market_values.daily_refresh(db, pc, [alice.sub, world.bob.sub]) == {"refreshed": 1, "fresh": 0, "failed": 0}
        db.commit()
    with world.factory() as db:                                 # the catch-up after a restart spends nothing
        assert market_values.daily_refresh(db, pc, [alice.sub]) == {"refreshed": 0, "fresh": 1, "failed": 0}
        assert db.query(db_models.MarketValueReading).filter_by(collection_id=alice.owned).count() == 2
    assert pc.products == ["2317611", "2317611"]


def test_a_comic_pricecharting_could_not_answer_for_is_counted_and_tried_again_next_time(world, pc, monkeypatch):
    alice = world.alice
    world.ok(alice, "POST", f"{COLLECTION}/{alice.owned}/market-value/search", json={})
    world.ok(alice, "PUT", f"{COLLECTION}/{alice.owned}/market-value/match", json={"product_id": "2317611"})
    _age_readings(world, alice.owned, 25)

    def down(product_id):
        raise market_values.PriceChartingError("PriceCharting answered 503")
    monkeypatch.setattr(pc, "product", down)
    with world.factory() as db:
        assert market_values.daily_refresh(db, pc, [alice.sub]) == {"refreshed": 0, "fresh": 0, "failed": 1}
    monkeypatch.undo()
    monkeypatch.setenv("PRICING_PROVIDER_KEY", FAKE_KEY)
    monkeypatch.setenv("PRICECHARTING_VIEWER_IDS", alice.sub)
    with world.factory() as db:
        assert market_values.daily_refresh(db, pc, [alice.sub])["refreshed"] == 1


def test_the_scheduled_run_does_nothing_without_a_key_or_a_listed_account(world, pc, monkeypatch):
    monkeypatch.delenv("PRICECHARTING_VIEWER_IDS")
    assert market_values.run_daily_refresh() is None
    monkeypatch.setenv("PRICECHARTING_VIEWER_IDS", world.alice.sub)
    monkeypatch.delenv("PRICING_PROVIDER_KEY")
    assert market_values.run_daily_refresh() is None
    assert pc.products == [] and pc.searches == []


def test_the_refresh_is_scheduled_daily_at_four_node_time_an_hour_after_the_purge():
    from apscheduler.schedulers.background import BackgroundScheduler

    scheduler = BackgroundScheduler()
    job = market_values.register_refresh_job(scheduler)
    fields = {f.name: str(f) for f in job.trigger.fields}
    assert (fields["hour"], fields["minute"]) == ("4", "0")
    assert job.coalesce is True and job.misfire_grace_time == 3600


# --- the average price chart (15 Nov). Robert: "now do the average price chart". The book page draws the comic's value
# (the average of the published prices around its locked grade) over time: one point a day, the day's last reading, of
# the PriceCharting comic it is matched to now, priced at the grade it has now, so a grade change moves the whole line.

def _reading_on(world, collection_id, product_id, day, prices):
    from datetime import datetime, timezone
    with world.factory() as db:
        db.add(db_models.MarketValueReading(user_id=world.alice.sub, collection_id=collection_id, source="pricecharting",
                                            product_id=product_id, prices=prices, grade=Decimal("7.0"), floored=False,
                                            fetched_at=datetime.fromisoformat(day).replace(tzinfo=timezone.utc)))
        db.commit()


def test_the_value_history_has_one_point_a_day_for_the_matched_comic_at_the_grade_it_has_now(world, pc):
    alice = world.alice
    world.ok(alice, "POST", f"{COLLECTION}/{alice.owned}/market-value/search", json={})
    world.ok(alice, "PUT", f"{COLLECTION}/{alice.owned}/market-value/match", json={"product_id": "2317611"})
    with world.factory() as db:                                # only the pick's own reading so far: one point
        db.query(db_models.MarketValueReading).delete()
        db.commit()
    _reading_on(world, alice.owned, "2317611", "2026-11-10T09:00:00", {"6.0": 2000, "8.0": 5000})
    _reading_on(world, alice.owned, "2317611", "2026-11-11T09:00:00", {"6.0": 2000, "8.0": 6000})
    _reading_on(world, alice.owned, "2317611", "2026-11-11T20:00:00", {"6.0": 2200, "8.0": 6000})   # the day's last counts
    _reading_on(world, alice.owned, "3470779", "2026-11-12T09:00:00", {"6.0": 9900, "8.0": 9900})   # an earlier pick: left out
    _reading_on(world, alice.owned, "2317611", "2026-11-13T09:00:00", {"2.0": 100})                 # no price at 7.0: left out
    body = world.ok(alice, "GET", f"{COLLECTION}/{alice.owned}/market-value").json()
    assert body["history"] == [{"date": "2026-11-10", "average": 35.0}, {"date": "2026-11-11", "average": 41.0}]
    with world.factory() as db:                                # a new locked grade reprices every day
        db.get(db_models.Collection, alice.owned).grade = Decimal("6.0")
        db.commit()
    body = world.ok(alice, "GET", f"{COLLECTION}/{alice.owned}/market-value").json()
    assert body["history"] == [{"date": "2026-11-10", "average": 20.0}, {"date": "2026-11-11", "average": 22.0}]


def test_a_comic_not_matched_has_no_history(world, pc):
    alice = world.alice
    body = world.ok(alice, "POST", f"{COLLECTION}/{alice.owned}/market-value/search", json={}).json()
    assert body["history"] == []


# 15 Nov evening: the rule was "not read in the last 20 hours", so prices read at 18:32 ET (the restart's catch-up) made
# the 04:00 run skip every comic and the chart missed a day. The rule is the node's calendar day: a comic not yet read
# today (node time) is read; one read earlier today is left alone.
def test_the_daily_run_reads_a_comic_read_yesterday_evening_and_leaves_one_read_today(world, pc, monkeypatch):
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    monkeypatch.setenv("NODE_TIMEZONE", "America/New_York")
    ny = ZoneInfo("America/New_York")
    alice = world.alice
    world.ok(alice, "POST", f"{COLLECTION}/{alice.owned}/market-value/search", json={})
    world.ok(alice, "PUT", f"{COLLECTION}/{alice.owned}/market-value/match", json={"product_id": "2317611"})

    def read_at(moment):
        with world.factory() as db:
            for reading in db.query(db_models.MarketValueReading).filter_by(collection_id=alice.owned):
                reading.fetched_at = moment.astimezone(timezone.utc)   # SQLite keeps no offset; stored as UTC, as live
            db.commit()

    four_am = datetime(2026, 11, 16, 4, 0, tzinfo=ny)
    read_at(datetime(2026, 11, 15, 18, 32, tzinfo=ny))          # 9.5 hours before, but yesterday
    with world.factory() as db:
        assert market_values.daily_refresh(db, pc, [alice.sub], now=four_am) == {"refreshed": 1, "fresh": 0, "failed": 0}
    read_at(datetime(2026, 11, 16, 1, 0, tzinfo=ny))            # earlier today
    with world.factory() as db:
        assert market_values.daily_refresh(db, pc, [alice.sub], now=four_am) == {"refreshed": 0, "fresh": 1, "failed": 0}


@pytest.mark.parametrize("consumer", ["book", "collection", "daily"])
def test_old_refresh_finishes_after_owner_switches_edition(world, pc, monkeypatch, consumer):
    from datetime import datetime, timedelta, timezone

    alice = world.alice
    path = f"{COLLECTION}/{alice.owned}/market-value"
    old, selected = "2317611", "3470779"
    clock = datetime(2026, 11, 15, 23, 55, tzinfo=timezone.utc)
    monkeypatch.setenv("NODE_TIMEZONE", "UTC")
    monkeypatch.setattr(market_values, "_now", lambda: clock)
    world.ok(alice, "POST", path + "/search", json={})
    world.ok(alice, "PUT", path + "/match", json={"product_id": old})
    _age_readings(world, alice.owned, 25)
    fetched = []

    def answer(product_id):
        nonlocal clock
        fetched.append(product_id)
        if product_id == old:
            # While the old request is outstanding, the owner picks another edition.
            world.ok(alice, "PUT", path + "/match", json={"product_id": selected})
            clock += timedelta(minutes=10)  # only the old response arrives on the next node day
        cents = 100 if product_id == old else 900
        return {"id": product_id, "new-price": cents, "graded-price": cents}

    monkeypatch.setattr(pc, "product", answer)

    def daily():
        with world.factory() as db:
            return market_values.daily_refresh(db, pc, [alice.sub])

    assert daily()["refreshed"] == 1
    book = world.ok(alice, "GET", path).json()
    assert book["match"]["product_id"] == selected
    assert book["history"] == [{"date": "2026-11-15", "average": 9.0}]
    if consumer == "daily":
        assert daily() == {"refreshed": 1, "fresh": 0, "failed": 0}
        assert daily() == {"refreshed": 0, "fresh": 1, "failed": 0}
        assert fetched == [old, selected, selected]
    else:
        value = book["value"] if consumer == "book" else world.ok(
            alice, "GET", f"{COLLECTION}/market-values"
        ).json()["values"][alice.owned]
        assert (value["product_id"], value["average"]) == (selected, 9.0)


@pytest.mark.asyncio
async def test_overlapping_startup_and_scheduled_refresh_fetch_each_comic_once(world, tmp_path, monkeypatch):
    import asyncio
    from threading import Event
    from uuid import uuid4

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.core import database

    if os.environ.get("TWO_ACCOUNT_TEST_DATABASE_URL"):
        assert world.engine.dialect.name == "postgresql"
    factory = world.factory
    if world.engine.dialect.name == "sqlite":
        # The scheduler threads need independent connections to the same database.
        engine = create_engine(f"sqlite:///{tmp_path / 'overlap.db'}")
        for model in (db_models.Collection, db_models.MarketValueMatch, db_models.MarketValueReading):
            model.__table__.create(engine)
        factory = sessionmaker(bind=engine)

    reader = str(uuid4())
    with factory.begin() as db:
        for product in ("first", "second"):
            comic = str(uuid4())
            db.add(db_models.Collection(id=comic, user_id=reader, title=product))
            db.add(db_models.MarketValueMatch(user_id=reader, collection_id=comic, source=market_values.SOURCE,
                                              state="matched", product_id=product))

    first_call, contender, duplicate, release = (Event() for _ in range(4))
    calls = []
    def product(product_id):
        calls.append(product_id)
        if len(calls) == 1:
            first_call.set()
            assert release.wait(10)
        elif product_id == calls[0]:
            duplicate.set()
        return PRODUCT

    fake = FakePriceCharting()
    monkeypatch.setattr(fake, "product", product)
    monkeypatch.setattr(market_values, "client", lambda: fake)
    monkeypatch.setattr(database, "get_session_factory", lambda: factory)
    monkeypatch.setenv("PRICECHARTING_VIEWER_IDS", reader)
    monkeypatch.setenv("PRICING_PROVIDER_KEY", FAKE_KEY)
    scheduler = await market_values.start_refresh_scheduler()
    try:
        scheduler.pause()
        assert await asyncio.to_thread(first_call.wait, 5)
        job = scheduler.get_job(market_values.REFRESH_JOB_ID)

        def scheduled_run():
            contender.set()
            return job.func()

        scheduled = asyncio.create_task(asyncio.to_thread(scheduled_run))
        try:
            assert await asyncio.to_thread(contender.wait, 5)
            await asyncio.to_thread(duplicate.wait, 0.5)
        finally:
            release.set()
        await asyncio.wait_for(asyncio.gather(scheduler._catch_up, scheduled), timeout=10)
        with factory() as db:
            readings = db.query(db_models.MarketValueReading).filter_by(user_id=reader).all()
        assert (sorted(calls), sorted(row.product_id for row in readings)) == (
            ["first", "second"], ["first", "second"],
        )
    finally:
        release.set()
        await market_values.stop_refresh_scheduler()
        if world.engine.dialect.name == "sqlite":
            engine.dispose()
