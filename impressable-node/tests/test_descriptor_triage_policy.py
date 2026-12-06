from app.services.descriptor_triage_policy import route_description


def description(*, physical=None, impostor=None, visibility="clear"):
    return {"physical_cues": physical or [], "impostor_cues": impostor or [],
            "visibility": visibility}


def test_code_policy_only_proposes_defer_for_clear_impostor_only():
    assert route_description(description(impostor=["printed halftone"]))["action"] == "proposed_defer"
    assert route_description(description(physical=["fiber break"]))["action"] == "forward"


def test_ambiguity_conflict_and_malformed_description_go_to_review():
    assert route_description(description(impostor=["glare"], visibility="ambiguous"))["action"] == "review"
    assert route_description(description(physical=["tear"], impostor=["printed art"]))["action"] == "review"
    assert route_description(None)["action"] == "review"
    assert route_description({"visibility": "clear", "physical_cues": []})["action"] == "review"
