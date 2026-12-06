from app.services.descriptor_jev_shadow import compare_shadow, jev_packet


def test_jev_receives_same_cues_and_conflict_remains_review() -> None:
    description = {
        "visibility": "clear", "physical_cues": [],
        "impostor_cues": ["printed art edge"], "distinct_instance_count": 1,
    }
    packet = jev_packet(family="tear_chip", view="front_angled", description=description)
    assert packet["state"]["impostor_cues"] == description["impostor_cues"]
    assert "confidence" not in packet["state"]
    disagreement = compare_shadow(
        family="tear_chip", view="front_angled", description=description,
        jev_response={"answers": {"route": {"choice": "forward"}}},
    )
    assert disagreement["routing_action"] == "review"
    assert disagreement["shadow_only"] is True
