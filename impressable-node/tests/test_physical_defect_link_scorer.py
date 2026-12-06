"""Synthetic tests for the suggestions-only physical-defect linker."""

from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.auth import get_current_user
from app.main import app
from app.models.physical_defect import PhysicalLinkSuggestionRequest
from app.services.physical_defect_link_scorer import score_physical_defect_links


def _transform(*, status="validated", receipt="geometry-front"):
    return {
        "status": status,
        "matrix_3x3": [[1, 0, 0], [0, 1, 0], [0, 0, 1]] if status == "validated" else None,
        "decoded_width": 1000,
        "decoded_height": 1500,
        "canonical_width": 1000,
        "canonical_height": 1500,
        "validation_receipt_id": receipt if status == "validated" else None,
    }


def _observation(
    observation_id,
    *,
    view,
    bbox=(100, 100, 200, 200),
    family="crease_bend",
    source_kind="automatic",
    transform=None,
):
    return {
        "observation_id": observation_id,
        "audit_session_id": f"session-{view}",
        "proposal_id": f"proposal-{observation_id}",
        "view": view,
        "family": family,
        "source_kind": source_kind,
        "bbox": list(bbox),
        "cover_plane_transform": transform or _transform(receipt=f"geometry-{view}"),
    }


def _request(*observations, threshold=0.8):
    return PhysicalLinkSuggestionRequest(
        physical_comic_id="comic-1",
        observations=list(observations),
        policy_version="synthetic-calibration.v1",
        activation_threshold=threshold,
    )


def test_high_score_automatic_same_surface_pair_is_suggested_without_mutation():
    request = _request(
        _observation("flat", view="front_flat"),
        _observation("angled", view="front_angled", bbox=(103, 102, 203, 202)),
    )

    response = score_physical_defect_links(request)

    assert response.suggestions_only is True
    assert len(response.receipts) == 1
    receipt = response.receipts[0]
    assert receipt.disposition == "suggested"
    assert receipt.calibration_status == "unvalidated"
    assert receipt.eligible_for_automatic_link is False
    assert receipt.eligible_for_threshold_evaluation is True
    assert receipt.would_activate is True
    assert receipt.score >= request.activation_threshold
    assert receipt.source_geometry_receipt_id
    assert receipt.target_geometry_receipt_id
    assert receipt.features["canonical_iou"] > 0.8


def test_low_score_pair_stays_below_threshold_with_deterministic_receipt():
    request = _request(
        _observation("flat", view="back_flat"),
        _observation("angled", view="back_angled", bbox=(700, 1100, 800, 1200)),
        threshold=0.9,
    )

    first = score_physical_defect_links(request).receipts[0]
    second = score_physical_defect_links(request).receipts[0]

    assert first.disposition == "below_threshold"
    assert first.would_activate is False
    assert first.receipt_id == second.receipt_id
    changed = deepcopy(request)
    changed.observations[1].bbox = [710, 1100, 810, 1200]
    assert score_physical_defect_links(changed).receipts[0].receipt_id != first.receipt_id


@pytest.mark.parametrize(
    ("first", "second", "disposition"),
    [
        (
            _observation("flat", view="front_flat", source_kind="human_added"),
            _observation("angled", view="front_angled"),
            "human_confirmation_required",
        ),
        (
            _observation("front", view="front_flat"),
            _observation("back", view="back_angled"),
            "unsupported_view_pair",
        ),
        (
            _observation("flat", view="front_flat"),
            _observation("angled", view="front_angled", family="tear_chip"),
            "canonical_family_resolution_required",
        ),
        (
            _observation("flat", view="front_flat", transform=_transform(status="unavailable")),
            _observation("angled", view="front_angled"),
            "geometry_unavailable",
        ),
    ],
)
def test_unsafe_pairs_fail_closed_as_review_outcomes(first, second, disposition):
    receipt = score_physical_defect_links(_request(first, second)).receipts[0]

    assert receipt.disposition == disposition
    assert receipt.eligible_for_automatic_link is False
    assert receipt.eligible_for_threshold_evaluation is False
    assert receipt.would_activate is False


def test_invalid_homography_and_duplicate_observation_ids_are_rejected():
    singular = _transform()
    singular["matrix_3x3"] = [[1, 0, 0], [1, 0, 0], [0, 0, 1]]
    with pytest.raises(ValidationError, match="invertible"):
        _request(
            _observation("flat", view="front_flat", transform=singular),
            _observation("angled", view="front_angled"),
        )

    duplicate = _observation("same", view="front_flat")
    second = deepcopy(duplicate)
    second["view"] = "front_angled"
    with pytest.raises(ValidationError, match="unique observation_id"):
        _request(duplicate, second)

    second["observation_id"] = "different-id"
    with pytest.raises(ValidationError, match="unique audit proposals"):
        _request(duplicate, second)


def test_suggestion_endpoint_is_read_only_and_returns_receipts():
    app.dependency_overrides[get_current_user] = lambda: {
        "sub": "unit-user",
        "user_id": "unit-user",
    }
    try:
        client = TestClient(app)
        payload = _request(
            _observation("flat", view="front_flat"),
            _observation("angled", view="front_angled"),
        ).model_dump(mode="json")
        response = client.post("/audit/physical-defects/link-suggestions", json=payload)
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    assert response.status_code == 200, response.text
    assert response.json()["suggestions_only"] is True
    assert response.json()["receipts"][0]["disposition"] == "suggested"
