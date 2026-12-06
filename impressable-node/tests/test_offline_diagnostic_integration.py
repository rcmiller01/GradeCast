"""Synthetic integration checks for opt-in diagnostics on the deployed overlay."""

from __future__ import annotations

import ast
import inspect
import json
import textwrap

import pytest
from PIL import Image

from app.harness.lanes import FamilyLaneRuntime
from app.models.premium import ViewSlot
from app.services import harness_pipeline as harness_module


def _synthetic_service(monkeypatch):
    service = object.__new__(harness_module.HarnessPipelineService)

    class Detector:
        async def detect(self, image, slot):
            return [{
                "detection_id": "synthetic-proposal",
                "class_name": "water_damage",
                "bbox": [10.0, 20.0, 30.0, 40.0],
                "confidence": 0.8,
                "source": "rfdetr",
                "view": slot.value,
            }]

    service._proposal_detectors = {"rfdetr"}
    service._proposal_health_by_view = {}
    service._rfdetr_detectors = [Detector()]
    monkeypatch.setattr(service, "_uses_yolo_fallback", lambda: False)
    monkeypatch.setattr(service, "_passes_proposal_threshold", lambda row: True)
    monkeypatch.setattr(service, "_apply_proposal_sanity_filter", lambda rows, *_: rows)
    monkeypatch.setattr(service, "_dedupe_detections", lambda rows, **_: rows)
    monkeypatch.setattr(service, "_apply_structural_geometry_snaps", lambda rows, *_: rows)
    monkeypatch.setattr(service, "_refresh_detection_crops", lambda *_: None)
    return service


@pytest.mark.asyncio
async def test_off_diagnostics_do_not_build_rows_or_annotate_candidates(monkeypatch):
    monkeypatch.delenv("PREMIUM_PROPOSAL_STAGE_LEDGER_JSONL", raising=False)
    monkeypatch.delenv("PREMIUM_CANDIDATE_PROGRESS_JSONL", raising=False)
    service = _synthetic_service(monkeypatch)

    def unexpected(*args, **kwargs):
        raise AssertionError("disabled diagnostics must not construct rows")

    monkeypatch.setattr(harness_module, "build_stage_ledger_rows", unexpected)
    monkeypatch.setattr(harness_module, "annotate_diagnostic_candidates", unexpected)
    selected, warnings = await service._detect_view(
        Image.new("RGB", (100, 150)), ViewSlot.FRONT_FLAT
    )
    assert warnings == []
    assert len(selected) == 1
    assert not any(key.startswith("diagnostic_") for key in selected[0])


@pytest.mark.asyncio
async def test_on_diagnostics_preserve_proposal_and_record_post_cap_stages(tmp_path, monkeypatch):
    destination = tmp_path / "synthetic-ledger.jsonl"
    monkeypatch.setenv("PREMIUM_PROPOSAL_STAGE_LEDGER_JSONL", str(destination))
    monkeypatch.delenv("PREMIUM_CANDIDATE_PROGRESS_JSONL", raising=False)
    service = _synthetic_service(monkeypatch)
    selected, warnings = await service._detect_view(
        Image.new("RGB", (100, 150)), ViewSlot.FRONT_FLAT
    )
    assert warnings == []
    assert len(selected) == 1
    assert selected[0]["class_name"] == "water_damage"
    assert selected[0]["confidence"] == 0.8
    rows = [json.loads(line) for line in destination.read_text().splitlines()]
    raw = next(row for row in rows if row["event"] == "raw_proposal_lineage")
    assert raw["stage_dispositions"]["cover_footprint"] == "kept"
    assert raw["stage_dispositions"]["detector_cap"] == "kept"


def test_lane_row_construction_is_guarded_not_just_disk_write():
    method = ast.parse(textwrap.dedent(inspect.getsource(FamilyLaneRuntime.analyze_view)))
    guarded_calls = []
    all_calls = []
    for node in ast.walk(method):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "build_candidate_disposition_rows":
                all_calls.append(node)
        if isinstance(node, ast.If) and ast.unparse(node.test) == "diagnostics_enabled()":
            guarded_calls.extend(
                child for child in ast.walk(node)
                if isinstance(child, ast.Call)
                and isinstance(child.func, ast.Name)
                and child.func.id == "build_candidate_disposition_rows"
            )
    assert len(all_calls) == len(guarded_calls) == 1


def test_pruned_vlm_rejects_are_not_misattributed_to_the_review_cap():
    method = ast.parse(textwrap.dedent(inspect.getsource(
        harness_module.HarnessPipelineService._run_pipeline_inner
    )))
    calls = [
        node for node in ast.walk(method)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        and node.func.id == "build_candidate_selection_rows"
    ]
    assert len(calls) == 1
    pool = next(keyword.value for keyword in calls[0].keywords if keyword.arg == "review_pool")
    assert isinstance(pool, ast.Name)
    assert pool.id == "review_pool_for_selection"
