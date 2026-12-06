"""Focused tests for conservative census-to-GCD matching."""

from __future__ import annotations

from datetime import date, timedelta
import importlib.util
from pathlib import Path
import sys


MODULE_PATH = Path(__file__).parents[1] / "scripts" / "census_collector.py"
SPEC = importlib.util.spec_from_file_location("census_collector", MODULE_PATH)
assert SPEC and SPEC.loader
census = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = census
SPEC.loader.exec_module(census)


def issue(**overrides):
    values = {
        "gcd_issue_id": 20261,
        "title": "The Amazing Spider-Man",
        "issue_number": "39",
        "variant": "Regular Edition",
        "publication_year": 1966,
        "series_year": 1963,
        "publisher": "Marvel",
    }
    values.update(overrides)
    return census.GCDIssue(**values)


def test_source_key_is_stable_and_delimited():
    assert census.source_key("ab", "c") == census.source_key("ab", "c")
    assert census.source_key("ab", "c") != census.source_key("a", "bc")


def test_regular_edition_matches_blank_external_variant():
    assert census.normalized_variant("Regular Edition") == ""
    assert census.normalized_variant(" ") == ""


def test_cgc_match_requires_exact_issue_year_and_variant():
    rows = [
        {"title": "Amazing Spider-Man", "issueNumber": "39", "issueDate": "8/66", "numericYear": 1966, "publisher": "Marvel Comics", "variant": "", "masterID": "0001"},
        {"title": "Amazing Spider-Man", "issueNumber": "39", "issueDate": "2016", "numericYear": 2016, "publisher": "Marvel Comics", "variant": "", "masterID": "0002"},
    ]
    assert census.choose_cgc_search_match(issue(), rows)["masterID"] == "0001"


def test_cgc_ambiguous_match_is_skipped():
    row = {"title": "Amazing Spider-Man", "issueNumber": "39", "issueDate": "1966", "publisher": "Marvel", "variant": ""}
    assert census.choose_cgc_search_match(issue(), [row, dict(row)]) is None


def test_cgc_subcategory_uses_explicit_other_publishers_bucket():
    rows = [
        {"researchSubcategoryID": 2297, "name": "DC Comics"},
        {"researchSubcategoryID": 1, "name": "All Other Publishers"},
    ]
    assert census.choose_cgc_subcategory("DC", rows)["researchSubcategoryID"] == 2297
    assert census.choose_cgc_subcategory("St. John Publication", rows)["researchSubcategoryID"] == 1


def test_cgc_group_lookup_filters_server_side_by_title():
    url = census.cgc_groups_url(1, "Authentic Police Cases", 2)
    assert "researchSubcategoryID=1" in url
    assert "page=2" in url
    assert "keywords=Authentic+Police+Cases" in url


def test_cbcs_match_uses_grouped_variant_and_exact_year():
    rows = [
        {"Title": "Amazing Spider-Man", "Issue": "39", "Year": "1966", "Publisher": "Marvel", "VariantGrouped": ""},
        {"Title": "Amazing Spider-Man", "Issue": "39", "Year": "2023", "Publisher": "Marvel", "VariantGrouped": "Facsimile Edition"},
    ]
    assert census.choose_cbcs_search_match(issue(), rows) == rows[0]


def test_cbcs_search_retries_without_leading_the_only():
    assert census.cbcs_search_titles("The Amazing Spider-Man") == [
        "The Amazing Spider-Man",
        "Amazing Spider-Man",
    ]
    assert census.cbcs_search_titles("Action Comics") == ["Action Comics"]


def test_verified_publisher_aliases_remain_exact():
    assert census.publisher_matches("St. John", "St. John Publication")
    assert census.publisher_matches("David McKay", "David McKay Publishing")
    assert not census.publisher_matches("St. John", "David McKay Publishing")


def test_daily_cohort_rotates_all_issues_without_match_state():
    issues = [issue(gcd_issue_id=value) for value in range(1, 20)]
    first_day = date(2026, 8, 30)
    cohort_one = census.daily_cohort(issues, 10, first_day)
    cohort_two = census.daily_cohort(issues, 10, first_day + timedelta(days=1))
    ids_one = {item.gcd_issue_id for item in cohort_one}
    ids_two = {item.gcd_issue_id for item in cohort_two}
    assert len(ids_one) == len(ids_two) == 10
    assert ids_one | ids_two == set(range(1, 20))


def test_batch_size_is_bounded_before_database_access():
    try:
        census.run("cgc", 21)
    except ValueError as exc:
        assert "between 1 and 20" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_keychain_secret_never_uses_shell_or_stderr(monkeypatch):
    observed = {}

    class Result:
        returncode = 0
        stdout = "secret-value\n"

    def fake_run(command, **kwargs):
        observed["command"] = command
        observed["kwargs"] = kwargs
        return Result()

    monkeypatch.setattr(census.sys, "platform", "darwin")
    monkeypatch.setattr(census.subprocess, "run", fake_run)
    assert census.keychain_secret("comic-grader-cbcs-password") == "secret-value"
    assert observed["command"][0] == "/usr/bin/security"
    assert observed["kwargs"]["stderr"] is census.subprocess.DEVNULL
    assert "shell" not in observed["kwargs"]
