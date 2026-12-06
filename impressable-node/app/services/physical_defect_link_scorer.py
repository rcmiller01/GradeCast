"""Deterministic, suggestions-only cross-view physical-defect scorer."""

import hashlib
import json
import math
from itertools import combinations
from typing import Iterable

from app.models.physical_defect import (
    PhysicalLinkObservationCandidate,
    PhysicalLinkSuggestionReceipt,
    PhysicalLinkSuggestionRequest,
    PhysicalLinkSuggestionResponse,
)


SUPPORTED_VIEW_PAIRS = {
    frozenset(("front_flat", "front_angled")),
    frozenset(("back_flat", "back_angled")),
}


def _receipt_id(
    request: PhysicalLinkSuggestionRequest,
    first: PhysicalLinkObservationCandidate,
    second: PhysicalLinkObservationCandidate,
) -> str:
    material = json.dumps(
        {
            "physical_comic_id": request.physical_comic_id,
            "observations": sorted(
                (
                    first.model_dump(mode="json"),
                    second.model_dump(mode="json"),
                ),
                key=lambda item: item["observation_id"],
            ),
            "scorer_version": request.scorer_version,
            "policy_version": request.policy_version,
            "activation_threshold": request.activation_threshold,
            "calibration_status": request.calibration_status,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return f"link-score-{hashlib.sha256(material.encode()).hexdigest()[:24]}"


def _project_point(matrix: list[list[float]], x: float, y: float) -> tuple[float, float]:
    denominator = matrix[2][0] * x + matrix[2][1] * y + matrix[2][2]
    if abs(denominator) <= 1e-12:
        raise ValueError("homography projects bbox through infinity")
    projected_x = (matrix[0][0] * x + matrix[0][1] * y + matrix[0][2]) / denominator
    projected_y = (matrix[1][0] * x + matrix[1][1] * y + matrix[1][2]) / denominator
    if not math.isfinite(projected_x) or not math.isfinite(projected_y):
        raise ValueError("homography projection is not finite")
    return projected_x, projected_y


def _canonical_bbox(candidate: PhysicalLinkObservationCandidate) -> tuple[float, float, float, float]:
    transform = candidate.cover_plane_transform
    if transform.status != "validated" or transform.matrix_3x3 is None:
        raise ValueError("validated cover-plane geometry is required")
    x1, y1, x2, y2 = candidate.bbox
    if not (0 <= x1 < x2 <= transform.decoded_width and 0 <= y1 < y2 <= transform.decoded_height):
        raise ValueError("bbox must be ordered and inside decoded image bounds")
    corners = [
        _project_point(transform.matrix_3x3, x, y)
        for x, y in ((x1, y1), (x2, y1), (x2, y2), (x1, y2))
    ]
    projected = (
        min(point[0] for point in corners) / transform.canonical_width,
        min(point[1] for point in corners) / transform.canonical_height,
        max(point[0] for point in corners) / transform.canonical_width,
        max(point[1] for point in corners) / transform.canonical_height,
    )
    if not (0 <= projected[0] < projected[2] <= 1 and 0 <= projected[1] < projected[3] <= 1):
        raise ValueError("projected bbox must remain inside the canonical cover plane")
    return projected


def _features(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
) -> dict[str, float]:
    intersection_width = max(0.0, min(first[2], second[2]) - max(first[0], second[0]))
    intersection_height = max(0.0, min(first[3], second[3]) - max(first[1], second[1]))
    intersection = intersection_width * intersection_height
    first_area = (first[2] - first[0]) * (first[3] - first[1])
    second_area = (second[2] - second[0]) * (second[3] - second[1])
    union = first_area + second_area - intersection
    iou = intersection / union if union > 0 else 0.0
    first_center = ((first[0] + first[2]) / 2, (first[1] + first[3]) / 2)
    second_center = ((second[0] + second[2]) / 2, (second[1] + second[3]) / 2)
    center_distance = math.dist(first_center, second_center) / math.sqrt(2)
    center_proximity = max(0.0, 1.0 - min(center_distance, 1.0))
    area_ratio = min(first_area, second_area) / max(first_area, second_area)
    score = 0.55 * iou + 0.30 * center_proximity + 0.15 * area_ratio
    return {
        "canonical_iou": round(iou, 6),
        "canonical_center_proximity": round(center_proximity, 6),
        "canonical_area_ratio": round(area_ratio, 6),
        "score": round(score, 6),
    }


def _ordered_pairs(
    observations: Iterable[PhysicalLinkObservationCandidate],
) -> Iterable[tuple[PhysicalLinkObservationCandidate, PhysicalLinkObservationCandidate]]:
    yield from combinations(sorted(observations, key=lambda item: item.observation_id), 2)


def score_physical_defect_links(
    request: PhysicalLinkSuggestionRequest,
) -> PhysicalLinkSuggestionResponse:
    receipts: list[PhysicalLinkSuggestionReceipt] = []
    for first, second in _ordered_pairs(request.observations):
        common = {
            "receipt_id": _receipt_id(request, first, second),
            "source_observation_id": first.observation_id,
            "target_observation_id": second.observation_id,
            "activation_threshold": request.activation_threshold,
            "scorer_version": request.scorer_version,
            "policy_version": request.policy_version,
            "calibration_status": request.calibration_status,
            "source_geometry_receipt_id": first.cover_plane_transform.validation_receipt_id,
            "target_geometry_receipt_id": second.cover_plane_transform.validation_receipt_id,
        }
        if (
            first.audit_session_id == second.audit_session_id
            or frozenset((first.view.value, second.view.value)) not in SUPPORTED_VIEW_PAIRS
        ):
            receipts.append(PhysicalLinkSuggestionReceipt(
                **common,
                disposition="unsupported_view_pair",
                eligible_for_automatic_link=False,
                eligible_for_threshold_evaluation=False,
                would_activate=False,
                reason="Only flat/angled pairs from the same cover surface are comparable",
            ))
            continue
        if first.source_kind != "automatic" or second.source_kind != "automatic":
            receipts.append(PhysicalLinkSuggestionReceipt(
                **common,
                disposition="human_confirmation_required",
                eligible_for_automatic_link=False,
                eligible_for_threshold_evaluation=False,
                would_activate=False,
                reason="Any pair containing a human-added observation requires explicit human selection",
            ))
            continue
        try:
            pair_features = _features(_canonical_bbox(first), _canonical_bbox(second))
        except ValueError as exc:
            receipts.append(PhysicalLinkSuggestionReceipt(
                **common,
                disposition="geometry_unavailable",
                eligible_for_automatic_link=False,
                eligible_for_threshold_evaluation=False,
                would_activate=False,
                reason=str(exc),
            ))
            continue
        score = pair_features.pop("score")
        if first.family != second.family:
            receipts.append(PhysicalLinkSuggestionReceipt(
                **common,
                disposition="canonical_family_resolution_required",
                eligible_for_automatic_link=False,
                eligible_for_threshold_evaluation=False,
                would_activate=False,
                score=score,
                features=pair_features,
                reason="Cross-family pairs require explicit canonical-family resolution",
            ))
            continue
        would_activate = score >= request.activation_threshold
        receipts.append(PhysicalLinkSuggestionReceipt(
            **common,
            disposition="suggested" if would_activate else "below_threshold",
            eligible_for_automatic_link=False,
            eligible_for_threshold_evaluation=True,
            would_activate=would_activate,
            score=score,
            features=pair_features,
            reason=(
                "Pair meets the configured threshold but remains unvalidated and suggestions-only"
                if would_activate
                else "Pair is below the configured activation threshold"
            ),
        ))
    return PhysicalLinkSuggestionResponse(
        physical_comic_id=request.physical_comic_id,
        scorer_version=request.scorer_version,
        policy_version=request.policy_version,
        activation_threshold=request.activation_threshold,
        calibration_status=request.calibration_status,
        receipts=receipts,
    )
