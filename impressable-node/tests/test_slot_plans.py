"""wo20260822A tests: slot plan config, loader, endpoints, plan-locking."""

import pytest
from fastapi.testclient import TestClient

from app.core import slot_plans
from app.core.slot_plans import SlotPlanNotFound


@pytest.fixture(autouse=True)
def _reload():
    slot_plans.reload_slot_plans()
    yield
    slot_plans.reload_slot_plans()


class TestConfigValidation:
    def test_shipped_config_is_valid(self):
        plans = slot_plans._load()
        slot_plans.validate_slot_plans(plans)  # must not raise

    def test_unknown_archetype_rejected(self):
        plans = {
            "plans": {
                "p": {
                    "version": 1,
                    "slots": [
                        {"id": "a", "archetype": "diagonal", "order": 1,
                         "required_for_capture": True,
                         "required_for_finalization": True,
                         "guide_text_key": "g"}
                    ],
                }
            }
        }
        with pytest.raises(slot_plans.SlotPlanValidationError):
            slot_plans.validate_slot_plans(plans)

    def test_order_gap_rejected(self):
        plans = {
            "plans": {
                "p": {
                    "version": 1,
                    "slots": [
                        {"id": "a", "archetype": "flat", "order": 1,
                         "required_for_capture": True,
                         "required_for_finalization": True,
                         "guide_text_key": "g"},
                        {"id": "b", "archetype": "flat", "order": 3,
                         "required_for_capture": True,
                         "required_for_finalization": True,
                         "guide_text_key": "g"},
                    ],
                }
            }
        }
        with pytest.raises(slot_plans.SlotPlanValidationError):
            slot_plans.validate_slot_plans(plans)

    def test_dangling_slab_switch_rejected(self):
        plans = {
            "plans": {
                "p": {
                    "version": 1,
                    "slab_switches_to": "nope",
                    "slots": [
                        {"id": "a", "archetype": "flat", "order": 1,
                         "required_for_capture": True,
                         "required_for_finalization": True,
                         "guide_text_key": "g"}
                    ],
                }
            }
        }
        with pytest.raises(slot_plans.SlotPlanValidationError):
            slot_plans.validate_slot_plans(plans)

    def test_missing_requiredness_flag_rejected(self):
        plans = {
            "plans": {
                "p": {
                    "version": 1,
                    "slots": [
                        {"id": "a", "archetype": "flat", "order": 1,
                         "required_for_capture": True,
                         "guide_text_key": "g"}
                    ],
                }
            }
        }
        with pytest.raises(slot_plans.SlotPlanValidationError):
            slot_plans.validate_slot_plans(plans)


class TestAccessors:
    def test_get_known_plan(self):
        plan = slot_plans.get_slot_plan("raw_premium_v2")
        assert [s["id"] for s in plan["slots"]] == [
            "front_flat", "front_angled", "back_flat", "back_angled",
            "centerfold",
        ]

    def test_get_unknown_plan_raises(self):
        with pytest.raises(slot_plans.SlotPlanNotFound):
            slot_plans.get_slot_plan("nonexistent")

    def test_list_includes_all_seven(self):
        names = {p["name"] for p in slot_plans.list_slot_plans()}
        assert names == {
            "raw_premium_v2", "raw_premium_v1", "slab_v1", "web_import_v1",
            "legacy_premium_v1", "audit_single_v1", "five_view_acquisition_v1",
        }

    def test_legacy_requiredness_preserved(self):
        required = slot_plans.finalize_required_slots("legacy_premium_v1")
        assert required == {"front_flat", "back_flat"}

    def test_raw_v2_requiredness_is_unchanged(self):
        required = slot_plans.finalize_required_slots("raw_premium_v2")
        assert required == {
            "front_flat", "front_angled", "back_flat", "back_angled", "centerfold",
        }

    def test_five_view_acquisition_requires_every_canonical_view(self):
        required = slot_plans.finalize_required_slots("five_view_acquisition_v1")
        assert required == {
            "front_flat", "front_angled", "back_flat", "back_angled", "centerfold",
        }
        assert slot_plans.get_slot_plan("five_view_acquisition_v1")["slab_switches_to"] is None

    def test_acquisition_capture_completion_is_configured_without_tightening_raw(self):
        assert slot_plans.capture_submission_required_slots("raw_premium_v2") == {
            "front_flat", "back_flat"
        }
        assert slot_plans.capture_submission_required_slots("five_view_acquisition_v1") == {
            "front_flat", "front_angled", "back_flat", "back_angled", "centerfold",
        }

    def test_capture_api_capability_is_explicit_and_fail_closed(self):
        assert slot_plans.capture_api_plan("raw_premium_v2")["capture_api_enabled"]
        assert slot_plans.capture_api_plan("five_view_acquisition_v1")["capture_api_enabled"]
        with pytest.raises(SlotPlanNotFound):
            slot_plans.capture_api_plan("slab_v1")

    def test_capture_api_plan_without_override_must_include_default_submission_slots(self):
        plans = slot_plans._load()
        plans["plans"]["raw_premium_v2"]["slots"] = [
            slot
            for slot in plans["plans"]["raw_premium_v2"]["slots"]
            if slot["id"] != "back_flat"
        ]
        for order, slot in enumerate(plans["plans"]["raw_premium_v2"]["slots"], start=1):
            slot["order"] = order

        with pytest.raises(
            slot_plans.SlotPlanValidationError,
            match="capture_submission_default_required_slots",
        ):
            slot_plans.validate_slot_plans(plans)


class TestEndpoints:
    @pytest.fixture()
    def client(self):
        from app.main import app

        return TestClient(app)

    def test_list_plans(self, client):
        resp = client.get("/grading-pipeline/slot-plans")
        assert resp.status_code == 200
        names = {p["name"] for p in resp.json()["plans"]}
        assert "raw_premium_v2" in names

    def test_list_plans_includes_slots_for_every_plan(self, client):
        # wo20260822A contract: every listed plan carries its full slots array.
        # wo20260822G: each slot additionally carries a resolved guide object.
        resp = client.get("/grading-pipeline/slot-plans")
        assert resp.status_code == 200
        plans = resp.json()["plans"]
        core = {
            e["name"]: e for e in slot_plans.list_slot_plans(full=True)
        }
        assert {p["name"] for p in plans} == set(core)
        for plan in plans:
            core_slots = core[plan["name"]]["slots"]
            assert len(plan["slots"]) == len(core_slots)
            for served, expected in zip(plan["slots"], core_slots):
                for key, value in expected.items():
                    assert served[key] == value
                guide = served["guide"]
                assert guide["key"] == expected["guide_text_key"]
                assert guide["title"]
                assert isinstance(guide["body"], str)
            assert isinstance(plan["slots"], list) and plan["slots"]
            assert set(plan) >= {
                "name", "version", "deprecated", "capture_api_enabled",
                "slab_switches_to", "slots",
            }
            assert [s["id"] for s in plan["slots"]] == slot_plans.plan_slot_ids(
                plan["name"]
            )

    def test_get_plan(self, client):
        resp = client.get("/grading-pipeline/slot-plans/raw_premium_v2")
        assert resp.status_code == 200
        assert len(resp.json()["slots"]) == 5

    def test_get_plan_404(self, client):
        resp = client.get("/grading-pipeline/slot-plans/nope")
        assert resp.status_code == 404
        assert resp.json()["detail"]["code"] == "unknown_slot_plan"

    def test_switch_plan_denied_without_session_plan(self, client):
        # wo20260822B: sessions are owned; act as the owner via X-User-Id
        # (dev fallbacks). An owned session with NO declared plan still
        # rejects a switch with the plan conflict.
        from app.services.harness_pipeline import harness_pipeline as svc

        svc.get_or_create_session("unittest-nosuch", user_id="unittest-owner")
        resp = client.post(
            "/grading-pipeline/sessions/unittest-nosuch/switch-plan",
            json={"to": "slab_v1"},
            headers={"X-User-Id": "unittest-owner"},
        )
        assert resp.status_code == 409
        assert resp.json()["detail"]["code"] == "plan_switch_not_allowed"
        _session_cleanup("unittest-nosuch")

    def test_switch_plan_wrong_target_denied(self, client):
        from app.services.harness_pipeline import harness_pipeline as svc

        session = svc.get_or_create_session(
            "unittest-switch-denied", user_id="unittest-owner"
        )
        session["slot_plan"] = "slab_v1"
        resp = client.post(
            "/grading-pipeline/sessions/unittest-switch-denied/switch-plan",
            json={"to": "slab_v1"},
            headers={"X-User-Id": "unittest-owner"},
        )
        assert resp.status_code == 409
        _session_cleanup("unittest-switch-denied")

    def test_switch_plan_allowed_raw_to_slab(self, client):
        from app.services.harness_pipeline import harness_pipeline as svc

        svc.get_or_create_session(
            "unittest-switch-ok", user_id="unittest-owner"
        )["slot_plan"] = (
            "raw_premium_v2"
        )
        resp = client.post(
            "/grading-pipeline/sessions/unittest-switch-ok/switch-plan",
            json={"to": "slab_v1"},
            headers={"X-User-Id": "unittest-owner"},
        )
        assert resp.status_code == 200
        assert resp.json()["slot_plan"] == "slab_v1"

    def test_acquisition_plan_cannot_switch_to_two_view_slab(self, client):
        from app.services.harness_pipeline import harness_pipeline as svc

        comic_id = "unittest-acquisition-no-slab"
        try:
            svc.get_or_create_session(comic_id, user_id="unittest-owner")["slot_plan"] = (
                "five_view_acquisition_v1"
            )
            resp = client.post(
                f"/grading-pipeline/sessions/{comic_id}/switch-plan",
                json={"to": "slab_v1"},
                headers={"X-User-Id": "unittest-owner"},
            )
            assert resp.status_code == 409
            assert resp.json()["detail"]["code"] == "plan_switch_not_allowed"
        finally:
            _session_cleanup(comic_id)

    def test_switch_on_unseen_comic_gets_404_and_creates_nothing(self, client):
        # Session-squatting fix (wo20260822D): switch-plan must NOT create
        # sessions. An authenticated caller probing an unseen comic_id gets
        # 404 and the session store is left untouched — otherwise the probe
        # would squat an empty ownerless session that permanently blocks the
        # real owner's later plan switches.
        from app.services.premium_pipeline import _sessions

        comic_id = "unittest-switch-unseen"
        try:
            resp = client.post(
                f"/grading-pipeline/sessions/{comic_id}/switch-plan",
                json={"to": "slab_v1"},
                headers={"X-User-Id": "unittest-prober"},  # dev-fallback auth
            )
            assert resp.status_code == 404
            assert resp.json()["detail"] == "Session not found"
            assert comic_id not in _sessions
        finally:
            _session_cleanup(comic_id)


class TestListSlotPlansFull:
    """wo20260822B: list_slot_plans(full=True) returns the enriched shape."""

    def test_default_shape_unchanged(self):
        for entry in slot_plans.list_slot_plans():
            assert set(entry) == {
                "name", "version", "deprecated", "capture_api_enabled",
            }

    def test_full_includes_slots_and_switch_target(self):
        entries = {e["name"]: e for e in slot_plans.list_slot_plans(full=True)}
        raw1 = entries["raw_premium_v1"]
        assert [s["id"] for s in raw1["slots"]] == [
            "front_flat", "front_angled", "back_flat", "back_angled",
            "spine", "centerfold",
        ]
        assert raw1["slab_switches_to"] == "slab_v1"
        assert entries["slab_v1"]["slab_switches_to"] is None

    def test_full_matches_get_slot_plan_payload(self):
        for entry in slot_plans.list_slot_plans(full=True):
            full = slot_plans.get_slot_plan(entry["name"])
            assert entry["slots"] == full.get("slots", [])
            assert entry["slab_switches_to"] == full.get("slab_switches_to")

    def test_archive_required_slots_match_completion_rules(self):
        for entry in slot_plans.list_slot_plans(full=True):
            if entry["capture_api_enabled"]:
                assert set(entry["capture_submission_required_slots"]) == (
                    slot_plans.capture_submission_required_slots(entry["name"])
                )


class TestSwitchPlanAuth:
    """wo20260822B external-audit fix: switch-plan needs the session owner."""

    @pytest.fixture()
    def client(self):
        from app.main import app

        return TestClient(app)

    @pytest.fixture()
    def no_fallbacks(self, monkeypatch):
        from app.core import auth_policy

        monkeypatch.setattr(auth_policy, "dev_auth_fallbacks_allowed", lambda: False)
        monkeypatch.setattr(auth_policy, "x_user_id_allowed", lambda: False)

    @pytest.fixture()
    def owned_session(self):
        from app.services.harness_pipeline import harness_pipeline as svc

        comic_id = "unittest-switch-auth"
        svc.get_or_create_session(comic_id, user_id="jwt-owner")
        svc.get_or_create_session(comic_id)["slot_plan"] = "raw_premium_v2"
        yield comic_id
        _session_cleanup(comic_id)

    def _post(self, client, comic_id):
        return client.post(
            f"/grading-pipeline/sessions/{comic_id}/switch-plan",
            json={"to": "slab_v1"},
        )

    def test_unauthenticated_caller_gets_401(
        self, client, no_fallbacks, owned_session
    ):
        # No bearer token, no X-User-Id, dev fallbacks disabled.
        resp = self._post(client, owned_session)
        assert resp.status_code == 401

    def test_authenticated_owner_succeeds(self, client, owned_session):
        from app.core.auth import get_current_user_optional
        from app.main import app

        app.dependency_overrides[get_current_user_optional] = lambda: {
            "sub": "jwt-owner"
        }
        try:
            resp = self._post(client, owned_session)
        finally:
            app.dependency_overrides.pop(get_current_user_optional, None)
        assert resp.status_code == 200
        assert resp.json()["slot_plan"] == "slab_v1"

    def test_foreign_user_gets_404_session_not_found(
        self, client, owned_session
    ):
        from app.core.auth import get_current_user_optional
        from app.main import app

        app.dependency_overrides[get_current_user_optional] = lambda: {
            "sub": "someone-else"
        }
        try:
            resp = self._post(client, owned_session)
        finally:
            app.dependency_overrides.pop(get_current_user_optional, None)
        # 404 rather than 403: do not reveal other users' sessions exist.
        assert resp.status_code == 404
        assert resp.json()["detail"] == "Session not found"

    def test_unauthenticated_probe_of_unseen_id_gets_401_and_creates_nothing(
        self, client, no_fallbacks
    ):
        # Session-squatting fix (wo20260822D): auth is resolved BEFORE the
        # existence check, so an anonymous caller probing an unseen comic_id
        # gets 401 — no existence oracle — and no session is created.
        from app.services.premium_pipeline import _sessions

        comic_id = "unittest-switch-anon-probe"
        try:
            resp = self._post(client, comic_id)
            assert resp.status_code == 401
            assert resp.json()["detail"]["code"] == "authentication_required"
            assert comic_id not in _sessions
        finally:
            _session_cleanup(comic_id)


def _session_cleanup(comic_id):
    """Remove a test session (helper for switch tests)."""
    from app.services.premium_pipeline import _sessions

    return _sessions.pop(comic_id, None)
