"""Jev router after the describer and advisory read after the judge."""

import asyncio
from types import SimpleNamespace

import pytest

from app.harness import jev
from app.harness.crop_service import CropService
from app.harness.lanes import FamilyLaneRuntime

NO = [{"physical_damage": "no", "what_is_visible": "clean cut edge", "family": "not_damage",
       "not_damage_kind": "normal_construction", "location_in_crop": "top"}]
YES = [{"physical_damage": "yes", "what_is_visible": "small chip", "family": "tear_chip",
        "not_damage_kind": "none", "location_in_crop": "top"}]


def _answers(**nouls):
    return {"answers": {name: {"noul": value} for name, value in nouls.items()}}


def test_router_settles_only_a_clean_no(monkeypatch):
    async def fake_call(state, questions, **_):
        text = state["describer_findings"][0]["what_is_visible"]
        risky = "sliver" in text
        return _answers(physical_irregularity=0.91 if risky else 0.05, hedged=0.04, unexplained=0.1)

    monkeypatch.setattr(jev, "jev_call", fake_call)
    clean = asyncio.run(jev.route_describer_no(features=NO, proposed_class="tear_chip",
                                               view="front_flat", max_risk=0.4))
    sliver = asyncio.run(jev.route_describer_no(
        features=[{**NO[0], "what_is_visible": "sliver of paper protruding past the edge"}],
        proposed_class="crease_bend", view="front_flat", max_risk=0.4))

    assert clean["settle"] is True and clean["risk"] == pytest.approx(0.1)
    assert sliver["settle"] is False and sliver["risk"] == pytest.approx(0.91)


def test_router_never_settles_without_jev(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    routed = asyncio.run(jev.route_describer_no(features=NO, proposed_class="tear_chip",
                                                view="front_flat", max_risk=0.4))
    assert routed == {"version": jev.ROUTER_VERSION, "settle": False, "error": "jev_unavailable"}


def _runtime(monkeypatch, mode):
    monkeypatch.setenv("PREMIUM_JEV_ROUTER", mode)
    monkeypatch.setenv("PREMIUM_JEV_ROUTER_MAX_RISK", "0.4")
    return FamilyLaneRuntime(CropService())


@pytest.mark.parametrize("mode,features,expect_skip", [
    ("active", NO, True),
    ("shadow", NO, False),
    ("active", YES, False),
    ("off", NO, False),
])
def test_lane_router_modes(monkeypatch, mode, features, expect_skip):
    calls = []

    async def fake_route(**kwargs):
        calls.append(kwargs)
        return {"version": jev.ROUTER_VERSION, "settle": True, "risk": 0.1, "max_risk": 0.4, "scores": {}}

    monkeypatch.setattr(jev, "route_describer_no", fake_route)
    runtime = _runtime(monkeypatch, mode)
    enriched = {}
    judge = asyncio.run(runtime._jev_route_describer_no(
        enriched, {"class_name": "tear_chip", "confidence": 0.3},
        SimpleNamespace(features=features), "front_flat"))

    assert (judge is not None) is expect_skip
    assert bool(calls) is (mode in {"shadow", "active"} and features is NO)
    if expect_skip:
        assert judge["verdict"] == "reject" and judge["judge_call_count"] == 0
        assert judge["final_judge_source"] == "jev_describer_router"
        assert judge["adjusted_severity"] == 1 and "reason" in judge
    if calls:
        assert enriched["jev_router"]["mode"] == mode


def test_review_read_is_advisory_and_lands_in_the_notes(monkeypatch):
    async def fake_read(**kwargs):
        read = {"version": jev.READ_VERSION, "read": "damage_present", "confidence": 0.82,
                "scores": {"same_feature": 0.9}}
        read["text"] = jev.read_text(read)
        return read

    monkeypatch.setattr(jev, "read_review_case", fake_read)
    runtime = _runtime(monkeypatch, "off")
    final = {"verdict": "review_rebox_reclass", "reason": "real chip, box too wide",
             "review_reasons": ["single_call=box_edit_requested"],
             "single_call_review_reasons": ["box_edit_requested"]}
    out = asyncio.run(runtime._attach_jev_read(final, detection={"class_name": "tear_chip"},
                                               describe_result=SimpleNamespace(features=YES),
                                               view_slot="front_flat"))

    assert out["verdict"] == "review_rebox_reclass"
    assert out["jev_read"]["read"] == "damage_present"
    assert out["reason"].endswith("[Jev read: damage_present (0.82); same_feature=0.90]")
    assert out["review_reasons"][-1].startswith("Jev read: damage_present")
