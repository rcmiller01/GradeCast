"""Key issues from the GCD copy (alpha plan M2.13, roadmap 1.5).

"Done when: keys show on collection rows with the GCD credit line."

A key here is what the Grand Comics Database's own records support: the first appearance of a
character, and an issue where a character's origin is told or a character dies. GCD records each
character's appearance in each story, with flags for flashback, origin and death. The rules:

- a character counts when it appears in at least 10 dated issues, so a one-off thug does not make an
  issue a key. Each key has a tier from its most-seen character (Robert, 12 Nov): a major key at 50
  issues or more, a key at 25 or more, a minor key at 10 or more;
- its first appearance is its earliest dated appearance that is not a flashback, in an issue that is
  not a variant; two issues on the same date make it unclear, and then neither is named;
- the same person indexed twice ("Batman (Bruce Wayne)" and "Bruce Wayne (Batman)") is named once.

The list is worked out offline from the GCD copy (``scripts/build_gcd_key_issues.py``) and shipped
with the API as a data file, so the server needs no GCD copy of its own. A comic is matched to it by
its GCD issue id when it has one, otherwise by title, issue number and year; without a year nothing is
claimed, because the same title and number exist in several volumes.
"""
from uuid import uuid4

import pytest

from app.services import key_issues

# --- a small GCD -----------------------------------------------------------------------------------

ISSUES = {
    15: {"series": "Amazing Fantasy", "series_began": 1962, "publisher": "Marvel", "number": "15", "key_date": "1962-08-00"},
    16: {"series": "The Amazing Spider-Man", "series_began": 1963, "publisher": "Marvel", "number": "1", "key_date": "1963-03-00"},
    17: {"series": "The Amazing Spider-Man", "series_began": 1963, "publisher": "Marvel", "number": "121", "key_date": "1973-06-00"},
    18: {"series": "Amazing Fantasy", "series_began": 1962, "publisher": "Marvel", "number": "15", "key_date": "1962-08-00",
         "is_variant": True},
    19: {"series": "Batman", "series_began": 1940, "publisher": "DC", "number": "1", "key_date": "1940-04-00"},
    20: {"series": "Detective Comics", "series_began": 1937, "publisher": "DC", "number": "38", "key_date": "1940-04-00"},
    21: {"series": "Undated Comics", "series_began": 1950, "publisher": "Other", "number": "1", "key_date": ""},
    22: {"series": "Batman", "series_began": 2011, "publisher": "DC", "number": "1", "key_date": "2011-11-00"},
    23: {"series": "Fantastic Four", "series_began": 1961, "publisher": "Marvel", "number": "48", "key_date": "1966-03-00"},
    24: {"series": "Fantastic Four", "series_began": 1961, "publisher": "Marvel", "number": "49", "key_date": "1966-04-00"},
}
CHARACTERS = {
    1: {"name": "Spider-Man", "disambiguation": "Peter Parker"},
    2: {"name": "Gwen Stacy", "disambiguation": "Spider-Man"},
    3: {"name": "Random Thug", "disambiguation": ""},
    4: {"name": "Robin", "disambiguation": "Dick Grayson"},
    5: {"name": "Batman", "disambiguation": "Bruce Wayne"},
    6: {"name": "Bruce Wayne", "disambiguation": "Batman"},
    7: {"name": "Talon", "disambiguation": "Court of Owls"},
    9: {"name": "Galactus", "disambiguation": ""},
    10: {"name": "Sidekick", "disambiguation": ""},
}


def appear(character_id, issue_id, flashback=0, origin=0, death=0):
    return {"character_id": character_id, "issue_id": issue_id, "is_flashback": flashback, "is_origin": origin, "is_death": death}


def filler(character_id, count, start=1000, base_year=1990):
    """Later appearances, so a character passes the threshold."""
    for number in range(count):
        ISSUES.setdefault(start + number, {"series": "Filler", "series_began": base_year, "publisher": "Marvel",
                                            "number": str(start + number), "key_date": f"{base_year + number // 12}-{number % 12 + 1:02d}-00"})
        yield appear(character_id, start + number)


def appearances():
    rows = [appear(1, 15, origin=1), appear(1, 16), appear(2, 16, flashback=0), appear(2, 17, death=1),
            appear(1, 18), appear(3, 15), appear(4, 19), appear(4, 20),
            appear(5, 15, flashback=1), appear(5, 19), appear(6, 19), appear(7, 22), appear(1, 21)]
    rows += list(filler(1, 40, 1000)) + list(filler(2, 30, 2000)) + list(filler(4, 30, 3000))
    rows += list(filler(5, 40, 4000)) + list(filler(6, 30, 5000)) + list(filler(7, 30, 6000, base_year=2012))
    rows += [appear(9, 23)] + list(filler(9, 60, 8000)) + [appear(10, 24)] + list(filler(10, 12, 9000))
    return rows


@pytest.fixture
def built():
    return key_issues.build(appearances(), ISSUES, CHARACTERS, built_at="2026-11-12", gcd_as_of="2026-11-01")


def entry(data, issue_id):
    return next((item for item in data["issues"] if item["issue_id"] == issue_id), None)


# --- what counts as a key ------------------------------------------------------------------------

def test_a_first_appearance_is_the_earliest_dated_appearance_that_is_not_a_flashback(built):
    assert entry(built, 15)["keys"] == [{"kind": "first_appearance", "names": ["Spider-Man"], "tier": "key"},
                                        {"kind": "origin", "names": ["Spider-Man"], "tier": "key"}]
    assert entry(built, 16)["keys"] == [{"kind": "first_appearance", "names": ["Gwen Stacy"], "tier": "key"}]
    assert entry(built, 17)["keys"] == [{"kind": "death", "names": ["Gwen Stacy"], "tier": "key"}]


def test_a_key_is_major_minor_or_plain_by_how_often_its_character_appears(built):
    """Robert, 12 Nov: "Major Key 50+, Key 25+, Minor Key 10+"."""
    assert entry(built, 23)["keys"] == [{"kind": "first_appearance", "names": ["Galactus"], "tier": "major"}]     # 61 issues
    assert entry(built, 24)["keys"] == [{"kind": "first_appearance", "names": ["Sidekick"], "tier": "minor"}]     # 13 issues
    assert built["tiers"] == {"major": 50, "key": 25, "minor": 10}


def test_a_character_seen_in_too_few_issues_makes_nothing_a_key(built):
    assert "Random Thug" not in str(built)


def test_variants_and_undated_issues_are_never_keys(built):
    assert entry(built, 18) is None and entry(built, 21) is None


def test_two_issues_on_the_same_date_make_a_first_appearance_unclear_and_neither_is_named(built):
    assert entry(built, 20) is None                                   # Robin: Batman #1 and Detective #38, both April 1940
    assert "Robin" not in str(entry(built, 19))
    assert built["unclear_first_appearances"] == 1


def test_the_same_person_indexed_twice_is_named_once_by_the_shorter_name(built):
    assert entry(built, 19)["keys"] == [{"kind": "first_appearance", "names": ["Batman"], "tier": "key"}]   # a flashback in AF #15 does not count


def test_the_file_says_where_it_comes_from_and_under_what_licence(built):
    assert built["source"] == "Grand Comics Database (comics.org)" and built["licence"] == "CC BY-SA 4.0"
    assert (built["built_at"], built["gcd_as_of"]) == ("2026-11-12", "2026-11-01")
    assert entry(built, 15)["series"] == "Amazing Fantasy" and entry(built, 15)["number"] == "15"


def test_a_hero_and_the_person_under_the_mask_are_named_once_when_gcd_links_them():
    """Found on the real copy: GCD indexes "Spider-Man (Peter Parker)" and a "Peter Parker" whose description
    does not say Spider-Man, so Amazing Fantasy #15 read "Peter Parker, Spider-Man". GCD links the two
    as aliases (relation type 2, "alias of"), and that link is what counts."""
    characters = {**CHARACTERS, 8: {"name": "Peter Parker", "disambiguation": ""}}
    rows = appearances() + [appear(8, 15)] + list(filler(8, 30, 7000))
    linked = key_issues.build(rows, ISSUES, characters, built_at="d", gcd_as_of="d", aliases=[(1, 8)])
    assert entry(linked, 15)["keys"][0] == {"kind": "first_appearance", "names": ["Spider-Man"], "tier": "key"}
    unlinked = key_issues.build(rows, ISSUES, characters, built_at="d", gcd_as_of="d")
    assert entry(unlinked, 15)["keys"][0]["names"] == ["Spider-Man", "Peter Parker"]


# --- matching a comic in a collection -------------------------------------------------------------

@pytest.fixture
def using(built):
    key_issues.use(built)
    yield key_issues
    key_issues.use(None)


@pytest.mark.parametrize("item", [
    {"gcd_issue_id": 15, "title": "Something else entirely", "issue_number": "9", "year": None},
    {"gcd_issue_id": None, "title": "Amazing Fantasy", "issue_number": "15", "year": 1962},
    {"gcd_issue_id": None, "title": "amazing fantasy", "issue_number": "#015", "year": 1963},      # a year off is the same issue
    {"gcd_issue_id": None, "title": "The Amazing Fantasy", "issue_number": "15", "year": 1962},
])
def test_a_comic_is_matched_by_its_gcd_id_or_by_title_number_and_year(using, item):
    assert using.keys_for(item) == [{"kind": "first_appearance", "names": ["Spider-Man"], "more": 0, "tier": "key"},
                                    {"kind": "origin", "names": ["Spider-Man"], "more": 0, "tier": "key"}]


@pytest.mark.parametrize("item", [
    {"gcd_issue_id": 999, "title": "Amazing Fantasy", "issue_number": "15", "year": 1962},     # its own id says another issue
    {"gcd_issue_id": None, "title": "Amazing Fantasy", "issue_number": "15", "year": None},   # no year: several volumes may share it
    {"gcd_issue_id": None, "title": "Amazing Fantasy", "issue_number": "15", "year": 1975},
    {"gcd_issue_id": None, "title": "Amazing Fantasy", "issue_number": "16", "year": 1962},
    {"gcd_issue_id": None, "title": None, "issue_number": None, "year": None},
])
def test_nothing_is_claimed_without_a_sure_match(using, item):
    assert using.keys_for(item) == []


def test_the_year_tells_two_volumes_of_one_title_apart(using):
    assert using.keys_for({"title": "Batman", "issue_number": "1", "year": 1940})[0]["names"] == ["Batman"]
    assert using.keys_for({"title": "Batman", "issue_number": "1", "year": 2011})[0]["names"] == ["Talon"]


def test_at_most_three_names_are_given_with_a_count_of_the_rest(using, built):
    entry(built, 15)["keys"][0]["names"] = ["A", "B", "C", "D", "E"]
    assert using.keys_for({"gcd_issue_id": 15})[0] == {"kind": "first_appearance", "names": ["A", "B", "C"], "more": 2, "tier": "key"}


def test_with_no_key_list_shipped_nothing_is_claimed(monkeypatch, tmp_path):
    key_issues.use(None)
    monkeypatch.setattr(key_issues, "DATA_FILE", tmp_path / "absent.json")
    assert key_issues.keys_for({"title": "Amazing Fantasy", "issue_number": "15", "year": 1962}) == []


# --- the shipped list, from the real GCD copy ----------------------------------------------------

@pytest.mark.parametrize("title, number, year, name", [
    ("Amazing Fantasy", "15", 1962, "Spider-Man"),
    ("Detective Comics", "27", 1939, "Batman"),
    ("The X-Men", "1", 1963, "Cyclops"),
    ("The Amazing Spider-Man", "129", 1974, "Punisher"),
    ("The New Mutants", "98", 1991, "Deadpool"),
])
def test_the_shipped_list_names_well_known_first_appearances(title, number, year, name):
    key_issues.use(None)
    data = key_issues.load()
    assert data is not None and data["licence"] == "CC BY-SA 4.0", "the key list is not shipped"
    found = key_issues.keys_for({"title": title, "issue_number": number, "year": year})
    assert found and found[0]["kind"] == "first_appearance"
    assert any(name in shown for shown in found[0]["names"]), found
    assert found[0]["tier"] == "major"                                  # each of these characters is in hundreds of issues


# --- on the collection ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def world(tmp_path_factory):
    from tests.two_account_world import build_world

    patch = pytest.MonkeyPatch()
    try:
        yield build_world(tmp_path_factory.mktemp("keys"), patch)
    finally:
        patch.undo()


def test_a_key_issue_in_the_collection_says_so_in_the_list_and_on_its_own_page(world, using):
    made = world.ok(world.alice, "POST", "/api/collection/", json={
        "title": "Amazing Fantasy", "issue_number": "15", "year": 1962, "notes": f"keys-{uuid4().hex[:6]}"}).json()["item"]["id"]
    plain = world.ok(world.alice, "POST", "/api/collection/", json={"title": "Filler", "issue_number": "900", "year": 1999}).json()["item"]["id"]
    listed = {row["id"]: row for row in world.ok(world.alice, "GET", "/api/collection/", params={"limit": 500}).json()["items"]}
    assert listed[made]["keys"][0] == {"kind": "first_appearance", "names": ["Spider-Man"], "more": 0, "tier": "key"}
    assert listed[plain]["keys"] == []
    assert world.ok(world.alice, "GET", f"/api/collection/{made}").json()["keys"][1]["kind"] == "origin"
