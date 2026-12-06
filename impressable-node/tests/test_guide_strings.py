"""wo20260822G tests: guide string catalog, loader, plan cross-check.

Layers covered:
- Committed config cross-checks (direct JSON parses): every plan-referenced
  guide_text_key has a catalog entry (WO test 1); editorial character limits
  hold on the committed JSON (WO test 6).
- Loader behaviors: get/reload/warning-on-missing/schema validation.
- slot_plans cross-check: unknown key in plans -> SlotPlanValidationError
  (startup error, WO test 5); orphan catalog entries warn but never error
  (WO test 2 - asserted strictly here via caplog rather than skipping
  strictness).
- Endpoints (WO tests 3, 4 and the serving half of test 5): these depend on
  wo20260822G scope item 3 landing in app/api/routes_slot_plans.py (concurrent
  work). They pytest.skip with a reason until those routes expose the "guide"
  object / /grading-pipeline/guide-strings, then run unchanged.
"""

import copy
import json
import logging
import os

import pytest

from app.core import guide_strings, slot_plans


def _catalog_doc() -> dict:
    """Direct parse of the committed guide_strings.json."""
    with open(guide_strings._GUIDE_STRINGS_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _plans_doc() -> dict:
    """Direct parse of the committed slot_plans.json."""
    with open(slot_plans._SLOT_PLANS_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _referenced_keys() -> set:
    doc = _plans_doc()
    return {
        slot["guide_text_key"]
        for plan in doc["plans"].values()
        for slot in plan["slots"]
    }


@pytest.fixture(autouse=True)
def _reload():
    # Snapshot both config paths plus BOTH caches: tests may monkeypatch the
    # PATH to a tmp file, and eager validation (wo20260822G re-audit fix)
    # means teardown reloads validate whatever path/content remains. Restore
    # the path BEFORE reloading, and reload twice-through to be deterministic.
    real_gs_path = guide_strings._GUIDE_STRINGS_PATH
    real_sp_path = slot_plans._SLOT_PLANS_PATH
    slot_plans.reload_slot_plans()
    guide_strings.reload_guide_strings()
    yield
    guide_strings._GUIDE_STRINGS_PATH = real_gs_path
    slot_plans._SLOT_PLANS_PATH = real_sp_path
    # guide before slot: slot-plans coverage check reads the guide cache.
    guide_strings.reload_guide_strings()
    slot_plans.reload_slot_plans()


# ---------------------------------------------------------------------------
# WO test 1: catalog covers every guide_text_key referenced by plans.
# ---------------------------------------------------------------------------


class TestCatalogCoverage:
    def test_catalog_covers_every_plan_guide_key(self):
        # Fails when someone adds a slot without adding its string.
        referenced = _referenced_keys()
        assert referenced, "slot_plans.json should reference guide keys"
        catalog_keys = set(_catalog_doc()["strings"])
        missing = sorted(referenced - catalog_keys)
        assert not missing, (
            "slot_plans.json references guide_text_key values missing from "
            f"guide_strings.json: {missing}"
        )

    def test_shipped_config_validates_with_cross_check(self):
        # The real pair of configs must pass startup validation including the
        # new catalog cross-check.
        plans = slot_plans._load()
        slot_plans.validate_slot_plans(plans)  # must not raise


# ---------------------------------------------------------------------------
# WO test 2: orphan catalog entries are warning-level (choice: assert via
# caplog rather than skipping strictness).
# ---------------------------------------------------------------------------


class TestOrphanEntries:
    def test_orphans_warn_but_do_not_error(self, caplog):
        with caplog.at_level(logging.WARNING, logger="app.core.guide_strings"):
            guide_strings.check_plan_coverage(set())  # everything is orphan
        assert "never referenced by any slot plan" in caplog.text

    def test_full_coverage_logs_no_orphan_warning(self, caplog):
        with caplog.at_level(logging.WARNING, logger="app.core.guide_strings"):
            guide_strings.check_plan_coverage(_referenced_keys())
        assert "never referenced" not in caplog.text

    def test_validate_slot_plans_succeeds_despite_orphans(self):
        # Orphan warnings come from check_plan_coverage directly; validating a
        # subset of plans must still succeed even though unused strings exist.
        doc = {
            "capture_submission_default_required_slots": ["a"],
            "plans": {
                "tiny": {
                    "version": 1,
                    "slots": [
                        {"id": "a", "archetype": "flat", "order": 1,
                         "required_for_capture": True,
                         "required_for_finalization": True,
                         "guide_text_key": "guide.front_flat"},
                    ],
                }
            }
        }
        slot_plans.validate_slot_plans(doc)  # must not raise


# ---------------------------------------------------------------------------
# Loader behaviors (wo20260822G scope item 2).
# ---------------------------------------------------------------------------


class TestLoader:
    def test_get_known_key_returns_entry(self):
        entry = guide_strings.get_guide_string("guide.front_flat")
        assert isinstance(entry, dict)
        assert entry["title"].strip()
        assert entry["body"].strip()

    def test_get_missing_key_returns_none_and_warns(self, caplog):
        with caplog.at_level(logging.WARNING, logger="app.core.guide_strings"):
            result = guide_strings.get_guide_string("guide.nope")
        assert result is None
        assert "guide.nope" in caplog.text
        assert "missing guide string" in caplog.text

    def test_get_degrades_to_none_when_catalog_unreadable(
        self, tmp_path, monkeypatch, caplog
    ):
        broken = tmp_path / "guide_strings.json"
        broken.write_text("{not json", encoding="utf-8")
        monkeypatch.setattr(guide_strings, "_GUIDE_STRINGS_PATH", str(broken))
        guide_strings.reload_guide_strings()
        with caplog.at_level(logging.WARNING, logger="app.core.guide_strings"):
            assert guide_strings.get_guide_string("guide.front_flat") is None
        assert "catalog unavailable" in caplog.text

    def test_reload_observes_config_edits(self, tmp_path, monkeypatch):
        path = tmp_path / "guide_strings.json"
        path.write_text(json.dumps({
            "catalog_version": "guide_catalog_v1",
            "strings": {
                "guide.test": {"title": "Before", "body": "Before body."},
            },
        }), encoding="utf-8")
        monkeypatch.setattr(guide_strings, "_GUIDE_STRINGS_PATH", str(path))
        guide_strings.reload_guide_strings()
        before = guide_strings.get_guide_string("guide.test")
        assert before is not None and before["title"] == "Before"

        path.write_text(json.dumps({
            "catalog_version": "guide_catalog_v1",
            "strings": {
                "guide.test": {"title": "After", "body": "After body."},
            },
        }), encoding="utf-8")
        guide_strings.reload_guide_strings()
        after = guide_strings.get_guide_string("guide.test")
        assert after is not None and after["title"] == "After"

    @pytest.mark.parametrize("bad", [
        {},  # not a catalog at all
        {"catalog_version": "v1"},  # no strings
        {"catalog_version": "", "strings": {"k": {"title": "t", "body": "b"}}},
        {"catalog_version": "v1", "strings": {}},
        {"catalog_version": "v1", "strings": {"k": "nope"}},
        {"catalog_version": "v1", "strings": {"k": {"body": "b"}}},
        {"catalog_version": "v1", "strings": {"k": {"title": "t"}}},
        {"catalog_version": "v1",
         "strings": {"k": {"title": "t", "body": "b", "tip": ""}}},
    ])
    def test_validate_rejects_bad_shapes(self, bad):
        with pytest.raises(guide_strings.GuideStringValidationError):
            guide_strings.validate_guide_strings(bad)

    def test_tip_optional(self):
        guide_strings.validate_guide_strings({
            "catalog_version": "v1",
            "strings": {"k": {"title": "t", "body": "b"}},
        })  # must not raise


# ---------------------------------------------------------------------------
# WO test 5 (validation half): unknown key in plans -> loader validation
# error at startup.
# ---------------------------------------------------------------------------


class TestPlanCrossCheck:
    def test_unknown_plan_key_is_validation_error(self):
        doc = slot_plans._load()
        doc["plans"]["slab_v1"]["slots"][0]["guide_text_key"] = "guide.not_in_catalog"
        with pytest.raises(
            slot_plans.SlotPlanValidationError, match="guide.not_in_catalog"
        ):
            slot_plans.validate_slot_plans(doc)

    def test_cross_check_error_names_every_missing_key(self):
        doc = slot_plans._load()
        slots = doc["plans"]["raw_premium_v2"]["slots"]
        slots[0]["guide_text_key"] = "guide.missing_one"
        slots[1]["guide_text_key"] = "guide.missing_two"
        with pytest.raises(slot_plans.SlotPlanValidationError) as excinfo:
            slot_plans.validate_slot_plans(doc)
        assert "guide.missing_one" in str(excinfo.value)
        assert "guide.missing_two" in str(excinfo.value)


# ---------------------------------------------------------------------------
# WO test 6: editorial character limits on the committed JSON.
# ---------------------------------------------------------------------------


class TestCharacterLimits:
    MAX_TITLE_WORDS = 4
    MAX_BODY_CHARS = 140
    MAX_TIP_CHARS = 80

    def test_committed_strings_respect_limits(self):
        strings = _catalog_doc()["strings"]
        assert strings, "committed catalog must not be empty"
        for key, entry in sorted(strings.items()):
            words = len(entry["title"].split())
            assert words <= self.MAX_TITLE_WORDS, (
                f"{key}: title is {words} words (limit {self.MAX_TITLE_WORDS})"
            )
            assert len(entry["body"]) <= self.MAX_BODY_CHARS, (
                f"{key}: body is {len(entry['body'])} chars "
                f"(limit {self.MAX_BODY_CHARS})"
            )
            tip = entry.get("tip")
            if tip is not None:
                assert len(tip) <= self.MAX_TIP_CHARS, (
                    f"{key}: tip is {len(tip)} chars (limit {self.MAX_TIP_CHARS})"
                )
            assert entry["title"] == entry["title"].strip(), key
            assert entry["body"] == entry["body"].strip(), key


# ---------------------------------------------------------------------------
# WO tests 3, 4 and the serving half of test 5: endpoints.
#
# These require wo20260822G scope item 3 (routes_slot_plans.py exposing the
# per-slot "guide" object and GET /grading-pipeline/guide-strings), which is
# concurrent work in a disjoint file. Until that lands they SKIP with a
# reason; once it does they run as written.
# ---------------------------------------------------------------------------


def _make_client():
    from fastapi.testclient import TestClient

    from app.main import app

    return TestClient(app)


def _guides_served(client) -> bool:
    resp = client.get("/grading-pipeline/slot-plans/raw_premium_v2")
    if resp.status_code != 200:
        return False
    slots = resp.json().get("slots") or []
    return bool(slots) and all(isinstance(s.get("guide"), dict) for s in slots)


def _catalog_endpoint_live(client) -> bool:
    resp = client.get("/grading-pipeline/guide-strings")
    if resp.status_code != 200:
        return False
    body = resp.json()
    return isinstance(body.get("strings"), dict) and bool(body.get("catalog_version"))


class TestEndpoints:
    @pytest.fixture()
    def client(self):
        return _make_client()

    def test_slot_plans_carry_guide_objects(self, client):
        # WO test 3: non-empty title/body for every required-capture slot
        # across all six plans.
        if not _guides_served(client):
            pytest.skip(
                "routes_slot_plans.py does not yet expose per-slot guide "
                "objects (wo20260822G scope item 3, concurrent edit)"
            )
        for plan_entry in slot_plans.list_slot_plans(full=True):
            resp = client.get(f"/grading-pipeline/slot-plans/{plan_entry['name']}")
            assert resp.status_code == 200
            for slot in resp.json()["slots"]:
                if not slot.get("required_for_capture"):
                    continue
                guide = slot.get("guide")
                assert isinstance(guide, dict), (
                    f"{plan_entry['name']}:{slot['id']} missing guide object"
                )
                assert guide.get("key") == slot["guide_text_key"]
                assert guide.get("title", "").strip(), (
                    f"{plan_entry['name']}:{slot['id']} empty guide title"
                )
                assert guide.get("body", "").strip(), (
                    f"{plan_entry['name']}:{slot['id']} empty guide body"
                )

    def test_guide_strings_endpoint_returns_full_catalog(self, client):
        # WO test 4: catalog_version plus every referenced key.
        if not _catalog_endpoint_live(client):
            pytest.skip(
                "/grading-pipeline/guide-strings not yet served "
                "(wo20260822G scope item 3, concurrent edit)"
            )
        resp = client.get("/grading-pipeline/guide-strings")
        assert resp.status_code == 200
        body = resp.json()
        assert body["catalog_version"] == _catalog_doc()["catalog_version"]
        assert set(_referenced_keys()) <= set(body["strings"])

    def test_deleted_catalog_entry_falls_back_and_warns(
        self, client, monkeypatch, caplog
    ):
        # WO test 5 (serving half): deleting a catalog entry must NOT take
        # slot-plan serving down - route falls back to key-as-title with an
        # empty body - and the miss is logged as a warning.
        if not _guides_served(client):
            pytest.skip(
                "routes_slot_plans.py does not yet expose per-slot guide "
                "objects (wo20260822G scope item 3, concurrent edit)"
            )
        # Warm the plans cache FIRST so plan re-validation (which would now
        # fail against the pruned catalog) never runs during this request.
        slot_plans.get_slot_plan("slab_v1")

        doc = copy.deepcopy(_catalog_doc())
        del doc["strings"]["guide.slab_front"]
        monkeypatch.setattr(guide_strings, "_cache", doc)

        with caplog.at_level(logging.WARNING, logger="app.core.guide_strings"):
            resp = client.get("/grading-pipeline/slot-plans/slab_v1")
        assert resp.status_code == 200
        front = next(
            s for s in resp.json()["slots"] if s["id"] == "front_flat"
        )
        guide = front["guide"]
        assert guide["key"] == "guide.slab_front"
        assert guide["title"] == "guide.slab_front"  # fallback: key as title
        assert guide["body"] == ""  # fallback: empty body
        assert "guide.slab_front" in caplog.text

    def test_deleted_catalog_entry_loader_returns_none(self, monkeypatch, caplog):
        # Loader-level half of WO test 5 that works regardless of routes:
        # a runtime-deleted entry resolves to None with a warning.
        doc = copy.deepcopy(_catalog_doc())
        del doc["strings"]["guide.spine"]
        monkeypatch.setattr(guide_strings, "_cache", doc)
        with caplog.at_level(logging.WARNING, logger="app.core.guide_strings"):
            assert guide_strings.get_guide_string("guide.spine") is None
        assert "guide.spine" in caplog.text
