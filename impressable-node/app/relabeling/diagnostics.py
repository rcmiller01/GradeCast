from __future__ import annotations

import json
from collections import Counter
import math
from pathlib import Path
from typing import Iterable, Sequence

from app.relabeling.bootstrap import detect_source_schema, load_candidates, resolve_image_path
from app.relabeling.family_mapping import TARGET_FAMILIES
from app.relabeling.schemas import FamilyBootstrapManifest, FamilyCandidate, FamilyReviewBatch, FamilyReviewRecord


def load_manifest(manifest_path: Path) -> FamilyBootstrapManifest:
    return FamilyBootstrapManifest.model_validate_json(
        manifest_path.read_text(encoding="utf-8")
    )


def load_inventory(inventory_path: Path) -> dict:
    return json.loads(inventory_path.read_text(encoding="utf-8"))


def family_candidates_from_manifest(
    manifest: FamilyBootstrapManifest,
    family: str,
) -> list[dict]:
    candidates: list[dict] = []
    for source in manifest.sources:
        loaded, _ = load_candidates(Path(source))
        candidates.extend(
            candidate.model_dump()
            for candidate in loaded
            if candidate.family == family
        )
    return candidates


def load_raw_candidates_for_classes(
    source_path: Path,
    class_names: Sequence[str],
) -> list[dict]:
    payload = json.loads(source_path.read_text(encoding="utf-8"))
    schema = detect_source_schema(source_path)
    wanted = set(class_names)
    results: list[dict] = []

    if schema == "coco_annotations_json":
        categories = {int(c["id"]): str(c["name"]) for c in payload.get("categories", [])}
        images = {str(img["id"]): img for img in payload.get("images", [])}
        for ann in payload.get("annotations", []):
            class_name = categories.get(int(ann["category_id"]))
            if class_name not in wanted:
                continue
            image = images.get(str(ann.get("image_id")))
            if image is None:
                continue
            x, y, w, h = [float(v) for v in ann["bbox"]]
            width = int(image.get("width", 0) or 0)
            height = int(image.get("height", 0) or 0)
            results.append(
                {
                    "source_name": source_path.name,
                    "source_path": str(source_path),
                    "schema_kind": schema,
                    "image_name": image["file_name"],
                    "image_path": resolve_image_path(image["file_name"]),
                    "class_name": class_name,
                    "confidence": 1.0,
                    "confidence_bucket": "high",
                    "bbox_xyxy": [x, y, x + w, y + h],
                    "image_size": [width, height] if width and height else None,
                    "metadata": {"annotation_id": ann.get("id")},
                }
            )
        return results

    if schema == "tiled_vlm_json":
        for item in payload.get("images", []):
            width = int(item.get("width", 0) or 0)
            height = int(item.get("height", 0) or 0)
            for defect in item.get("defects", []):
                class_name = str(defect.get("type"))
                if class_name not in wanted:
                    continue
                results.append(
                    {
                        "source_name": source_path.name,
                        "source_path": str(source_path),
                        "schema_kind": schema,
                        "image_name": item["image_name"],
                        "image_path": str((source_path.parents[1] / item["image_path"]).resolve())
                        if item.get("image_path")
                        else resolve_image_path(item["image_name"]),
                        "class_name": class_name,
                        "confidence": float(defect.get("confidence", 0.0)),
                        "confidence_bucket": (
                            "high"
                            if float(defect.get("confidence", 0.0)) >= 0.70
                            else "medium"
                            if float(defect.get("confidence", 0.0)) >= 0.35
                            else "low"
                        ),
                        "bbox_xyxy": [float(v) for v in defect["bbox"]],
                        "image_size": [width, height] if width and height else None,
                        "metadata": {"description": defect.get("description"), "source": defect.get("source")},
                    }
                )
        return results

    if schema == "sahi_detection_json":
        for item in payload:
            for defect in item.get("detections", []):
                class_name = str(defect.get("class"))
                if class_name not in wanted:
                    continue
                results.append(
                    {
                        "source_name": source_path.name,
                        "source_path": str(source_path),
                        "schema_kind": schema,
                        "image_name": item["image"],
                        "image_path": resolve_image_path(item["image"]),
                        "class_name": class_name,
                        "confidence": float(defect.get("confidence", 0.0)),
                        "confidence_bucket": (
                            "high"
                            if float(defect.get("confidence", 0.0)) >= 0.70
                            else "medium"
                            if float(defect.get("confidence", 0.0)) >= 0.35
                            else "low"
                        ),
                        "bbox_xyxy": [float(v) for v in defect["bbox"]],
                        "image_size": item.get("normalized_size") or item.get("original_size"),
                        "metadata": {},
                    }
                )
        return results

    if schema == "yolo_predictions_json":
        for item in payload.get("images", []):
            for pred in item.get("predictions", []):
                class_name = str(pred.get("class_name"))
                if class_name not in wanted:
                    continue
                results.append(
                    {
                        "source_name": source_path.name,
                        "source_path": str(source_path),
                        "schema_kind": schema,
                        "image_name": item["image_name"],
                        "image_path": str((source_path.parents[2] / item["image_path"]).resolve())
                        if item.get("image_path")
                        else resolve_image_path(item["image_name"]),
                        "class_name": class_name,
                        "confidence": float(pred.get("confidence", 0.0)),
                        "confidence_bucket": (
                            "high"
                            if float(pred.get("confidence", 0.0)) >= 0.70
                            else "medium"
                            if float(pred.get("confidence", 0.0)) >= 0.35
                            else "low"
                        ),
                        "bbox_xyxy": [float(v) for v in pred["bbox"]],
                        "image_size": None,
                        "metadata": {"class_id": pred.get("class_id")},
                    }
                )
        return results

    raise ValueError(f"Unsupported source schema for raw candidate extraction: {source_path}")


def _top_counter(counter: Counter, limit: int = 10) -> list[dict]:
    return [
        {"value": value, "count": count}
        for value, count in counter.most_common(limit)
    ]


def related_skipped_classes(
    inventory: dict,
    keywords: Sequence[str],
) -> list[dict]:
    results: list[dict] = []
    lowered = [keyword.lower() for keyword in keywords]
    for item in inventory.get("inventory", []):
        skipped = item.get("skipped_classes", {})
        related = {
            class_name: count
            for class_name, count in skipped.items()
            if any(keyword in class_name.lower() for keyword in lowered)
        }
        if related:
            results.append(
                {
                    "source_path": item.get("source_path"),
                    "source_name": item.get("source_name"),
                    "schema_kind": item.get("schema_kind"),
                    "related_skipped_classes": related,
                }
            )
    return results


def build_surface_wear_diagnostic(
    manifest: FamilyBootstrapManifest,
    inventory: dict,
) -> dict:
    family = "surface_wear"
    candidates = family_candidates_from_manifest(manifest, family)
    selected = [candidate.model_dump() for candidate in manifest.selections.get(family, [])]

    source_counter = Counter(candidate["source_name"] for candidate in candidates)
    selected_source_counter = Counter(candidate["source_name"] for candidate in selected)
    confidence_counter = Counter(candidate["confidence_bucket"] for candidate in candidates)
    selected_confidence_counter = Counter(candidate["confidence_bucket"] for candidate in selected)
    class_counter = Counter(candidate["defect_class"] for candidate in candidates)
    image_counter = Counter(candidate["image_name"] for candidate in candidates)
    missing_image_path_count = sum(1 for candidate in candidates if not candidate.get("image_path"))

    mapping_gaps = related_skipped_classes(
        inventory,
        keywords=["surface", "scuff", "abrasion", "rub", "gloss", "dirt", "sun_damage"],
    )
    findings: list[str] = []
    recommendations: list[str] = []

    if len(source_counter) <= 2:
        findings.append(
            "Current mapped surface_wear coverage comes from only two sources, so the family is source-narrow as well as underfilled."
        )
        recommendations.append(
            "Widen candidate admission by explicitly testing skipped surface-adjacent classes from richer VLM and COCO sources."
        )
    if selected_confidence_counter.get("low", 0) >= max(1, len(selected) // 2):
        findings.append(
            "Most selected surface_wear examples are low-confidence, which suggests confidence depression rather than a clean shortage of imagery."
        )
        recommendations.append(
            "Review medium and low-confidence surface proposals intentionally instead of treating them as ordinary tail noise."
        )
    if mapping_gaps:
        findings.append(
            "Multiple internal sources carry unmapped surface-adjacent labels such as surface_damage, surface_chip, dirt, and sun_damage."
        )
        recommendations.append(
            "Run a short mapping audit before adding new acquisition logic; surface_wear may be underfed by alias gaps and family-boundary drift."
        )
    if len(class_counter) == 1:
        findings.append(
            "All currently selected examples use the single class surface_wear, so the family lacks subtype diversity in the present candidate pool."
        )
        recommendations.append(
            "Sample visually diverse candidates from skipped surface-adjacent labels to test whether the current family definition is too narrow."
        )

    return {
        "family": family,
        "selected_count": len(selected),
        "total_candidates": len(candidates),
        "unique_images": len({candidate["image_name"] for candidate in candidates}),
        "selected_unique_images": len({candidate["image_name"] for candidate in selected}),
        "all_source_distribution": _top_counter(source_counter, limit=20),
        "selected_source_distribution": _top_counter(selected_source_counter, limit=20),
        "all_confidence_distribution": dict(confidence_counter),
        "selected_confidence_distribution": dict(selected_confidence_counter),
        "defect_class_distribution": dict(class_counter),
        "top_duplicate_images": _top_counter(image_counter, limit=10),
        "missing_image_path_count": missing_image_path_count,
        "related_skipped_classes": mapping_gaps,
        "findings": findings,
        "recommended_actions": recommendations,
    }


def _sample_candidates(candidates: list[dict], limit: int = 12) -> list[dict]:
    ordered = sorted(
        candidates,
        key=lambda item: (
            {"high": 0, "medium": 1, "low": 2}.get(item.get("confidence_bucket", "low"), 3),
            -(item.get("confidence") or 0.0),
            item.get("image_name") or "",
        ),
    )
    seen_images: set[str] = set()
    sampled: list[dict] = []
    for candidate in ordered:
        image_name = candidate.get("image_name")
        if image_name in seen_images:
            continue
        sampled.append(candidate)
        seen_images.add(image_name)
        if len(sampled) >= limit:
            break
    return sampled


def build_surface_wear_mapping_audit(
    inventory: dict,
    class_decisions: dict[str, str] | None = None,
) -> dict:
    adjacent_classes = ["surface_damage", "surface_chip", "dirt", "sun_damage"]
    decisions = class_decisions or {
        "surface_damage": "ambiguous_requires_human_policy",
        "surface_chip": "keep_excluded",
        "dirt": "ambiguous_requires_human_policy",
        "sun_damage": "map_into_surface_wear_subtype",
    }
    class_reports: list[dict] = []

    for class_name in adjacent_classes:
        matching_sources = []
        for item in inventory.get("inventory", []):
            count = item.get("skipped_classes", {}).get(class_name)
            if count:
                matching_sources.append(item)

        raw_candidates: list[dict] = []
        per_source = []
        for item in matching_sources:
            source_path = Path(item["source_path"])
            extracted = load_raw_candidates_for_classes(source_path, [class_name])
            raw_candidates.extend(extracted)
            per_source.append(
                {
                    "source_path": item["source_path"],
                    "source_name": item["source_name"],
                    "schema_kind": item.get("schema_kind"),
                    "class_count": item.get("skipped_classes", {}).get(class_name, 0),
                    "unique_images": len({candidate["image_name"] for candidate in extracted}),
                }
            )

        confidence_distribution = Counter(candidate.get("confidence_bucket", "high") for candidate in raw_candidates)
        image_counter = Counter(candidate["image_name"] for candidate in raw_candidates)
        class_reports.append(
            {
                "class_name": class_name,
                "source_count": len(matching_sources),
                "total_candidates": len(raw_candidates),
                "unique_images": len({candidate["image_name"] for candidate in raw_candidates}),
                "confidence_distribution": dict(confidence_distribution),
                "top_sources": sorted(per_source, key=lambda item: (-item["class_count"], item["source_name"]))[:10],
                "sample_candidates": _sample_candidates(raw_candidates, limit=15),
                "top_duplicate_images": _top_counter(image_counter, limit=10),
                "judgment": decisions.get(class_name, "ambiguous_requires_human_policy"),
            }
        )

    suggested_decision = (
        "keep surface_wear as one family but widen intake via explicit subtypes and policy rules"
    )
    return {
        "family": "surface_wear",
        "adjacent_classes": class_reports,
        "explicit_decision": suggested_decision,
        "summary": [
            "surface_chip behaves more like structural loss than pure surface wear and should stay excluded unless policy changes.",
            "sun_damage looks like a plausible surface-wear sibling subtype because it reflects broad surface change rather than paper loss.",
            "surface_damage and dirt need human policy review because they can mix true wear with removable grime or generic catch-all labeling.",
        ],
    }


def build_targeted_sparse_candidate_pull(
    inventory: dict,
    class_groups: dict[str, Sequence[str]] | None = None,
) -> dict:
    groups = class_groups or {
        "foxing_aging": ["dirt", "sun_damage", "water_stain"],
        "tape_restoration": ["restoration", "staple_rust"],
    }
    family_reports: list[dict] = []
    for family, class_names in groups.items():
        class_reports = []
        for class_name in class_names:
            matching_sources = []
            raw_candidates: list[dict] = []
            for item in inventory.get("inventory", []):
                skipped = item.get("skipped_classes", {})
                count = skipped.get(class_name)
                if not count:
                    continue
                matching_sources.append(item)
                raw_candidates.extend(load_raw_candidates_for_classes(Path(item["source_path"]), [class_name]))

            source_counter = Counter(candidate["source_name"] for candidate in raw_candidates)
            class_reports.append(
                {
                    "class_name": class_name,
                    "source_count": len(matching_sources),
                    "candidate_count": len(raw_candidates),
                    "unique_images": len({candidate["image_name"] for candidate in raw_candidates}),
                    "source_distribution": _top_counter(source_counter, limit=10),
                    "sample_candidates": _sample_candidates(raw_candidates, limit=12),
                }
            )

        family_reports.append(
            {
                "family": family,
                "related_classes": class_reports,
                "recommendation": (
                    "run internal candidate review from these adjacent classes before considering external acquisition"
                ),
            }
        )

    return {
        "families": family_reports,
        "note": "These candidate pulls are intentionally class-targeted rather than broad rescans.",
    }


def _weighted_class_quotas(priorities: dict[str, int], total: int) -> dict[str, int]:
    total_weight = sum(priorities.values()) or 1
    quotas = {
        class_name: max(1, math.floor(total * weight / total_weight))
        for class_name, weight in priorities.items()
    }
    allocated = sum(quotas.values())
    ordered = sorted(priorities.items(), key=lambda item: (-item[1], item[0]))
    index = 0
    while allocated < total and ordered:
        class_name = ordered[index % len(ordered)][0]
        quotas[class_name] += 1
        allocated += 1
        index += 1
    return quotas


def build_sparse_seed_batches(
    inventory: dict,
    *,
    target_per_family: int = 30,
    max_source_share: float = 0.4,
) -> tuple[list[FamilyReviewBatch], dict]:
    family_specs = {
        "foxing_aging": {"water_stain": 4, "sun_damage": 2, "dirt": 1},
        "tape_restoration": {"restoration": 3, "staple_rust": 2},
    }
    max_per_source = max(1, math.ceil(target_per_family * max_source_share))
    batches: list[FamilyReviewBatch] = []
    summary: dict[str, dict] = {}

    for family, priorities in family_specs.items():
        quotas = _weighted_class_quotas(priorities, target_per_family)
        raw_by_class: dict[str, list[dict]] = {}
        for class_name in priorities:
            extracted: list[dict] = []
            for item in inventory.get("inventory", []):
                if item.get("skipped_classes", {}).get(class_name):
                    extracted.extend(load_raw_candidates_for_classes(Path(item["source_path"]), [class_name]))
            raw_by_class[class_name] = sorted(
                extracted,
                key=lambda item: (
                    {"high": 0, "medium": 1, "low": 2}.get(item.get("confidence_bucket", "low"), 3),
                    -(item.get("confidence") or 0.0),
                    item.get("image_name") or "",
                ),
            )

        selected: list[FamilyCandidate] = []
        selected_keys: set[tuple[str, str]] = set()
        source_counts: Counter[str] = Counter()
        class_counts: Counter[str] = Counter()

        for class_name, quota in sorted(quotas.items(), key=lambda item: (-priorities[item[0]], item[0])):
            for raw in raw_by_class.get(class_name, []):
                if class_counts[class_name] >= quota:
                    break
                if source_counts[raw["source_name"]] >= max_per_source:
                    continue
                image_key = (raw["image_name"], class_name)
                if image_key in selected_keys:
                    continue
                candidate = FamilyCandidate(
                    source_name=raw["source_name"],
                    source_path=raw["source_path"],
                    source_kind=raw["schema_kind"],
                    image_name=raw["image_name"],
                    image_path=raw.get("image_path"),
                    original_size=raw.get("image_size"),
                    family=family,
                    defect_class=class_name,
                    subtype_hint=class_name,
                    confidence=float(raw.get("confidence") or 0.0),
                    confidence_bucket=str(raw.get("confidence_bucket") or "low"),
                    bbox_xyxy=list(raw["bbox_xyxy"]),
                    metadata={"seed_source_class": class_name, **(raw.get("metadata") or {})},
                )
                selected.append(candidate)
                selected_keys.add(image_key)
                source_counts[raw["source_name"]] += 1
                class_counts[class_name] += 1

        batch = FamilyReviewBatch(
            family=family,
            batch_name=f"{family}_seed_v1",
            iteration=1,
            sampling_strategy="seed_v1_targeted_sparse_with_source_diversity",
            records=[FamilyReviewRecord(candidate=candidate) for candidate in selected],
        )
        batches.append(batch)
        summary[family] = {
            "requested_count": target_per_family,
            "selected_count": len(selected),
            "class_counts": dict(class_counts),
            "source_distribution": dict(source_counts),
            "max_per_source": max_per_source,
        }

    return batches, summary


def build_sparse_family_plan(
    manifest: FamilyBootstrapManifest,
    inventory: dict,
    families: Iterable[str] = ("foxing_aging", "tape_restoration"),
) -> dict:
    reports: list[dict] = []
    for family in families:
        candidates = family_candidates_from_manifest(manifest, family)
        selected = [candidate.model_dump() for candidate in manifest.selections.get(family, [])]

        source_counter = Counter(candidate["source_name"] for candidate in candidates)
        confidence_counter = Counter(candidate["confidence_bucket"] for candidate in candidates)
        class_counter = Counter(candidate["defect_class"] for candidate in candidates)

        if family == "foxing_aging":
            related = related_skipped_classes(
                inventory,
                keywords=["fox", "aging", "tanning", "sun_damage", "dirt", "stain"],
            )
        else:
            related = related_skipped_classes(
                inventory,
                keywords=["tape", "restor", "glue", "staple"],
            )

        recommendations: list[str] = []
        if len(candidates) < 10:
            recommendations.append(
                "Keep this family out of full gold review and treat current examples as acquisition seeds."
            )
        if related:
            recommendations.append(
                "Inspect the related skipped classes source-by-source before resorting to external acquisition."
            )
        else:
            recommendations.append(
                "Internal mapped coverage is exhausted enough that targeted external acquisition is likely justified soon."
            )
        if family == "foxing_aging":
            recommendations.append(
                "Prioritize internal searches over aging-like labels and back-cover or paper-tone-heavy subsets."
            )
        if family == "tape_restoration":
            recommendations.append(
                "Prioritize internal searches over restoration, glue residue, and staple-rust-like labels before any broader crawl."
            )

        reports.append(
            {
                "family": family,
                "selected_count": len(selected),
                "total_candidates": len(candidates),
                "unique_images": len({candidate["image_name"] for candidate in candidates}),
                "source_distribution": _top_counter(source_counter, limit=20),
                "confidence_distribution": dict(confidence_counter),
                "defect_class_distribution": dict(class_counter),
                "related_skipped_classes": related,
                "likely_external_needed": len(candidates) < 10 and len(related) == 0,
                "recommendations": recommendations,
            }
        )

    return {
        "families": reports,
        "target_families": list(families),
        "inventory_source_count": len(inventory.get("inventory", [])),
        "loadable_source_count": sum(
            1 for item in inventory.get("inventory", []) if item.get("loadable")
        ),
    }
