"""Lossless, score-independent routing for RF-DETR proposal experiments.

This module does not decide whether an image region contains damage. It removes
only boxes with no image intersection and groups nearby same-family proposals
for later *visual* review. All raw members remain in the recorded disposition.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any


ROUTER_VERSION = "staged_visual_triage.geometry.v1"
_MAX_RECEIPT_NAME_BYTES = 255
SEED_REGION_POLICY = "staged_visual_triage.seed_region.v1"
SEED_REGION_IOU = 0.3
SEED_REGION_MAX_AREA_RATIO = 2.0
OVERSIZE_IMAGE_FRACTION = 0.10
DEFERRAL_QA_SAMPLE_VERSION = "staged_visual_triage.defer_qa_sample.v1"


def deferred_qa_sample(group_ids: Iterable[str], *, sample_fraction: float = 0.05) -> list[str]:
    """Choose a repeatable human-QA sample, including one when any defer exists."""
    if not 0 < sample_fraction <= 1:
        raise ValueError("sample_fraction must be in (0,1]")
    ordered = sorted(set(group_ids), key=lambda value: hashlib.sha256(value.encode()).hexdigest())
    count = max(1, math.ceil(len(ordered) * sample_fraction)) if ordered else 0
    return ordered[:count]


def _finite_box(row: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    try:
        x, y, w, h = (float(value) for value in row["bbox"][:4])
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in (x, y, w, h)) or w <= 0 or h <= 0:
        return None
    return x, y, x + w, y + h


def _intersection_box(
    box: tuple[float, float, float, float], width: int, height: int,
) -> tuple[float, float, float, float] | None:
    clipped = (
        max(0.0, box[0]), max(0.0, box[1]),
        min(float(width), box[2]), min(float(height), box[3]),
    )
    return clipped if clipped[2] > clipped[0] and clipped[3] > clipped[1] else None


def _overlap(left: tuple[float, ...], right: tuple[float, ...]) -> tuple[float, float, float]:
    intersection = max(0.0, min(left[2], right[2]) - max(left[0], right[0])) * max(
        0.0, min(left[3], right[3]) - max(left[1], right[1])
    )
    a = (left[2] - left[0]) * (left[3] - left[1])
    b = (right[2] - right[0]) * (right[3] - right[1])
    union = a + b - intersection
    return (
        intersection / union if union else 0.0,
        intersection / min(a, b) if min(a, b) else 0.0,
        min(a, b) / max(a, b) if max(a, b) else 0.0,
    )


def _stable_id(image_sha256: str, row: Mapping[str, Any], duplicate_index: int) -> str:
    # Malformed detector output still needs a stable disposition record.
    bbox = row.get("bbox")
    if not isinstance(bbox, (list, tuple)):
        bbox = []
    normalized_box = []
    for value in bbox[:4]:
        try:
            number = float(value)
            normalized_box.append(round(number, 3) if math.isfinite(number) else str(number))
        except (TypeError, ValueError):
            normalized_box.append(str(value))
    try:
        confidence = float(row.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    if not math.isfinite(confidence):
        confidence = 0.0
    identity = [
        image_sha256, row.get("view"), row.get("class_name"), row.get("model_id"),
        normalized_box, round(confidence, 7), duplicate_index,
    ]
    return "raw_" + hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()[:20]


def _receipt_number(value: Any) -> float | str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return number if math.isfinite(number) else str(value)


def route_geometry(
    raw: Iterable[Mapping[str, Any]], *, image_sha256: str,
    image_size: tuple[int, int], max_members: int = 8, policy: str = "overlap",
) -> dict[str, Any]:
    """Return stable candidate/group records without confidence rejection.

    ``overlap`` (default): matching is anchored to every member to avoid
    transitive chains, groups are bounded by ``max_members``, and downstream
    stages judge the union box.

    ``seed`` (locked on owner labels 2026-09-24): the highest-score box seeds a
    same-family region and IS the region box (``region_bbox_xyxy``); a box joins
    only if IoU >= 0.3 with the seed and at most 2x the seed's area, so large
    low-confidence boxes never swallow a small defect. Boxes over 10% of the
    image go to one whole-view group per family. Nothing is discarded.
    """
    if policy not in {"overlap", "seed"}:
        raise ValueError(f"unknown staged triage region policy: {policy}")
    width, height = image_size
    if width <= 0 or height <= 0 or max_members < 1:
        raise ValueError("positive image dimensions and max_members are required")
    candidates: list[dict[str, Any]] = []
    dispositions: list[dict[str, Any]] = []
    raw_queries: list[dict[str, Any]] = []
    occurrences: dict[str, int] = {}
    for source in raw:
        row = dict(source)
        base_id = _stable_id(image_sha256, row, 0)
        duplicate_index = occurrences.get(base_id, 0)
        occurrences[base_id] = duplicate_index + 1
        candidate_id = (
            base_id if duplicate_index == 0
            else _stable_id(image_sha256, row, duplicate_index)
        )
        raw_box = row.get("bbox")
        raw_queries.append({
            "candidate_id": candidate_id, "image_sha256": image_sha256,
            "view": str(row.get("view") or ""),
            "family": str(row.get("class_name") or ""),
            "model_id": str(row.get("model_id") or ""),
            "model_sha256": str(row.get("model_sha256") or ""),
            "score": _receipt_number(row.get("confidence")),
            "bbox_xywh": ([_receipt_number(value) for value in raw_box]
                          if isinstance(raw_box, (list, tuple)) else None),
        })
        box = _finite_box(row)
        clipped = _intersection_box(box, width, height) if box else None
        if clipped is None:
            dispositions.append({
                "candidate_id": candidate_id, "action": "invalid_geometry",
                "reason": "no_image_intersection_or_invalid_box", "policy": ROUTER_VERSION,
            })
            continue
        candidates.append({
            "candidate_id": candidate_id,
            "view": str(row.get("view") or ""),
            "family": str(row.get("class_name") or ""),
            "model_id": str(row.get("model_id") or ""),
            "model_sha256": str(row.get("model_sha256") or ""),
            "confidence": _routing_confidence(row),
            "bbox_xyxy": list(box),
            "clipped_bbox_xyxy": list(clipped),
            "source_detection_id": str(row.get("detection_id") or ""),
        })

    pending = sorted(candidates, key=lambda row: (-row["confidence"], row["candidate_id"]))
    groups: list[dict[str, Any]] = []
    if policy == "seed":
        groups, seed_dispositions = _seed_regions(pending, width * height)
        dispositions.extend(seed_dispositions)
        pending = []
    while pending:
        seed = pending.pop(0)
        members = [seed]
        remaining = []
        for candidate in pending:
            if (candidate["view"], candidate["family"]) != (seed["view"], seed["family"]):
                remaining.append(candidate)
                continue
            relationships = [
                _overlap(tuple(candidate["clipped_bbox_xyxy"]), tuple(member["clipped_bbox_xyxy"]))
                for member in members
            ]
            matches = all(
                iou >= 0.55 or (over_min >= 0.80 and area_ratio >= 0.35)
                for iou, over_min, area_ratio in relationships
            )
            if matches and len(members) < max_members:
                members.append(candidate)
            else:
                remaining.append(candidate)
        pending = remaining
        member_ids = [member["candidate_id"] for member in members]
        group_id = "group_" + hashlib.sha256("|".join(sorted(member_ids)).encode()).hexdigest()[:20]
        union = [
            min(member["clipped_bbox_xyxy"][0] for member in members),
            min(member["clipped_bbox_xyxy"][1] for member in members),
            max(member["clipped_bbox_xyxy"][2] for member in members),
            max(member["clipped_bbox_xyxy"][3] for member in members),
        ]
        groups.append({
            "group_id": group_id, "view": seed["view"], "family": seed["family"],
            "representative_id": seed["candidate_id"], "union_bbox_xyxy": union,
            "member_ids": member_ids,
        })
        dispositions.extend({
            "candidate_id": member["candidate_id"], "group_id": group_id,
            "action": "route_group", "reason": "same_family_same_view_overlap" if len(members) > 1 else "singleton",
            "policy": ROUTER_VERSION,
        } for member in members)

    return {
        "policy": SEED_REGION_POLICY if policy == "seed" else ROUTER_VERSION,
        "image_sha256": image_sha256,
        "image_size": [width, height], "raw_count": len(raw_queries),
        "candidate_count": len(candidates), "group_count": len(groups),
        "raw_queries": raw_queries, "candidates": candidates,
        "groups": groups, "dispositions": dispositions,
    }


def _box_area(box: Sequence[float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _group_record(members: list[dict[str, Any]], region_box: Sequence[float],
                  *, oversize: bool = False) -> dict[str, Any]:
    member_ids = [member["candidate_id"] for member in members]
    group_id = "group_" + hashlib.sha256("|".join(sorted(member_ids)).encode()).hexdigest()[:20]
    union = [
        min(member["clipped_bbox_xyxy"][0] for member in members),
        min(member["clipped_bbox_xyxy"][1] for member in members),
        max(member["clipped_bbox_xyxy"][2] for member in members),
        max(member["clipped_bbox_xyxy"][3] for member in members),
    ]
    return {
        "group_id": group_id, "view": members[0]["view"], "family": members[0]["family"],
        "representative_id": members[0]["candidate_id"], "union_bbox_xyxy": union,
        "region_bbox_xyxy": list(union if oversize else region_box),
        "member_ids": member_ids, "oversize": oversize,
    }


def _seed_regions(ranked: list[dict[str, Any]], image_area: float
                  ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Seed-box regions per (view, family); see ``route_geometry`` policy ``seed``."""
    seeds: list[list[dict[str, Any]]] = []
    oversize: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for candidate in ranked:
        box = tuple(candidate["clipped_bbox_xyxy"])
        key = (candidate["view"], candidate["family"])
        if _box_area(box) > OVERSIZE_IMAGE_FRACTION * image_area:
            oversize.setdefault(key, []).append(candidate)
            continue
        for members in seeds:
            seed = members[0]
            if (seed["view"], seed["family"]) != key:
                continue
            seed_box = tuple(seed["clipped_bbox_xyxy"])
            iou, _, _ = _overlap(box, seed_box)
            if iou >= SEED_REGION_IOU and _box_area(box) <= SEED_REGION_MAX_AREA_RATIO * _box_area(seed_box):
                members.append(candidate)
                break
        else:
            seeds.append([candidate])
    groups = [_group_record(members, members[0]["clipped_bbox_xyxy"]) for members in seeds]
    groups += [_group_record(members, [], oversize=True) for members in oversize.values()]
    dispositions = [
        {"candidate_id": member_id, "group_id": group["group_id"], "action": "route_group",
         "reason": ("oversize_whole_view" if group["oversize"]
                    else "same_family_seed_region" if len(group["member_ids"]) > 1 else "singleton"),
         "policy": SEED_REGION_POLICY}
        for group in groups for member_id in group["member_ids"]
    ]
    return groups, dispositions


def _routing_confidence(row: Mapping[str, Any]) -> float:
    try:
        score = float(row.get("confidence") or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return score if math.isfinite(score) else 0.0


def source_image_sha256(image_path: str | Path, image: Any) -> str:
    """Bind a receipt to original bytes when available, decoded pixels otherwise."""
    path = Path(image_path) if image_path else None
    digest = hashlib.sha256()
    if path is not None and path.is_file():
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
                digest.update(block)
    else:
        digest.update(image.mode.encode())
        digest.update(str(image.size).encode())
        digest.update(image.tobytes())
    return digest.hexdigest()


def _decision_identity(receipt: dict[str, Any]) -> dict[str, Any]:
    """A receipt without run-scoped provenance, for same-image rerun checks.

    Runtime durations (the triage's and the spine-side read's), the job-scoped upload path, and per-run detector handles
    (``source_detection_id`` / cover-stage ``detection_id``) differ when the same
    image is resumed or re-graded; boxes, scores, and every decision must not.
    """
    receipt.pop("visual_triage_elapsed_s", None)
    receipt.pop("image_path", None)
    # How long the spine-side read took is run-scoped; its decision and evidence are not (ASM #72, 14 Nov 2026).
    if isinstance(receipt.get("spine_side_gate"), dict):
        receipt["spine_side_gate"] = {k: v for k, v in receipt["spine_side_gate"].items() if k != "elapsed_s"}
    for candidate in receipt.get("candidates") or []:
        candidate.pop("source_detection_id", None)
    for disposition in (receipt.get("locked_cover_stages") or {}).get("dispositions") or []:
        disposition.pop("detection_id", None)
    return receipt


def write_receipt(directory: str | Path, receipt: Mapping[str, Any]) -> Path:
    """Atomically persist one immutable view receipt; reruns verify identity."""
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    image_hash = str(receipt["image_sha256"])
    view = str(receipt["view"])
    if not len(image_hash) == 64 or not view.replace("_", "").isalnum():
        raise ValueError("invalid receipt identity")
    artifact_hash = str(receipt.get("model_artifact_sha256") or "geometry")
    if artifact_hash != "geometry" and (
        len(artifact_hash) != 64 or not all(character in "0123456789abcdef" for character in artifact_hash)
    ):
        raise ValueError("invalid model artifact hash")
    detector_hash = str(receipt.get("detector_manifest_sha256") or "unknown")
    if detector_hash != "unknown" and (
        len(detector_hash) != 64
        or not all(character in "0123456789abcdef" for character in detector_hash)
    ):
        raise ValueError("invalid detector manifest hash")
    # Geometry settings that change the routed boxes (outline correction, cover
    # clipping) get their own receipt instead of colliding with the default one.
    variant = str(receipt.get("geometry_variant") or "")
    if variant and not variant.replace("_", "").isalnum():
        raise ValueError("invalid geometry variant")
    router = f"{ROUTER_VERSION}+{variant}" if variant else ROUTER_VERSION
    name = f"{image_hash}_{view}_{router}_{detector_hash}_{artifact_hash}.json"
    if len(name.encode()) > _MAX_RECEIPT_NAME_BYTES:
        # Long variants (e.g. with region score floors) exceed the filesystem's name
        # limit; name them by a digest of everything after the view instead. The full
        # variant and both hashes stay inside the receipt.
        digest = hashlib.sha256(f"{router}_{detector_hash}_{artifact_hash}".encode()).hexdigest()[:32]
        name = f"{image_hash}_{view}_{ROUTER_VERSION}+d{digest}.json"
    destination = root / name
    serialized = json.dumps(receipt, sort_keys=True, separators=(",", ":"))
    fd, temp_name = tempfile.mkstemp(prefix=".triage-", suffix=".tmp", dir=root)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(serialized)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp_name, 0o600)
        try:
            os.link(temp_name, destination)
        except FileExistsError:
            existing = _decision_identity(json.loads(destination.read_text()))
            current = _decision_identity(json.loads(serialized))
            if existing != current:
                rejected = destination.with_name(
                    destination.stem + f".rejected-{hashlib.sha256(serialized.encode()).hexdigest()[:12]}.json"
                )
                if not rejected.exists():
                    os.link(temp_name, rejected)
                differing = sorted(
                    key for key in set(existing) | set(current)
                    if existing.get(key) != current.get(key)
                )
                raise ValueError(
                    f"conflicting staged triage receipt: {destination} (fields: {differing})"
                )
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return destination
