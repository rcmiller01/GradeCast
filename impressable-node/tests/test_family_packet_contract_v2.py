from __future__ import annotations

import json
import re
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from app.harness.crop_service import CropService
from app.harness.family_pruning import (
    PACKET_SCHEMA_VERSION,
    PACKET_SCHEMA_VERSION_V1,
    annotate_family_packets,
    annotate_packet_consolidation_eligibility,
    packet_response_has_recoverable_verdicts,
    packet_semantic_repair_prompt,
    validate_packet_response,
)
from app.harness.lanes import FamilyLaneRuntime
from app.harness.usage_context import OpenRouterJobBudgetExceeded
from app.models.premium import ViewSlot


def _detection(candidate_id: str, family: str, bbox: list[float]) -> dict:
    return {
        "detection_id": candidate_id,
        "class_name": family,
        "class_id": 0,
        "bbox": bbox,
        "confidence": 0.9,
        "source": "rfdetr",
        "view": ViewSlot.FRONT_FLAT.value,
    }


def _member(
    candidate_id: str,
    *,
    verdict: str = "confirm",
    corrected_class: str = "same",
    relationship: str = "separate",
    canonical_candidate_id: str | None = None,
) -> dict:
    return {
        "candidate_id": candidate_id,
        "verdict": verdict,
        "adjusted_severity": 1,
        "adjusted_confidence": 0.9,
        "corrected_class": corrected_class,
        "relationship": relationship,
        "canonical_candidate_id": canonical_candidate_id,
        "visual_evidence": "visible physical evidence",
        "reason": "fixture",
    }


def _payload(packet_id: str, members: list[dict]) -> dict:
    return {
        "schema_version": PACKET_SCHEMA_VERSION,
        "packet_id": packet_id,
        "members": members,
    }


def _validate(payload: dict, ids: list[str], packet_id: str = "packet"):
    return validate_packet_response(
        payload,
        ids,
        schema_version=PACKET_SCHEMA_VERSION,
        packet_id=packet_id,
        view=ViewSlot.FRONT_FLAT.value,
    )


def test_rev42_luna_reclassify_and_continuity_is_valid_but_not_auto_merged():
    reclassified = "2c1c2288d5"
    native_crease = "4db94df339"
    payload = _payload(
        "fdp_530885803b43f30c",
        [
            _member(
                reclassified,
                verdict="review_rebox_reclass",
                corrected_class="crease_bend",
                relationship="same_continuous_defect",
                canonical_candidate_id=reclassified,
            ),
            _member(
                native_crease,
                relationship="same_continuous_defect",
                canonical_candidate_id=reclassified,
            ),
        ],
    )
    members, error = validate_packet_response(
        payload,
        [reclassified, native_crease],
        packet_id="fdp_530885803b43f30c",
        view=ViewSlot.FRONT_FLAT.value,
    )
    assert error == ""
    assert members is not None
    annotate_packet_consolidation_eligibility(
        members,
        [
            _detection(reclassified, "tear_chip", [10, 10, 40, 20]),
            _detection(native_crease, "crease_bend", [12, 12, 38, 18]),
        ],
    )
    assert {row["effective_family"] for row in members.values()} == {"crease_bend"}
    assert len({row["family_packet_continuous_group_id"] for row in members.values()}) == 1
    assert not any(row["family_packet_consolidation_eligible"] for row in members.values())
    assert members[reclassified]["final_continuous_defect_id"] == reclassified
    assert members[native_crease]["final_continuous_defect_id"] == native_crease


def test_rev42_qwen_canonical_anchor_fixture_consolidates_one_corner():
    canonical = "198a713d85"
    nested = "af2433ea89"
    payload = _payload(
        "fdp_07cfed9e60375d23",
        [
            _member(
                canonical,
                relationship="same_continuous_defect",
                canonical_candidate_id=canonical,
            ),
            _member(
                nested,
                relationship="same_continuous_defect",
                canonical_candidate_id=canonical,
            ),
        ],
    )
    members, error = validate_packet_response(
        payload,
        [canonical, nested],
        packet_id="fdp_07cfed9e60375d23",
        view=ViewSlot.FRONT_FLAT.value,
    )
    assert error == ""
    assert members is not None
    annotate_packet_consolidation_eligibility(
        members,
        [
            _detection(canonical, "corner_wear", [0, 0, 40, 40]),
            _detection(nested, "corner_wear", [19, 16, 31, 34]),
        ],
    )
    group_ids = {row["family_packet_continuous_group_id"] for row in members.values()}
    assert len(group_ids) == 1
    assert all(row["family_packet_consolidation_eligible"] for row in members.values())
    assert {row["final_continuous_defect_id"] for row in members.values()} == group_ids


def test_mixed_effective_family_group_is_valid_audit_only():
    payload = _payload(
        "packet",
        [
            _member(
                "tear",
                relationship="same_continuous_defect",
                canonical_candidate_id="tear",
            ),
            _member(
                "crease",
                relationship="same_continuous_defect",
                canonical_candidate_id="tear",
            ),
        ],
    )
    members, error = _validate(payload, ["tear", "crease"])
    assert error == ""
    assert members is not None
    annotate_packet_consolidation_eligibility(
        members,
        [
            _detection("tear", "tear_chip", [0, 0, 30, 30]),
            _detection("crease", "crease_bend", [0, 0, 30, 30]),
        ],
    )
    assert len({row["family_packet_continuous_group_id"] for row in members.values()}) == 1
    assert not any(row["family_packet_consolidation_eligible"] for row in members.values())
    assert {row["final_continuous_defect_id"] for row in members.values()} == {
        "tear",
        "crease",
    }


@pytest.mark.parametrize(
    ("members", "error"),
    [
        (
            [_member("a", relationship="separate", canonical_candidate_id="a")],
            "packet_member_canonical_on_non_continuous",
        ),
        (
            [
                _member("a"),
                _member(
                    "b",
                    relationship="same_continuous_defect",
                    canonical_candidate_id="a",
                ),
            ],
            "packet_continuous_group_canonical_not_continuous",
        ),
        (
            [
                _member(
                    "a",
                    relationship="same_continuous_defect",
                    canonical_candidate_id="b",
                ),
                _member(
                    "b",
                    relationship="same_continuous_defect",
                    canonical_candidate_id="a",
                ),
            ],
            "packet_continuous_group_canonical_chain",
        ),
        (
            [
                _member(
                    "a",
                    relationship="same_continuous_defect",
                    canonical_candidate_id="outside",
                )
            ],
            "packet_member_invalid_canonical_candidate_id",
        ),
        (
            [_member("a", corrected_class="not_a_family")],
            "packet_member_invalid_corrected_class",
        ),
    ],
)
def test_v2_graph_and_class_failures_are_explicit(members, error):
    ids = [row["candidate_id"] for row in members]
    validated, actual = _validate(_payload("packet", members), ids)
    assert validated is None
    assert actual == error


def test_rejected_corrected_class_is_ignored_and_normalized_to_same():
    payload = _payload(
        "packet",
        [_member("a", verdict="reject", corrected_class="crease_bend")],
    )
    members, error = _validate(payload, ["a"])
    assert error == ""
    assert members is not None
    assert members["a"]["corrected_class"] == "same"


def test_v1_archive_requires_explicit_reader_and_remains_scorable():
    payload = {
        "members": [
            {
                "candidate_id": "a",
                "verdict": "confirm",
                "relationship": "same_continuous_defect",
                "continuous_defect_id": "old-group",
                "canonical_candidate_id": "a",
            }
        ]
    }
    live, live_error = validate_packet_response(payload, ["a"])
    archived, archived_error = validate_packet_response(
        payload,
        ["a"],
        schema_version=PACKET_SCHEMA_VERSION_V1,
    )
    assert live is None
    assert live_error == "packet_response_missing_schema_version"
    assert archived_error == ""
    assert archived is not None


def test_group_id_is_deterministic_and_repair_prompt_names_error_and_hash():
    payload = _payload(
        "packet",
        [
            _member(
                "a",
                relationship="same_continuous_defect",
                canonical_candidate_id="a",
            ),
            _member(
                "b",
                relationship="same_continuous_defect",
                canonical_candidate_id="a",
            ),
        ],
    )
    first, _ = _validate(payload, ["a", "b"])
    second, _ = _validate(json.loads(json.dumps(payload)), ["a", "b"])
    assert first is not None and second is not None
    assert first["a"]["family_packet_continuous_group_id"] == second["a"][
        "family_packet_continuous_group_id"
    ]
    assert packet_response_has_recoverable_verdicts(payload, ["a", "b"])
    repair = packet_semantic_repair_prompt(
        original_prompt="contract",
        raw_response=json.dumps(payload),
        validation_error="packet_continuous_group_canonical_not_continuous",
    )
    assert "packet_continuous_group_canonical_not_continuous" in repair
    assert "SHA-256" in repair
    assert "preserve every candidate verdict" in repair


@pytest.mark.asyncio
async def test_semantic_failure_gets_one_text_repair_without_image_resend(monkeypatch):
    monkeypatch.setenv("PREMIUM_FAMILY_PACKET_PRUNING", "active")
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_REVIEWER_SHEETS", "false")
    crop_service = CropService()
    image = Image.new("RGB", (1000, 1500), (128, 128, 128))
    rows = [
        _detection("a", "stain", [100, 100, 300, 300]),
        _detection("b", "stain", [120, 120, 240, 240]),
    ]
    for row in rows:
        row["crop_key"] = crop_service.extract(
            image, row["bbox"], ViewSlot.FRONT_FLAT
        ).key
    packet_id = annotate_family_packets(
        rows,
        view=ViewSlot.FRONT_FLAT.value,
        image_width=1000,
        image_height=1500,
        mode="active",
    )["packets"][0]["packet_id"]
    invalid = _payload(
        packet_id,
        [
            _member("a"),
            _member(
                "b",
                relationship="same_continuous_defect",
                canonical_candidate_id="a",
            ),
        ],
    )
    repaired = _payload(
        packet_id,
        [
            _member(
                "a",
                relationship="same_continuous_defect",
                canonical_candidate_id="a",
            ),
            _member(
                "b",
                relationship="same_continuous_defect",
                canonical_candidate_id="a",
            ),
        ],
    )

    responses = iter([invalid, repaired])

    async def invoke(**kwargs):
        kwargs["call_counter"]["count"] = kwargs["call_counter"].get("count", 0) + 1
        return json.dumps(next(responses)), {}, "packet-test"

    runtime = FamilyLaneRuntime(crop_service)
    runtime._invoke_judge_vlm = AsyncMock(side_effect=invoke)
    runtime._describe_agent.describe = AsyncMock(return_value=None)
    outcome = await runtime.analyze_view(
        rows,
        ViewSlot.FRONT_FLAT,
        1000,
        1500,
        "semantic-repair-test",
    )
    assert runtime._invoke_judge_vlm.await_count == 2
    repair_call = runtime._invoke_judge_vlm.await_args_list[1].kwargs
    assert repair_call["text_only"] is True
    assert repair_call["visual_crops"] == []
    assert repair_call["allow_json_repair"] is False
    assert outcome.vlm_calls == 2
    assert [row["detection_id"] for row in outcome.accepted_detections] == ["a"]


@pytest.mark.asyncio
async def test_unrecoverable_four_member_packet_splits_once(monkeypatch):
    monkeypatch.setenv("PREMIUM_FAMILY_PACKET_PRUNING", "active")
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_REVIEWER_SHEETS", "false")
    crop_service = CropService()
    image = Image.new("RGB", (1000, 1500), (128, 128, 128))
    rows = [
        _detection(candidate_id, "foxing", [100 + index, 100 + index, 300, 300])
        for index, candidate_id in enumerate(("a", "b", "c", "d"))
    ]
    for row in rows:
        row["crop_key"] = crop_service.extract(
            image, row["bbox"], ViewSlot.FRONT_FLAT
        ).key

    async def invoke(**kwargs):
        kwargs["call_counter"]["count"] = kwargs["call_counter"].get("count", 0) + 1
        prompt = kwargs["prompt"]
        packet_id = re.search(r"packet_id=([^\n]+)", prompt).group(1)
        ids = re.findall(r"candidate_id=([^ ]+)", prompt)
        if len(ids) == 4:
            return json.dumps(_payload(packet_id, [_member(ids[0])])), {}, "packet-test"
        canonical = ids[0]
        return (
            json.dumps(
                _payload(
                    packet_id,
                    [
                        _member(
                            candidate_id,
                            relationship="same_continuous_defect",
                            canonical_candidate_id=canonical,
                        )
                        for candidate_id in ids
                    ],
                )
            ),
            {},
            "packet-test",
        )

    runtime = FamilyLaneRuntime(crop_service)
    runtime._invoke_judge_vlm = AsyncMock(side_effect=invoke)
    runtime._describe_agent.describe = AsyncMock(return_value=None)
    runtime._judge_detection = AsyncMock()
    outcome = await runtime.analyze_view(
        rows,
        ViewSlot.FRONT_FLAT,
        1000,
        1500,
        "split-test",
    )
    assert runtime._invoke_judge_vlm.await_count == 3
    assert runtime._judge_detection.await_count == 0
    assert outcome.vlm_calls == 3
    assert len(outcome.accepted_detections) == 2
    assert all(row.get("family_packet_split_depth") == 1 for row in outcome.accepted_detections)


@pytest.mark.asyncio
async def test_packet_guard_exception_propagates_without_split_or_per_box(monkeypatch):
    monkeypatch.setenv("PREMIUM_FAMILY_PACKET_PRUNING", "active")
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_REVIEWER_SHEETS", "false")
    crop_service = CropService()
    image = Image.new("RGB", (1000, 1500), (128, 128, 128))
    rows = [
        _detection(candidate_id, "foxing", [100 + index, 100 + index, 300, 300])
        for index, candidate_id in enumerate(("a", "b"))
    ]
    for row in rows:
        row["crop_key"] = crop_service.extract(
            image, row["bbox"], ViewSlot.FRONT_FLAT
        ).key

    runtime = FamilyLaneRuntime(crop_service)
    runtime._invoke_judge_vlm = AsyncMock(
        side_effect=OpenRouterJobBudgetExceeded("120-attempt guard")
    )
    runtime._judge_detection = AsyncMock()

    with pytest.raises(OpenRouterJobBudgetExceeded):
        await runtime.analyze_view(
            rows,
            ViewSlot.FRONT_FLAT,
            1000,
            1500,
            "guard-test",
        )

    assert runtime._invoke_judge_vlm.await_count == 1
    assert runtime._judge_detection.await_count == 0
