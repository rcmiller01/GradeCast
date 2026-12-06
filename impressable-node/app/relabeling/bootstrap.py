from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence

from app.relabeling.family_mapping import TARGET_FAMILIES, bucket_confidence, classify_family
from app.relabeling.schemas import (
    FamilyBootstrapManifest,
    FamilyBootstrapSummary,
    FamilyCandidate,
    FamilyReviewBatch,
    FamilyReviewRecord,
    MergeConflict,
    QaReport,
    ReviewMergeReport,
    ReviewReadinessEntry,
    ReviewReadinessReport,
    ReviewValidationIssue,
    ReviewValidationReport,
    SourceInventoryEntry,
    SourceInventoryReport,
)


DEFAULT_IMAGE_ROOTS = [
    Path(r"C:\Users\rober\Documents\comic_grader\data\premium_dataset\images\train"),
    Path(r"C:\Users\rober\Documents\comic_grader\data\premium_dataset\images\val"),
    Path(r"C:\Users\rober\Documents\comic_grader\data\premium_dataset\images\test"),
    Path(r"C:\Users\rober\Documents\comic_grader\data\yolo_v7_16class\images\train"),
    Path(r"C:\Users\rober\Documents\comic_grader\data\yolo_v7_16class\images\val"),
]

DEFAULT_DISCOVERY_ROOTS = [
    Path(r"C:\Users\rober\Documents\comic_grader\runs"),
    Path(r"C:\Users\rober\Documents\comic_grader\impressable-node\data"),
    Path(r"C:\Users\rober\Documents\comic_grader\impressable-node\evidence_bundles"),
    Path(r"C:\Users\rober\Documents\comic_grader\results"),
    Path(r"C:\Users\rober\Documents\comic_grader\output"),
]

DISCOVERY_FILE_PATTERNS = (
    "*.json",
    "*.coco.json",
)

DISCOVERY_INCLUDE_RE = re.compile(
    r"(detect|prediction|infer|annot|vlm|coco|tile|output|review|label)",
    re.IGNORECASE,
)
DISCOVERY_EXCLUDE_PARTS = {
    ".git",
    "node_modules",
    ".venv",
    "__pycache__",
    ".claude",
}

DEFAULT_HARD_CASE_FAMILIES = {
    "surface_wear",
}


def resolve_image_path(image_name: str, roots: Optional[Iterable[Path]] = None) -> Optional[str]:
    for root in (roots or DEFAULT_IMAGE_ROOTS):
        candidate = root / image_name
        if candidate.exists():
            return str(candidate)
    return None


def load_sahi_detections(json_path: Path) -> tuple[list[FamilyCandidate], dict[str, int]]:
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    candidates: list[FamilyCandidate] = []
    skipped: dict[str, int] = {}

    family_counts = {family: 0 for family in TARGET_FAMILIES}
    for item in payload:
        image_name = item["image"]
        normalized_size = item.get("normalized_size")
        image_path = resolve_image_path(image_name)
        for rank_within_image, det in enumerate(item.get("detections", []), start=1):
            class_name = str(det["class"])
            family = classify_family(class_name, {"source": "sahi_detection"})
            if family is None:
                skipped[class_name] = skipped.get(class_name, 0) + 1
                continue

            bbox_xyxy = [float(v) for v in det["bbox"]]
            bbox_normalized = None
            if normalized_size and len(normalized_size) == 2:
                width, height = normalized_size
                bbox_normalized = [
                    round(bbox_xyxy[0] / max(width, 1), 6),
                    round(bbox_xyxy[1] / max(height, 1), 6),
                    round(bbox_xyxy[2] / max(width, 1), 6),
                    round(bbox_xyxy[3] / max(height, 1), 6),
                ]

            confidence = float(det["confidence"])
            family_counts[family] += 1
            candidates.append(
                FamilyCandidate(
                    source_name=json_path.name,
                    source_path=str(json_path),
                    source_kind="sahi_detection_json",
                    image_name=image_name,
                    image_path=image_path,
                    original_size=item.get("original_size"),
                    normalized_size=normalized_size,
                    scale_factor=item.get("scale_factor"),
                    family=family,
                    defect_class=class_name,
                    class_id=det.get("class_id"),
                    subtype_hint=class_name,
                    confidence=confidence,
                    confidence_bucket=bucket_confidence(confidence),
                    bbox_xyxy=bbox_xyxy,
                    bbox_normalized_xyxy=bbox_normalized,
                    candidate_rank_within_image=rank_within_image,
                    candidate_rank_within_family=family_counts[family],
                    metadata={
                        "inference_ms": item.get("inference_ms"),
                        "num_detections": item.get("num_detections"),
                    },
                )
            )
    return candidates, skipped


def load_yolo_predictions(json_path: Path) -> tuple[list[FamilyCandidate], dict[str, int]]:
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    candidates: list[FamilyCandidate] = []
    skipped: dict[str, int] = {}
    family_counts = {family: 0 for family in TARGET_FAMILIES}

    for item in payload.get("images", []):
        image_name = item["image_name"]
        for rank_within_image, pred in enumerate(item.get("predictions", []), start=1):
            class_name = str(pred.get("class_name"))
            family = classify_family(class_name, {"source": "yolo_prediction"})
            if family is None:
                skipped[class_name] = skipped.get(class_name, 0) + 1
                continue

            bbox_xyxy = [float(v) for v in pred["bbox"]]
            confidence = float(pred["confidence"])
            family_counts[family] += 1
            candidates.append(
                FamilyCandidate(
                    source_name=json_path.name,
                    source_path=str(json_path),
                    source_kind="yolo_predictions_json",
                    image_name=image_name,
                    image_path=str((json_path.parents[2] / item["image_path"]).resolve())
                    if item.get("image_path")
                    else resolve_image_path(image_name),
                    family=family,
                    defect_class=class_name,
                    class_id=pred.get("class_id"),
                    subtype_hint=class_name,
                    confidence=confidence,
                    confidence_bucket=bucket_confidence(confidence),
                    bbox_xyxy=bbox_xyxy,
                    candidate_rank_within_image=rank_within_image,
                    candidate_rank_within_family=family_counts[family],
                    metadata={},
                )
            )
    return candidates, skipped


def load_tiled_vlm_results(json_path: Path) -> tuple[list[FamilyCandidate], dict[str, int]]:
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    candidates: list[FamilyCandidate] = []
    skipped: dict[str, int] = {}
    family_counts = {family: 0 for family in TARGET_FAMILIES}

    for item in payload.get("images", []):
        image_name = item["image_name"]
        width = int(item.get("width", 0) or 0)
        height = int(item.get("height", 0) or 0)
        for rank_within_image, defect in enumerate(item.get("defects", []), start=1):
            class_name = str(defect.get("type"))
            metadata = {"description": defect.get("description"), "source": defect.get("source")}
            family = classify_family(class_name, metadata)
            if family is None:
                skipped[class_name] = skipped.get(class_name, 0) + 1
                continue

            bbox_xyxy = [float(v) for v in defect["bbox"]]
            bbox_normalized = None
            if width and height:
                bbox_normalized = [
                    round(bbox_xyxy[0] / width, 6),
                    round(bbox_xyxy[1] / height, 6),
                    round(bbox_xyxy[2] / width, 6),
                    round(bbox_xyxy[3] / height, 6),
                ]
            confidence = float(defect.get("confidence", 0.0))
            family_counts[family] += 1
            candidates.append(
                FamilyCandidate(
                    source_name=json_path.name,
                    source_path=str(json_path),
                    source_kind="tiled_vlm_json",
                    image_name=image_name,
                    image_path=str((json_path.parents[1] / item["image_path"]).resolve())
                    if item.get("image_path")
                    else resolve_image_path(image_name),
                    original_size=[width, height] if width and height else None,
                    family=family,
                    defect_class=class_name,
                    subtype_hint=class_name,
                    confidence=confidence,
                    confidence_bucket=bucket_confidence(confidence),
                    bbox_xyxy=bbox_xyxy,
                    bbox_normalized_xyxy=bbox_normalized,
                    candidate_rank_within_image=rank_within_image,
                    candidate_rank_within_family=family_counts[family],
                    metadata=metadata,
                )
            )
    return candidates, skipped


def load_coco_annotations(json_path: Path) -> tuple[list[FamilyCandidate], dict[str, int]]:
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    candidates: list[FamilyCandidate] = []
    skipped: dict[str, int] = {}
    family_counts = {family: 0 for family in TARGET_FAMILIES}
    categories = {int(c["id"]): str(c["name"]) for c in payload.get("categories", [])}
    images = {str(img["id"]): img for img in payload.get("images", [])}

    rank_by_image: dict[str, int] = {}
    for ann in payload.get("annotations", []):
        image = images.get(str(ann.get("image_id")))
        if image is None:
            continue
        class_name = categories.get(int(ann["category_id"]))
        if class_name is None:
            continue
        family = classify_family(class_name, {"source": "coco_annotation"})
        if family is None:
            skipped[class_name] = skipped.get(class_name, 0) + 1
            continue

        x, y, w, h = [float(v) for v in ann["bbox"]]
        bbox_xyxy = [x, y, x + w, y + h]
        width = int(image.get("width", 0) or 0)
        height = int(image.get("height", 0) or 0)
        bbox_normalized = None
        if width and height:
            bbox_normalized = [
                round(bbox_xyxy[0] / width, 6),
                round(bbox_xyxy[1] / height, 6),
                round(bbox_xyxy[2] / width, 6),
                round(bbox_xyxy[3] / height, 6),
            ]
        image_name = image["file_name"]
        rank_by_image[image_name] = rank_by_image.get(image_name, 0) + 1
        family_counts[family] += 1
        candidates.append(
            FamilyCandidate(
                source_name=json_path.name,
                source_path=str(json_path),
                source_kind="coco_annotations_json",
                image_name=image_name,
                image_path=resolve_image_path(image_name),
                original_size=[width, height] if width and height else None,
                family=family,
                defect_class=class_name,
                class_id=ann.get("category_id"),
                subtype_hint=class_name,
                confidence=1.0,
                confidence_bucket="high",
                bbox_xyxy=bbox_xyxy,
                bbox_normalized_xyxy=bbox_normalized,
                candidate_rank_within_image=rank_by_image[image_name],
                candidate_rank_within_family=family_counts[family],
                metadata={"annotation_id": ann.get("id"), "source": "coco_annotation"},
            )
        )
    return candidates, skipped


def load_candidates(json_path: Path) -> tuple[list[FamilyCandidate], dict[str, int]]:
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    if isinstance(payload, list) and payload and isinstance(payload[0], dict):
        sample = payload[0]
        if "detections" in sample and "image" in sample:
            return load_sahi_detections(json_path)
    if isinstance(payload, dict):
        if "images" in payload and payload["images"]:
            sample = payload["images"][0]
            if "predictions" in sample:
                return load_yolo_predictions(json_path)
            if "defects" in sample:
                return load_tiled_vlm_results(json_path)
        if "annotations" in payload and "categories" in payload:
            return load_coco_annotations(json_path)
    raise ValueError(f"Unsupported source schema: {json_path}")


def detect_source_schema(json_path: Path) -> str:
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    if isinstance(payload, list) and payload and isinstance(payload[0], dict):
        sample = payload[0]
        if "detections" in sample and "image" in sample:
            return "sahi_detection_json"
    if isinstance(payload, dict):
        if "images" in payload and payload["images"]:
            sample = payload["images"][0]
            if "predictions" in sample:
                return "yolo_predictions_json"
            if "defects" in sample:
                return "tiled_vlm_json"
        if "annotations" in payload and "categories" in payload:
            return "coco_annotations_json"
    raise ValueError(f"Unsupported source schema: {json_path}")


def discover_candidate_sources(
    roots: Optional[Sequence[Path]] = None,
) -> list[Path]:
    discovered: list[Path] = []
    seen: set[Path] = set()

    for root in roots or DEFAULT_DISCOVERY_ROOTS:
        if not root.exists():
            continue
        for pattern in DISCOVERY_FILE_PATTERNS:
            for path in root.rglob(pattern):
                if path in seen:
                    continue
                if any(part in DISCOVERY_EXCLUDE_PARTS for part in path.parts):
                    continue
                if not DISCOVERY_INCLUDE_RE.search(str(path)):
                    continue
                seen.add(path)
                discovered.append(path)

    discovered.sort()
    return discovered


def inspect_source_paths(source_paths: Sequence[Path]) -> SourceInventoryReport:
    report = SourceInventoryReport(
        roots=sorted({str(path.parent) for path in source_paths}),
        total_files_seen=len(source_paths),
    )

    for path in source_paths:
        entry = SourceInventoryEntry(
            source_path=str(path),
            source_name=path.name,
        )
        try:
            entry.schema_kind = detect_source_schema(path)
            candidates, skipped = load_candidates(path)
            family_counts = {family: 0 for family in TARGET_FAMILIES}
            for candidate in candidates:
                family_counts[candidate.family] = family_counts.get(candidate.family, 0) + 1

            entry.loadable = True
            entry.candidate_count = len(candidates)
            entry.unique_images = len({candidate.image_name for candidate in candidates})
            entry.family_counts = {k: v for k, v in family_counts.items() if v > 0}
            entry.skipped_classes = skipped
        except Exception as exc:  # pragma: no cover - diagnostic path
            entry.error = str(exc)
        report.inventory.append(entry)

    report.inventory.sort(
        key=lambda item: (
            not item.loadable,
            -item.candidate_count,
            item.source_name.lower(),
        )
    )
    return report


def build_pass1_manifest(
    source_paths: List[Path],
    requested_per_family: int = 50,
) -> FamilyBootstrapManifest:
    all_candidates: list[FamilyCandidate] = []
    skipped: dict[str, int] = {}
    for path in source_paths:
        candidates, skipped_local = load_candidates(path)
        all_candidates.extend(candidates)
        for class_name, count in skipped_local.items():
            skipped[class_name] = skipped.get(class_name, 0) + count

    selections: dict[str, list[FamilyCandidate]] = {}
    family_summaries: list[FamilyBootstrapSummary] = []

    for family in TARGET_FAMILIES:
        family_candidates = [c for c in all_candidates if c.family == family]
        family_candidates.sort(
            key=lambda item: (
                {"high": 0, "medium": 1, "low": 2}[item.confidence_bucket],
                -item.confidence,
                item.image_name,
            )
        )

        selected: list[FamilyCandidate] = []
        seen_images: set[str] = set()
        for bucket_name in ("high", "medium", "low"):
            bucket_candidates = [
                c for c in family_candidates if c.confidence_bucket == bucket_name
            ]
            for candidate in bucket_candidates:
                if len(selected) >= requested_per_family:
                    break
                if candidate.image_name in seen_images:
                    continue
                selected.append(candidate)
                seen_images.add(candidate.image_name)
            if len(selected) >= requested_per_family:
                break

        selections[family] = selected
        family_summaries.append(
            FamilyBootstrapSummary(
                family=family,
                total_candidates=len(family_candidates),
                unique_images=len({c.image_name for c in family_candidates}),
                high_count=sum(1 for c in family_candidates if c.confidence_bucket == "high"),
                medium_count=sum(1 for c in family_candidates if c.confidence_bucket == "medium"),
                low_count=sum(1 for c in family_candidates if c.confidence_bucket == "low"),
                selected_count=len(selected),
            )
        )

    return FamilyBootstrapManifest(
        strategy="pass1_high_then_medium_then_low_unique_images",
        requested_per_family=requested_per_family,
        sources=[str(path) for path in source_paths],
        family_summaries=family_summaries,
        selections=selections,
        skipped_classes=skipped,
    )


def filter_manifest_families(
    manifest: FamilyBootstrapManifest,
    families: Sequence[str],
) -> FamilyBootstrapManifest:
    selected_families = [family for family in TARGET_FAMILIES if family in set(families)]
    summary_by_family = {summary.family: summary for summary in manifest.family_summaries}
    return FamilyBootstrapManifest(
        strategy=manifest.strategy,
        requested_per_family=manifest.requested_per_family,
        sources=list(manifest.sources),
        family_summaries=[
            summary_by_family[family]
            for family in selected_families
            if family in summary_by_family
        ],
        selections={
            family: list(manifest.selections.get(family, []))
            for family in selected_families
        },
        skipped_classes=dict(manifest.skipped_classes),
    )


def classify_family_state(
    summary: FamilyBootstrapSummary,
    requested_count: int,
    *,
    hard_case_families: Optional[Sequence[str]] = None,
    external_needed_families: Optional[Sequence[str]] = None,
) -> str:
    hard_cases = set(hard_case_families or DEFAULT_HARD_CASE_FAMILIES)
    external_needed = set(external_needed_families or [])

    if summary.family in hard_cases and summary.selected_count > 0:
        return "family_hard_case"
    if summary.selected_count >= requested_count:
        return "gold_ready"
    if summary.selected_count > 0:
        if summary.family in external_needed:
            return "externally_needed"
        if summary.selected_count >= max(10, min(requested_count, 20)):
            return "seed_ready"
        return "candidate_sparse"
    if summary.family in external_needed:
        return "externally_needed"
    return "candidate_sparse"


def manifest_to_review_batches(
    manifest: FamilyBootstrapManifest,
    iteration: int = 1,
) -> list[FamilyReviewBatch]:
    batches: list[FamilyReviewBatch] = []
    for family, candidates in manifest.selections.items():
        batches.append(
            FamilyReviewBatch(
                family=family,
                batch_name=f"{family}_pass{iteration}",
                iteration=iteration,
                sampling_strategy=manifest.strategy,
                records=[
                    FamilyReviewRecord(candidate=candidate)
                    for candidate in candidates
                ],
            )
        )
    return batches


def build_qa_report(batch: FamilyReviewBatch) -> QaReport:
    report = QaReport(
        family=batch.family,
        batch_name=batch.batch_name,
        total_records=len(batch.records),
    )
    for record in batch.records:
        bucket = record.candidate.confidence_bucket
        report.confidence_bucket_distribution[bucket] = (
            report.confidence_bucket_distribution.get(bucket, 0) + 1
        )
        if record.final_annotation is None:
            continue

        action = record.final_annotation.review_action
        if action == "corrected_bbox":
            report.corrected_boxes += 1
        elif action == "removed_false_positive":
            report.removed_false_positives += 1
        elif action == "added_missing":
            report.added_missing += 1
        elif action == "relabeled":
            report.relabeled += 1
        elif action == "kept":
            report.kept += 1

        report.accepted_proposals += 1
        sev_key = str(record.final_annotation.severity)
        report.severity_distribution[sev_key] = report.severity_distribution.get(sev_key, 0) + 1
        can_key = record.final_annotation.canonicality
        report.canonicality_distribution[can_key] = (
            report.canonicality_distribution.get(can_key, 0) + 1
        )
        subtype = record.final_annotation.type
        report.subtype_distribution[subtype] = report.subtype_distribution.get(subtype, 0) + 1
    return report


def build_review_readiness_report(
    manifest: FamilyBootstrapManifest,
    ready_families: Optional[Sequence[str]] = None,
    manifest_path: Optional[Path] = None,
    hard_case_families: Optional[Sequence[str]] = None,
    external_needed_families: Optional[Sequence[str]] = None,
) -> ReviewReadinessReport:
    ready_set = set(ready_families or [])
    report = ReviewReadinessReport(
        manifest_path=str(manifest_path) if manifest_path else None,
    )
    summary_by_family = {summary.family: summary for summary in manifest.family_summaries}

    for family in TARGET_FAMILIES:
        summary = summary_by_family.get(family)
        if summary is None:
            continue
        entry = ReviewReadinessEntry(
            family=family,
            requested_count=manifest.requested_per_family,
            selected_count=summary.selected_count,
            total_candidates=summary.total_candidates,
            unique_images=summary.unique_images,
            state=classify_family_state(
                summary,
                manifest.requested_per_family,
                hard_case_families=hard_case_families,
                external_needed_families=external_needed_families,
            ),
            status=(
                "ready"
                if family in ready_set and summary.selected_count >= manifest.requested_per_family
                else "seed"
                if summary.selected_count > 0
                else "blocked"
            ),
        )
        if entry.state == "gold_ready":
            report.ready_families.append(entry)
        elif entry.state in {"seed_ready", "family_hard_case", "candidate_sparse"}:
            report.seed_families.append(entry)
        else:
            report.blocked_families.append(entry)

    return report


def candidate_record_key(record: FamilyReviewRecord) -> str:
    bbox = ",".join(f"{value:.4f}" for value in record.candidate.bbox_xyxy)
    return (
        f"{record.candidate.family}|{record.candidate.image_name}|"
        f"{record.candidate.defect_class}|{bbox}"
    )


def is_record_reviewed(record: FamilyReviewRecord) -> bool:
    return (
        record.final_annotation is not None
        or bool(record.added_instances)
        or record.corrected_bbox_xyxy is not None
        or record.reviewer is not None
        or record.reviewed_at is not None
    )


def is_record_complete(record: FamilyReviewRecord) -> bool:
    return (
        record.final_annotation is not None
        and record.reviewer is not None
        and record.reviewed_at is not None
    )


def validate_review_batch(batch: FamilyReviewBatch) -> ReviewValidationReport:
    issues: list[ReviewValidationIssue] = []
    reviewed_records = 0
    completed_records = 0

    for index, record in enumerate(batch.records):
        reviewed = is_record_reviewed(record)
        if reviewed:
            reviewed_records += 1
        if is_record_complete(record):
            completed_records += 1

        if record.final_annotation is None:
            if reviewed:
                issues.append(
                    ReviewValidationIssue(
                        severity="warning",
                        code="partial_review_without_final_annotation",
                        message="Record has review metadata but no final annotation.",
                        record_index=index,
                        image_name=record.candidate.image_name,
                    )
                )
            continue

        annotation = record.final_annotation
        if annotation.family != batch.family:
            issues.append(
                ReviewValidationIssue(
                    severity="error",
                    code="family_mismatch",
                    message="Final annotation family does not match batch family.",
                    record_index=index,
                    image_name=record.candidate.image_name,
                )
            )
        if annotation.review_action == "corrected_bbox" and record.corrected_bbox_xyxy is None:
            issues.append(
                ReviewValidationIssue(
                    severity="error",
                    code="missing_corrected_bbox",
                    message="Review action is corrected_bbox but corrected_bbox_xyxy is missing.",
                    record_index=index,
                    image_name=record.candidate.image_name,
                )
            )
        if not record.reviewer:
            issues.append(
                ReviewValidationIssue(
                    severity="error",
                    code="missing_reviewer",
                    message="Completed review record is missing reviewer.",
                    record_index=index,
                    image_name=record.candidate.image_name,
                )
            )
        if not record.reviewed_at:
            issues.append(
                ReviewValidationIssue(
                    severity="error",
                    code="missing_reviewed_at",
                    message="Completed review record is missing reviewed_at timestamp.",
                    record_index=index,
                    image_name=record.candidate.image_name,
                )
            )
        if not annotation.notes_freeform.strip():
            issues.append(
                ReviewValidationIssue(
                    severity="error",
                    code="empty_notes_freeform",
                    message="Completed review record is missing notes_freeform content.",
                    record_index=index,
                    image_name=record.candidate.image_name,
                )
            )

    completion_rate = 0.0
    if batch.records:
        completion_rate = round(completed_records / len(batch.records), 4)

    return ReviewValidationReport(
        family=batch.family,
        batch_name=batch.batch_name,
        total_records=len(batch.records),
        reviewed_records=reviewed_records,
        completed_records=completed_records,
        completion_rate=completion_rate,
        issues=issues,
    )


def merge_review_batches(batches: Sequence[FamilyReviewBatch], batch_paths: Sequence[Path]) -> tuple[FamilyReviewBatch, ReviewMergeReport]:
    if not batches:
        raise ValueError("At least one batch is required for merge.")

    family = batches[0].family
    batch_name = batches[0].batch_name
    for batch in batches:
        if batch.family != family:
            raise ValueError("Cannot merge batches from different families.")
        if batch.batch_name != batch_name:
            raise ValueError("Cannot merge batches with different batch names.")

    by_key: dict[str, FamilyReviewRecord] = {}
    conflict_map: dict[str, MergeConflict] = {}

    for batch, batch_path in zip(batches, batch_paths):
        for record in batch.records:
            key = candidate_record_key(record)
            existing = by_key.get(key)
            if existing is None:
                by_key[key] = record
                continue

            if existing.model_dump() == record.model_dump():
                continue

            if is_record_complete(existing) and is_record_complete(record):
                conflict = conflict_map.get(key)
                if conflict is None:
                    conflict = MergeConflict(
                        image_name=record.candidate.image_name,
                        record_key=key,
                        message="Conflicting completed reviews for the same candidate.",
                        batch_paths=[],
                    )
                    conflict_map[key] = conflict
                for raw_path in (str(batch_path),):
                    if raw_path not in conflict.batch_paths:
                        conflict.batch_paths.append(raw_path)
                continue

            if is_record_complete(record) and not is_record_complete(existing):
                by_key[key] = record

    merged_records = sorted(
        by_key.values(),
        key=lambda record: (
            record.candidate.family,
            record.candidate.image_name,
            record.candidate.candidate_rank_within_image or 0,
            record.candidate.candidate_rank_within_family or 0,
        ),
    )
    merged_batch = FamilyReviewBatch(
        family=family,
        batch_name=batch_name,
        iteration=batches[0].iteration,
        sampling_strategy=batches[0].sampling_strategy,
        records=merged_records,
    )
    merge_report = ReviewMergeReport(
        family=family,
        batch_name=batch_name,
        source_batches=[str(path) for path in batch_paths],
        merged_record_count=len(merged_records),
        completed_record_count=sum(1 for record in merged_records if is_record_complete(record)),
        conflicts=list(conflict_map.values()),
    )
    return merged_batch, merge_report
