"""Tests for artifact store, crop service, and pipeline record persistence.

Covers:
  - LocalFsArtifactStore blob round-trips (put_blob / get_blob / blob_exists)
  - LocalFsArtifactStore record round-trips for each record type
  - list_records ordered by created_at
  - list_typed_records deserialization
  - get_typed_record typed deserialization
  - reconstruct_chain returns all six record types for a job
  - FamilyResult construction with refs to upstream records
  - Training export scenario: enumerate FamilyResults → get crop blobs
  - Replay scenario: load all records for a job, verify ref chain
  - CropService extract_and_persist round-trip
  - CropService extract_only geometry (matches context-ratio padding)
  - ArtifactStore put_record idempotency (overwrite is safe)
"""

from __future__ import annotations

import io
import json
import time
import uuid
from pathlib import Path

import pytest
from PIL import Image

from app.models.pipeline_records import (
    ArtifactRef,
    ChallengerRecord,
    DecisionRecord,
    DetectorRecord,
    FamilyResult,
    ScoutRecord,
    SeverityRecord,
    StageRecord,
)
from app.services.artifact_store import (
    LocalFsArtifactStore,
    get_artifact_store,
    set_artifact_store,
)
from app.services.crop_service import CropService, get_crop_service


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def store(tmp_path):
    """Isolated LocalFsArtifactStore backed by a temp directory."""
    s = LocalFsArtifactStore(str(tmp_path / "store"))
    set_artifact_store(s)
    yield s
    # Reset singleton so other tests are not affected
    set_artifact_store(None)  # type: ignore[arg-type]


@pytest.fixture()
def job_id():
    return f"job_{uuid.uuid4().hex[:8]}"


@pytest.fixture()
def small_image():
    """64×64 white PIL image for crop tests."""
    return Image.new("RGB", (64, 64), color=(255, 255, 255))


@pytest.fixture()
def medium_image():
    """256×256 RGB image with a colored region so crops are visually distinct."""
    img = Image.new("RGB", (256, 256), color=(200, 200, 200))
    # Paint a 40×40 red square at (100, 100) — simulates a defect region
    for x in range(100, 140):
        for y in range(100, 140):
            img.putpixel((x, y), (255, 0, 0))
    return img


# ---------------------------------------------------------------------------
# Blob round-trips
# ---------------------------------------------------------------------------


class TestBlobRoundTrips:
    def test_put_and_get_blob(self, store):
        data = b"\xff\xd8\xff" + b"\x00" * 100  # fake JPEG header
        ref = store.put_blob(data, content_type="image/jpeg")

        assert ref.artifact_id
        assert ref.size_bytes == len(data)
        assert ref.content_type == "image/jpeg"
        assert store.get_blob(ref.artifact_id) == data

    def test_explicit_artifact_id(self, store):
        aid = "test_blob_123"
        data = b"hello world"
        ref = store.put_blob(data, artifact_id=aid)

        assert ref.artifact_id == aid
        assert store.get_blob(aid) == data

    def test_blob_overwrite_is_idempotent(self, store):
        aid = "overwrite_me"
        store.put_blob(b"first", artifact_id=aid)
        store.put_blob(b"second", artifact_id=aid)
        assert store.get_blob(aid) == b"second"

    def test_get_missing_blob_raises_key_error(self, store):
        with pytest.raises(KeyError):
            store.get_blob("nonexistent_artifact_id")

    def test_blob_exists(self, store):
        assert not store.blob_exists("nope")
        ref = store.put_blob(b"data")
        assert store.blob_exists(ref.artifact_id)


# ---------------------------------------------------------------------------
# Stage record round-trips
# ---------------------------------------------------------------------------


class TestRecordRoundTrips:
    def _make_scout(self, job_id) -> ScoutRecord:
        return ScoutRecord(
            job_id=job_id,
            view="front_flat",
            image_artifact_id="img_abc",
            proposals=[{"bbox": [10, 20, 50, 60], "class": "crease_bend", "conf": 0.72}],
            proposal_count=1,
            model_version="yolov26m",
            inference_ms=120.5,
            img_width=800,
            img_height=1000,
        )

    def _make_detector(self, job_id, scout_id) -> DetectorRecord:
        return DetectorRecord(
            job_id=job_id,
            scout_record_id=scout_id,
            proposal_index=0,
            crop_artifact_id="crop_xyz",
            detected=True,
            refined_bbox=[12.0, 22.0, 48.0, 58.0],
            defect_class="crease_bend",
            confidence=0.85,
            quality_score=0.90,
            passed_gate=True,
            priority="high",
            lane="crease_bend",
            model_version="m2f_v8",
            inference_ms=85.0,
        )

    def test_scout_record_round_trip(self, store, job_id):
        rec = self._make_scout(job_id)
        store.put_record(rec)

        raw = store.get_record("scout", rec.id)
        assert raw is not None
        assert raw["record_type"] == "scout"
        assert raw["view"] == "front_flat"
        assert raw["proposal_count"] == 1

    def test_detector_record_round_trip(self, store, job_id):
        scout = self._make_scout(job_id)
        store.put_record(scout)

        det = self._make_detector(job_id, scout.id)
        store.put_record(det)

        raw = store.get_record("detector", det.id)
        assert raw is not None
        assert raw["detected"] is True
        assert raw["defect_class"] == "crease_bend"
        assert raw["scout_record_id"] == scout.id

    def test_challenger_record_round_trip(self, store, job_id):
        challenger = ChallengerRecord(
            job_id=job_id,
            detector_record_id="det_abc",
            challenger_type="vlm_verify",
            verdict="confirm",
            confidence_delta=0.1,
            severity_vote="moderate",
            description="Visible diagonal crease across cover",
            likely_defect=True,
            model_version="qwen2.5-vl-32b",
            latency_ms=1200.0,
            cost_usd=0.0018,
        )
        store.put_record(challenger)

        raw = store.get_record("challenger", challenger.id)
        assert raw["verdict"] == "confirm"
        assert raw["challenger_type"] == "vlm_verify"

    def test_severity_record_round_trip(self, store, job_id):
        sev = SeverityRecord(
            job_id=job_id,
            detector_record_id="det_abc",
            severity="moderate",
            method="vlm",
            area_pct=3.2,
            color_break=True,
            proximity_zones=["spine", "corner_br"],
        )
        store.put_record(sev)

        raw = store.get_record("severity", sev.id)
        assert raw["severity"] == "moderate"
        assert raw["color_break"] is True

    def test_family_result_round_trip(self, store, job_id):
        fr = FamilyResult(
            job_id=job_id,
            scout_record_id="scout_1",
            proposal_index=0,
            detector_record_id="det_1",
            challenger_record_ids=["ch_1", "ch_2"],
            severity_record_id="sev_1",
            crop_artifact_id="crop_1",
            defect_id="def_abc",
            defect_type="crease_bend",
            view="front_flat",
            final_severity="moderate",
            final_confidence=0.88,
            consensus_count=2,
            consensus_sources=["vlm_verify", "gemma_describe"],
            accepted=True,
            bbox=[10.0, 20.0, 50.0, 60.0],
            proximity_zones=["spine"],
        )
        store.put_record(fr)

        raw = store.get_record("family_result", fr.id)
        assert raw["defect_type"] == "crease_bend"
        assert raw["accepted"] is True
        assert raw["challenger_record_ids"] == ["ch_1", "ch_2"]

    def test_decision_record_round_trip(self, store, job_id):
        dec = DecisionRecord(
            job_id=job_id,
            family_result_ids=["fr_1", "fr_2"],
            current_grade="VG 4.0",
            potential_grade="FN 6.0",
            grade_confidence=0.82,
            pressing_recommendation="press",
            estimated_grade_improvement=2.0,
            policy_version="v2",
            model_versions={"stage1": "yolov26m", "stage2": "m2f_v8"},
            pipeline_ms=4200.0,
            views_processed=3,
        )
        store.put_record(dec)

        raw = store.get_record("decision", dec.id)
        assert raw["current_grade"] == "VG 4.0"
        assert raw["pressing_recommendation"] == "press"

    def test_get_missing_record_returns_none(self, store):
        result = store.get_record("scout", "nonexistent_id")
        assert result is None


# ---------------------------------------------------------------------------
# list_records / list_typed_records
# ---------------------------------------------------------------------------


class TestListRecords:
    def test_list_records_empty_when_no_records(self, store, job_id):
        records = store.list_records("scout", job_id)
        assert records == []

    def test_list_records_returns_all_for_job(self, store, job_id):
        other_job = "other_job_999"
        for i in range(3):
            store.put_record(ScoutRecord(
                job_id=job_id,
                view=f"view_{i}",
                proposals=[],
                proposal_count=0,
                model_version="test",
                inference_ms=10.0,
                img_width=100,
                img_height=100,
            ))
        # Record for a different job — must not appear
        store.put_record(ScoutRecord(
            job_id=other_job,
            view="front_flat",
            proposals=[],
            proposal_count=0,
            model_version="test",
            inference_ms=5.0,
            img_width=100,
            img_height=100,
        ))

        records = store.list_records("scout", job_id)
        assert len(records) == 3
        assert all(r["job_id"] == job_id for r in records)

    def test_list_records_ordered_by_created_at(self, store, job_id):
        # Insert records with artificially ordered created_at strings
        from app.models.pipeline_records import _now_iso
        import time as _time

        ids = []
        for _ in range(3):
            rec = ScoutRecord(
                job_id=job_id,
                view="front_flat",
                proposals=[],
                proposal_count=0,
                model_version="test",
                inference_ms=0.0,
                img_width=100,
                img_height=100,
            )
            store.put_record(rec)
            ids.append(rec.id)
            _time.sleep(0.01)  # ensure distinct created_at

        records = store.list_records("scout", job_id)
        returned_ids = [r["id"] for r in records]
        assert returned_ids == ids, "Records should be sorted by created_at ascending"

    def test_list_typed_records_deserializes_correctly(self, store, job_id):
        fr = FamilyResult(
            job_id=job_id,
            scout_record_id="s1",
            proposal_index=0,
            detector_record_id="d1",
            severity_record_id="sev1",
            crop_artifact_id="crop1",
            defect_id="def1",
            defect_type="stain",
            view="back_flat",
            final_severity="minor",
            final_confidence=0.75,
            accepted=True,
            bbox=[5.0, 10.0, 30.0, 25.0],
        )
        store.put_record(fr)

        results = store.list_typed_records(FamilyResult, job_id)
        assert len(results) == 1
        typed = results[0]
        assert isinstance(typed, FamilyResult)
        assert typed.defect_type == "stain"
        assert typed.final_confidence == pytest.approx(0.75)

    def test_get_typed_record_deserializes_correctly(self, store, job_id):
        scout = ScoutRecord(
            job_id=job_id,
            view="front_angled",
            proposals=[{"bbox": [0, 0, 10, 10], "class": "stain", "conf": 0.5}],
            proposal_count=1,
            model_version="yolov26m",
            inference_ms=90.0,
            img_width=640,
            img_height=800,
        )
        store.put_record(scout)

        retrieved = store.get_typed_record(ScoutRecord, scout.id)
        assert retrieved is not None
        assert isinstance(retrieved, ScoutRecord)
        assert retrieved.view == "front_angled"
        assert retrieved.proposal_count == 1


# ---------------------------------------------------------------------------
# reconstruct_chain
# ---------------------------------------------------------------------------


class TestReconstructChain:
    def _populate_job(self, store, job_id):
        """Write one record of each type for the given job."""
        scout = ScoutRecord(
            job_id=job_id,
            view="front_flat",
            proposals=[{"bbox": [10, 20, 50, 60]}],
            proposal_count=1,
            model_version="yolov26m",
            inference_ms=100.0,
            img_width=800,
            img_height=1000,
        )
        store.put_record(scout)

        detector = DetectorRecord(
            job_id=job_id,
            scout_record_id=scout.id,
            proposal_index=0,
            detected=True,
            defect_class="crease_bend",
            confidence=0.8,
            quality_score=0.85,
            passed_gate=True,
        )
        store.put_record(detector)

        challenger = ChallengerRecord(
            job_id=job_id,
            detector_record_id=detector.id,
            challenger_type="vlm_verify",
            verdict="confirm",
        )
        store.put_record(challenger)

        severity = SeverityRecord(
            job_id=job_id,
            detector_record_id=detector.id,
            severity="minor",
            method="heuristic",
        )
        store.put_record(severity)

        family = FamilyResult(
            job_id=job_id,
            scout_record_id=scout.id,
            proposal_index=0,
            detector_record_id=detector.id,
            challenger_record_ids=[challenger.id],
            severity_record_id=severity.id,
            crop_artifact_id="crop_abc",
            defect_id="def_1",
            defect_type="crease_bend",
            view="front_flat",
            final_severity="minor",
            final_confidence=0.80,
            accepted=True,
            bbox=[10.0, 20.0, 50.0, 60.0],
        )
        store.put_record(family)

        decision = DecisionRecord(
            job_id=job_id,
            family_result_ids=[family.id],
            current_grade="VG 4.0",
            potential_grade="FN 6.0",
            grade_confidence=0.80,
            pressing_recommendation="press",
        )
        store.put_record(decision)

        return scout, detector, challenger, severity, family, decision

    def test_reconstruct_chain_all_types_present(self, store, job_id):
        self._populate_job(store, job_id)

        chain = store.reconstruct_chain(job_id)

        assert len(chain["scout"]) == 1
        assert len(chain["detector"]) == 1
        assert len(chain["challenger"]) == 1
        assert len(chain["severity"]) == 1
        assert len(chain["family_result"]) == 1
        assert len(chain["decision"]) == 1

    def test_reconstruct_chain_ref_integrity(self, store, job_id):
        scout, detector, challenger, severity, family, decision = self._populate_job(store, job_id)

        chain = store.reconstruct_chain(job_id)

        scout_raw = chain["scout"][0]
        det_raw = chain["detector"][0]
        ch_raw = chain["challenger"][0]
        sev_raw = chain["severity"][0]
        fr_raw = chain["family_result"][0]
        dec_raw = chain["decision"][0]

        # Verify the reference chain
        assert det_raw["scout_record_id"] == scout_raw["id"]
        assert ch_raw["detector_record_id"] == det_raw["id"]
        assert sev_raw["detector_record_id"] == det_raw["id"]
        assert fr_raw["scout_record_id"] == scout_raw["id"]
        assert fr_raw["detector_record_id"] == det_raw["id"]
        assert challenger.id in fr_raw["challenger_record_ids"]
        assert fr_raw["severity_record_id"] == sev_raw["id"]
        assert family.id in dec_raw["family_result_ids"]

    def test_reconstruct_chain_empty_job_returns_empty_lists(self, store, job_id):
        chain = store.reconstruct_chain("nonexistent_job_id")
        assert all(v == [] for v in chain.values())


# ---------------------------------------------------------------------------
# Training export scenario
# ---------------------------------------------------------------------------


class TestTrainingExport:
    def test_crop_blob_retrievable_via_family_result(self, store, job_id, medium_image):
        """Training export: FamilyResult.crop_artifact_id → get_blob() → valid JPEG."""
        # Store a real crop image
        buf = io.BytesIO()
        crop_region = medium_image.crop((90, 90, 150, 150))
        crop_region.save(buf, format="JPEG", quality=90)
        crop_bytes = buf.getvalue()
        ref = store.put_blob(crop_bytes, content_type="image/jpeg")

        # Store a FamilyResult referencing the crop
        fr = FamilyResult(
            job_id=job_id,
            scout_record_id="scout_1",
            proposal_index=0,
            detector_record_id="det_1",
            severity_record_id="sev_1",
            crop_artifact_id=ref.artifact_id,
            defect_id="def_export",
            defect_type="stain",
            view="front_flat",
            final_severity="minor",
            final_confidence=0.70,
            accepted=True,
            bbox=[90.0, 90.0, 60.0, 60.0],
        )
        store.put_record(fr)

        # Training export loop
        families = store.list_typed_records(FamilyResult, job_id)
        accepted = [f for f in families if f.accepted]
        assert len(accepted) == 1

        retrieved_bytes = store.get_blob(accepted[0].crop_artifact_id)
        img = Image.open(io.BytesIO(retrieved_bytes))
        assert img.size[0] > 0
        assert img.size[1] > 0

        label = {
            "class": accepted[0].defect_type,
            "bbox": accepted[0].bbox,
            "severity": accepted[0].final_severity,
        }
        assert label["class"] == "stain"
        assert label["severity"] == "minor"

    def test_rejected_family_results_excluded_from_export(self, store, job_id):
        """Rejected FamilyResults (accepted=False) must be skippable."""
        for accepted_flag in [True, False, True]:
            fr = FamilyResult(
                job_id=job_id,
                scout_record_id="s1",
                proposal_index=0,
                detector_record_id="d1",
                severity_record_id="sev1",
                crop_artifact_id="crop1",
                defect_id="def",
                defect_type="foxing",
                view="front_flat",
                final_severity="negligible",
                final_confidence=0.5,
                accepted=accepted_flag,
                bbox=[1.0, 2.0, 10.0, 10.0],
            )
            store.put_record(fr)

        families = store.list_typed_records(FamilyResult, job_id)
        accepted = [f for f in families if f.accepted and not f.is_duplicate]
        assert len(accepted) == 2

    def test_duplicate_family_results_excluded_from_export(self, store, job_id):
        """Duplicate FamilyResults (is_duplicate=True) must be skippable."""
        for is_dup in [False, True]:
            fr = FamilyResult(
                job_id=job_id,
                scout_record_id="s1",
                proposal_index=0,
                detector_record_id="d1",
                severity_record_id="sev1",
                crop_artifact_id="crop1",
                defect_id="def",
                defect_type="corner_wear",
                view="front_flat",
                final_severity="minor",
                final_confidence=0.6,
                accepted=True,
                is_duplicate=is_dup,
                bbox=[1.0, 2.0, 10.0, 10.0],
            )
            store.put_record(fr)

        families = store.list_typed_records(FamilyResult, job_id)
        export = [f for f in families if f.accepted and not f.is_duplicate]
        assert len(export) == 1


# ---------------------------------------------------------------------------
# CropService
# ---------------------------------------------------------------------------


class TestCropService:
    def test_extract_and_persist_round_trip(self, store, medium_image):
        svc = CropService(store=store)
        bbox = [90, 90, 50, 50]  # [x, y, w, h]

        crop, ref = svc.extract_and_persist(medium_image, bbox)

        assert isinstance(crop, Image.Image)
        assert ref.artifact_id
        assert ref.size_bytes > 0

        # Blob must be a valid JPEG
        blob = store.get_blob(ref.artifact_id)
        recovered = Image.open(io.BytesIO(blob))
        assert recovered.size[0] > 0

    def test_extract_only_no_persistence(self, store, medium_image):
        svc = CropService(store=store)
        initial_blobs = list((Path(store.base_dir) / "blobs").iterdir())

        bbox = [90, 90, 50, 50]
        crop, adj_bbox = svc.extract_only(medium_image, bbox)

        after_blobs = list((Path(store.base_dir) / "blobs").iterdir())
        assert len(after_blobs) == len(initial_blobs), "extract_only must not persist"
        assert isinstance(crop, Image.Image)
        # adj_bbox should have origin shifted to crop-local coords
        assert len(adj_bbox) == 4

    def test_context_padding_applied(self, medium_image, store):
        """Crop must be larger than the raw bbox due to context padding."""
        svc = CropService(store=store)
        bbox = [90, 90, 40, 40]
        crop, _ = svc.extract_only(medium_image, bbox, context_ratio=0.3)

        # With 30% padding on each side: raw=40px, pad=12px → expected 40+24=64px (clamped)
        assert crop.size[0] >= 40
        assert crop.size[1] >= 40

    def test_crop_clamped_to_image_boundary(self, store):
        """Crop at image edge must not exceed image bounds."""
        img = Image.new("RGB", (100, 100), color=(128, 128, 128))
        svc = CropService(store=store)
        bbox = [90, 90, 20, 20]  # extends outside image

        crop, adj_bbox = svc.extract_only(img, bbox, context_ratio=0.3)

        # Crop dimensions must not exceed source image
        assert crop.size[0] <= img.size[0]
        assert crop.size[1] <= img.size[1]

    def test_adjusted_bbox_in_crop_local_coords(self, store):
        """adj_bbox origin should be relative to crop top-left, not full image."""
        img = Image.new("RGB", (200, 200), color=(0, 0, 0))
        svc = CropService(store=store)
        bbox = [80, 80, 40, 40]  # centre of image
        context_ratio = 0.3

        crop, adj_bbox = svc.extract_only(img, bbox, context_ratio=context_ratio)

        # adj_bbox x,y should be < original x,y (crop starts before bbox)
        orig_x, orig_y = bbox[0], bbox[1]
        adj_x, adj_y = adj_bbox[0], adj_bbox[1]
        # The crop starts at x1 = x - pad, so adj_x = x - x1 = pad > 0
        assert adj_x >= 0
        assert adj_y >= 0
        # Size must be preserved
        assert adj_bbox[2] == bbox[2]
        assert adj_bbox[3] == bbox[3]

    def test_persist_existing(self, store, medium_image):
        svc = CropService(store=store)
        crop = medium_image.crop((50, 50, 100, 100))
        ref = svc.persist_existing(crop)

        assert ref.artifact_id
        blob = store.get_blob(ref.artifact_id)
        assert len(blob) > 0

    def test_min_crop_size_enforced(self, store):
        """Crops smaller than MIN_CROP_PX must be padded up."""
        img = Image.new("RGB", (200, 200), color=(0, 128, 255))
        svc = CropService(store=store)
        # Tiny bbox — 4×4 px
        bbox = [100, 100, 4, 4]

        crop, _ = svc.extract_only(img, bbox, min_crop_px=64)

        assert crop.size[0] >= 64
        assert crop.size[1] >= 64


# ---------------------------------------------------------------------------
# ArtifactRef Pydantic model
# ---------------------------------------------------------------------------


class TestArtifactRef:
    def test_artifact_ref_validates(self):
        ref = ArtifactRef(artifact_id="abc123", uri="blobs/abc123", size_bytes=500)
        assert ref.content_type == "image/jpeg"  # default

    def test_artifact_ref_rejects_negative_size(self):
        with pytest.raises(Exception):
            ArtifactRef(artifact_id="x", uri="blobs/x", size_bytes=-1)


# ---------------------------------------------------------------------------
# StageRecord base
# ---------------------------------------------------------------------------


class TestStageRecordBase:
    def test_id_auto_generated(self, job_id):
        rec = ScoutRecord(
            job_id=job_id,
            view="front_flat",
            proposals=[],
            proposal_count=0,
            model_version="test",
            inference_ms=0.0,
            img_width=100,
            img_height=100,
        )
        assert rec.id.startswith("rec_")
        assert len(rec.id) > 4

    def test_created_at_is_iso_string(self, job_id):
        rec = ScoutRecord(
            job_id=job_id,
            view="front_flat",
            proposals=[],
            proposal_count=0,
            model_version="test",
            inference_ms=0.0,
            img_width=100,
            img_height=100,
        )
        from datetime import datetime
        # Should parse as a valid ISO datetime
        dt = datetime.fromisoformat(rec.created_at)
        assert dt.year >= 2024

    def test_model_dump_json_round_trips(self, job_id):
        rec = DetectorRecord(
            job_id=job_id,
            scout_record_id="s1",
            proposal_index=2,
            detected=True,
            defect_class="stain",
            confidence=0.65,
            quality_score=0.7,
            passed_gate=True,
        )
        json_str = rec.model_dump_json()
        data = json.loads(json_str)
        reconstructed = DetectorRecord.model_validate(data)
        assert reconstructed.id == rec.id
        assert reconstructed.defect_class == "stain"
