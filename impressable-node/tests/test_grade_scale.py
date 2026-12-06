"""Served grade scale: GET /grading-pipeline/grade-scale.

Written BEFORE the implementation. Clients print a short label beside every grade (NM/M, VF-, ...)
but must not compile a table of them (mobile/CLAUDE.md: never hardcode what the server serves). The ladder
itself stays single-sourced in grading_rules.json (score_bands); only the short codes are new config.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.condition_grading import score_bands

CONFIG = Path(__file__).resolve().parents[1] / "app" / "config"


def _short_codes() -> dict:
    return json.loads((CONFIG / "grade_scale_short_codes.json").read_text())["short"]


@pytest.fixture
def client():
    from app.api import routes_grade_scale

    app = FastAPI()
    app.include_router(routes_grade_scale.router, prefix="/grading-pipeline")
    return TestClient(app)


def test_every_rung_of_the_ladder_has_a_short_code_and_no_code_is_orphaned():
    rungs = {band.grade for band in score_bands()}
    codes = _short_codes()
    assert set(codes) == rungs, "short codes must cover exactly the grading_rules ladder"


def test_short_codes_are_unique_and_short_enough_for_a_pill():
    codes = list(_short_codes().values())
    assert len(set(codes)) == len(codes)
    assert all(1 <= len(code) <= 6 for code in codes)


def test_the_endpoint_serves_the_ladder_from_the_rules_not_a_second_copy(client):
    body = client.get("/grading-pipeline/grade-scale").json()
    served = [(r["grade_str"], r["label"]) for r in body["rungs"]]
    expected = [(b.grade, b.label) for b in sorted(score_bands(), key=lambda b: -float(b.grade))]
    assert served == expected


def test_rungs_are_highest_first_with_numeric_grades_and_short_codes(client):
    body = client.get("/grading-pipeline/grade-scale").json()
    grades = [r["grade"] for r in body["rungs"]]
    assert grades == sorted(grades, reverse=True)
    assert all(isinstance(g, float) for g in grades)
    assert all(r["short"] for r in body["rungs"])
    assert body["version"] == 1


@pytest.mark.parametrize(
    "grade, label, short",
    [(10.0, "Gem Mint", "GM"), (9.8, "Near Mint/Mint", "NM/M"), (9.4, "Near Mint", "NM"),
     (7.5, "Very Fine-", "VF-"), (6.0, "Fine", "FN"), (4.0, "Very Good", "VG"), (0.5, "Poor", "PR")],
)
def test_known_rungs(client, grade, label, short):
    rung = next(r for r in client.get("/grading-pipeline/grade-scale").json()["rungs"] if r["grade"] == grade)
    assert (rung["label"], rung["short"]) == (label, short)


def test_the_response_is_cacheable_because_it_only_changes_with_a_release(client):
    response = client.get("/grading-pipeline/grade-scale")
    assert "max-age" in response.headers.get("cache-control", "")


def test_it_is_mounted_on_the_canonical_router_only_never_under_premium_grading():
    from app import main

    paths = {getattr(route, "path", "") for route in main.app.routes}
    assert "/grading-pipeline/grade-scale" in paths
    assert "/premium-grading/grade-scale" not in paths
