"""Possible duplicate: two live comics in one collection that share a slab cert number.

Written BEFORE the implementation. Cert numbers live in three places in practice:
the ``certification_number`` column and ``state_details`` keys ``cert_no`` and
``slab_cert_number`` (set through owned details). Matching ignores case and
surrounding spaces. Only live comics count; a comic in Recently deleted does not
flag anything. The flag is computed when read, so it appears on both rows and goes
away when one of them is deleted.
"""

from __future__ import annotations

import pytest

from tests.test_recently_deleted import (  # noqa: F401  (fixtures and helpers)
    NOW, OTHER, USER, add_comic, client, factory, raw_row, set_deleted_at,
)


def _flags(client_) -> dict:
    items = client_.get("/api/collection/").json()["items"]
    return {item["id"]: item.get("possible_duplicate") for item in items}


def test_every_listed_comic_carries_the_flag_and_it_defaults_to_false(client, factory):
    a = add_comic(factory, title="A")
    assert _flags(client) == {a: False}


def test_two_live_comics_with_the_same_cert_in_state_details_flag_each_other(client, factory):
    a = add_comic(factory, title="A", state_details={"cert_no": "1234567001"})
    b = add_comic(factory, title="B", state_details={"cert_no": "1234567001"})
    c = add_comic(factory, title="C", state_details={"cert_no": "7654321001"})
    assert _flags(client) == {a: True, b: True, c: False}


def test_matching_ignores_case_and_spaces(client, factory):
    a = add_comic(factory, title="A", state_details={"slab_cert_number": " ab-12 "})
    b = add_comic(factory, title="B", state_details={"slab_cert_number": "AB-12"})
    assert _flags(client) == {a: True, b: True}


def test_the_column_and_both_state_details_keys_all_count_as_the_same_cert(client, factory):
    a = add_comic(factory, title="A", certification_number="555")
    b = add_comic(factory, title="B", state_details={"cert_no": "555"})
    c = add_comic(factory, title="C", state_details={"slab_cert_number": "555"})
    assert _flags(client) == {a: True, b: True, c: True}


@pytest.mark.parametrize("blank", [None, "", "   "])
def test_blank_certs_never_match(client, factory, blank):
    a = add_comic(factory, title="A", state_details={"cert_no": blank})
    b = add_comic(factory, title="B", state_details={"cert_no": blank})
    c = add_comic(factory, title="C")
    assert _flags(client) == {a: False, b: False, c: False}


def test_another_owners_comic_with_the_same_cert_does_not_flag(client, factory):
    a = add_comic(factory, title="Mine", state_details={"cert_no": "999"})
    add_comic(factory, user=OTHER, title="Theirs", state_details={"cert_no": "999"})
    assert _flags(client) == {a: False}


def test_a_comic_in_recently_deleted_does_not_flag_a_live_one(client, factory):
    live = add_comic(factory, title="Live", state_details={"cert_no": "42"})
    gone = add_comic(factory, title="Gone", state_details={"cert_no": "42"})
    set_deleted_at(factory, gone, NOW)
    assert _flags(client) == {live: False}


def test_deleting_one_of_a_pair_clears_the_flag_on_the_other(client, factory):
    a = add_comic(factory, title="A", state_details={"cert_no": "7"})
    b = add_comic(factory, title="B", state_details={"cert_no": "7"})
    assert _flags(client) == {a: True, b: True}
    assert client.delete(f"/api/collection/{b}").status_code == 200
    assert _flags(client) == {a: False}


def test_the_single_item_route_carries_the_flag_too(client, factory):
    a = add_comic(factory, title="A", state_details={"cert_no": "7"})
    b = add_comic(factory, title="B", state_details={"cert_no": "7"})
    c = add_comic(factory, title="C")
    assert client.get(f"/api/collection/{a}").json()["possible_duplicate"] is True
    assert client.get(f"/api/collection/{c}").json()["possible_duplicate"] is False
    assert b


def test_restore_flags_a_duplicate_found_in_state_details_and_both_rows_then_show_the_tag(client, factory):
    first = add_comic(factory, title="First", state_details={"cert_no": "1234567001"})
    client.delete(f"/api/collection/{first}")
    second = add_comic(factory, title="Second", state_details={"slab_cert_number": "1234567001"})
    assert _flags(client) == {second: False}

    result = client.post("/api/collection/deleted/restore", json={"ids": [first]}).json()

    assert result["results"][first] == {"restored": True, "possible_duplicate": True}
    assert _flags(client) == {first: True, second: True}
    assert raw_row(factory, first).deleted_at is None


def test_restore_without_a_matching_live_cert_is_not_flagged(client, factory):
    first = add_comic(factory, title="First", state_details={"cert_no": "1"})
    client.delete(f"/api/collection/{first}")
    add_comic(factory, title="Other", state_details={"cert_no": "2"})
    result = client.post("/api/collection/deleted/restore", json={"ids": [first]}).json()
    assert result["results"][first]["possible_duplicate"] is False
