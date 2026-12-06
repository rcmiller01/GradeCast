from __future__ import annotations

import json
from pathlib import Path

from app.relabeling.bootstrap import (
    build_pass1_manifest,
    build_review_readiness_report,
    inspect_source_paths,
    merge_review_batches,
    validate_review_batch,
)
from app.relabeling.diagnostics import build_sparse_seed_batches
from app.relabeling.family_mapping import classify_family
from app.relabeling.schemas import FamilyBootstrapManifest, FamilyReviewBatch


def _write_coco_source(path: Path) -> Path:
    payload = {
        "images": [
            {"id": 1, "file_name": "img_a.jpg", "width": 600, "height": 900},
            {"id": 2, "file_name": "img_b.jpg", "width": 600, "height": 900},
            {"id": 3, "file_name": "img_c.jpg", "width": 600, "height": 900},
        ],
        "categories": [
            {"id": 1, "name": "spine_tick"},
            {"id": 2, "name": "surface_wear"},
            {"id": 3, "name": "foxing"},
        ],
        "annotations": [
            {"id": 101, "image_id": 1, "category_id": 1, "bbox": [10, 20, 30, 40]},
            {"id": 102, "image_id": 2, "category_id": 1, "bbox": [12, 25, 22, 35]},
            {"id": 103, "image_id": 3, "category_id": 2, "bbox": [40, 60, 70, 90]},
            {"id": 104, "image_id": 3, "category_id": 3, "bbox": [100, 110, 50, 60]},
        ],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_family_mapping_covers_sparse_and_hard_case_aliases() -> None:
    assert classify_family("spine_tick") == "spine_defects"
    assert classify_family("surface_wear") == "surface_wear"
    assert classify_family("foxing") == "foxing_aging"
    assert classify_family("tape") == "tape_restoration"
    assert classify_family("color_shift") == "color_printing_defects"
    assert classify_family("sun_damage", {"source": "coco_annotation"}) == "surface_wear"
    assert classify_family(
        "surface_damage",
        {"description": "surface wear and possible color loss in central spine area with visible texture damage"},
    ) == "surface_wear"
    assert classify_family(
        "surface_damage",
        {"description": "larger irregular white area indicating significant material loss or damage"},
    ) is None
    assert classify_family("surface_chip", {"source": "coco_annotation"}) is None


def test_source_inventory_loads_coco_source(tmp_path: Path) -> None:
    source = _write_coco_source(tmp_path / "tiny.coco.json")
    report = inspect_source_paths([source])

    assert report.total_files_seen == 1
    assert len(report.inventory) == 1
    entry = report.inventory[0]
    assert entry.loadable is True
    assert entry.schema_kind == "coco_annotations_json"
    assert entry.candidate_count == 4
    assert entry.family_counts == {
        "spine_defects": 2,
        "surface_wear": 1,
        "foxing_aging": 1,
    }


def test_pass1_manifest_generation_is_deterministic(tmp_path: Path) -> None:
    source = _write_coco_source(tmp_path / "deterministic.coco.json")

    first = build_pass1_manifest([source], requested_per_family=2)
    second = build_pass1_manifest([source], requested_per_family=2)

    first_dump = first.model_dump()
    second_dump = second.model_dump()
    first_dump.pop("created_at", None)
    second_dump.pop("created_at", None)

    assert first_dump == second_dump


def test_review_readiness_report_assigns_family_states(tmp_path: Path) -> None:
    source = _write_coco_source(tmp_path / "states.coco.json")
    manifest = build_pass1_manifest([source], requested_per_family=2)

    report = build_review_readiness_report(
        manifest,
        ready_families=["spine_defects", "surface_wear", "foxing_aging"],
        hard_case_families=["surface_wear"],
    )

    states = {
        entry.family: entry.state
        for entry in report.ready_families + report.seed_families + report.blocked_families
    }
    assert states["spine_defects"] == "gold_ready"
    assert states["surface_wear"] == "family_hard_case"
    assert states["foxing_aging"] == "candidate_sparse"


def test_review_batch_validation_and_merge_prefers_completed_records(tmp_path: Path) -> None:
    fixture_path = (
        Path(__file__).resolve().parent / "fixtures" / "relabeling" / "sample_reviewed_spine_batch.json"
    )
    completed = FamilyReviewBatch.model_validate_json(fixture_path.read_text(encoding="utf-8"))
    validation = validate_review_batch(completed)
    assert validation.completed_records == 1
    assert validation.issues == []

    incomplete_payload = completed.model_dump()
    incomplete_payload["records"][0]["reviewer"] = None
    incomplete_payload["records"][0]["reviewed_at"] = None
    incomplete_payload["records"][0]["final_annotation"] = None
    incomplete = FamilyReviewBatch.model_validate(incomplete_payload)

    merged_batch, merge_report = merge_review_batches(
        [incomplete, completed],
        [tmp_path / "incomplete.json", tmp_path / "completed.json"],
    )

    assert len(merge_report.conflicts) == 0
    assert merged_batch.records[0].final_annotation is not None
    assert merged_batch.records[0].reviewer == "sample_reviewer"


def test_merge_reports_conflict_for_duplicate_completed_reviews(tmp_path: Path) -> None:
    fixture_path = (
        Path(__file__).resolve().parent / "fixtures" / "relabeling" / "sample_reviewed_spine_batch.json"
    )
    first = FamilyReviewBatch.model_validate_json(fixture_path.read_text(encoding="utf-8"))
    second_payload = first.model_dump()
    second_payload["records"][0]["final_annotation"]["notes_freeform"] = "different reviewer conclusion"
    second = FamilyReviewBatch.model_validate(second_payload)

    _, merge_report = merge_review_batches(
        [first, second],
        [tmp_path / "first.json", tmp_path / "second.json"],
    )

    assert len(merge_report.conflicts) == 1


def test_review_batch_fixture_round_trips() -> None:
    fixture_path = (
        Path(__file__).resolve().parent / "fixtures" / "relabeling" / "sample_reviewed_spine_batch.json"
    )
    batch = FamilyReviewBatch.model_validate_json(fixture_path.read_text(encoding="utf-8"))
    assert batch.family == "spine_defects"
    assert batch.records[0].final_annotation is not None
    assert batch.records[0].final_annotation.review_action == "corrected_bbox"


def test_sparse_seed_batches_apply_source_diversity_cap() -> None:
    inventory = {
        "inventory": [
            {
                "source_path": "memory://one",
                "source_name": "src_one.json",
                "schema_kind": "coco_annotations_json",
                "skipped_classes": {"restoration": 3, "staple_rust": 3},
            },
            {
                "source_path": "memory://two",
                "source_name": "src_two.json",
                "schema_kind": "coco_annotations_json",
                "skipped_classes": {"dirt": 2, "sun_damage": 2, "water_stain": 2},
            },
        ]
    }

    from app.relabeling import diagnostics as module

    original = module.load_raw_candidates_for_classes

    def fake_loader(source_path: Path, class_names: list[str]) -> list[dict]:
        class_name = class_names[0]
        base_name = Path(str(source_path)).name or "mem"
        return [
            {
                "source_name": base_name,
                "source_path": str(source_path),
                "schema_kind": "coco_annotations_json",
                "image_name": f"{base_name}_{class_name}_{idx}.jpg",
                "image_path": None,
                "class_name": class_name,
                "confidence": 1.0,
                "confidence_bucket": "high",
                "bbox_xyxy": [1.0, 2.0, 3.0, 4.0],
                "image_size": [600, 900],
                "metadata": {"annotation_id": idx},
            }
            for idx in range(20)
        ]

    module.load_raw_candidates_for_classes = fake_loader
    try:
        batches, summary = build_sparse_seed_batches(inventory, target_per_family=10, max_source_share=0.4)
    finally:
        module.load_raw_candidates_for_classes = original

    assert len(batches) == 2
    for family, data in summary.items():
        assert data["max_per_source"] == 4
        assert all(count <= 4 for count in data["source_distribution"].values())
