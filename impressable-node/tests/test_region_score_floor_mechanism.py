"""Per-family region score floors, the mechanism (alpha plan M3, 3.4: "neutral default floors, with
production floors ... kept private").

The floors file in a copy of the code holds only the sets that copy's operator added; the public tree's
holds none, so its floors are neutral: with PREMIUM_REGION_SCORE_FLOORS unset only the global
PREMIUM_MIN_REGION_SCORE applies. The hosted service adds its own fitted sets to the file when it builds
its image. These tests use a floors file of their own.
"""
import json

import pytest

from app.services import region_score_floors as rsf


def write(tmp_path, sets):
    path = tmp_path / "floors.json"
    path.write_text(json.dumps({"schema_version": 1, "sets": sets}))
    return path


def test_with_no_set_named_the_floors_are_neutral(tmp_path, monkeypatch):
    monkeypatch.delenv(rsf.ENV, raising=False)
    assert rsf.active_floor_set(write(tmp_path, {"mine": {"floors": {"tear_chip": 0.1}}})) is None


def test_a_named_set_gives_each_family_its_floor_and_the_rest_the_global_one(tmp_path, monkeypatch):
    monkeypatch.setenv(rsf.ENV, "mine")
    active = rsf.active_floor_set(write(tmp_path, {"mine": {"floors": {"tear_chip": 0.1, "spine_issue": 0.2}}}))
    assert active.floor_for("tear_chip", 0.02) == 0.1
    assert active.floor_for("spine_stress", 0.02) == 0.2          # folded to spine_issue
    assert active.floor_for("stain", 0.02) == 0.02                 # not in the set: the global floor


def test_a_set_the_file_does_not_have_leaves_the_floors_neutral(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv(rsf.ENV, "theirs")
    assert rsf.active_floor_set(write(tmp_path, {"mine": {"floors": {"tear_chip": 0.1}}})) is None
    assert "theirs" in caplog.text


def test_the_floors_file_in_this_copy_is_well_formed():
    data = json.loads(rsf.CONFIG_PATH.read_text())
    assert isinstance(data["sets"], dict)
    for name, entry in data["sets"].items():
        assert all(0 <= float(value) <= 1 for value in entry["floors"].values()), name

@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf"), -0.001, 1.001, 10**400, True, False],
                         ids=["nan", "inf", "negative-inf", "below-zero", "above-one", "overflow", "true", "false"])
def test_invalid_family_floor_disables_whole_set(tmp_path, monkeypatch, caplog, value):
    monkeypatch.setenv(rsf.ENV, "fixture")
    path = write(tmp_path, {"fixture": {"floors": {"stain": 0.3, "tear_chip": value}}})
    assert rsf.active_floor_set(path) is None
    assert "fixture" in caplog.text and "per-family floors off" in caplog.text


def test_family_floors_accept_both_endpoints(tmp_path, monkeypatch):
    monkeypatch.setenv(rsf.ENV, "fixture")
    path = write(tmp_path, {"fixture": {"floors": {"stain": "0", "tear_chip": 1}}})
    assert rsf.active_floor_set(path).floors == {"stain": 0.0, "tear_chip": 1.0}
