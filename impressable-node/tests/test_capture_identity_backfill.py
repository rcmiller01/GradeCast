"""Identity backfill is bounded to saved results and the current front cover."""

import hashlib
import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.db_models import CaptureAsset, CaptureJob, CaptureSubmission
from app.models.premium import CoverIdentityEvidence, PremiumGradeResult
from app.services.capture_identity_backfill import backfill_capture_identities
from app.services.capture_identity_projection import identity_snapshot_from_components
from app.services.capture_object_store import LocalCaptureObjectStore


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'backfill.sqlite'}")
    for model in (CaptureSubmission, CaptureJob, CaptureAsset):
        model.__table__.create(engine)
    with sessionmaker(bind=engine)() as session:
        yield session


def put(store, key, content, content_type):
    digest = hashlib.sha256(content).hexdigest()
    handle, path = store.staging_file()
    with handle:
        handle.write(content)
    store.put_immutable(path, key, digest, len(content), content_type)
    path.unlink()


def seed(db, store, submission_id="submission-1"):
    submission = CaptureSubmission(
        id=submission_id,
        user_id="owner",
        client_submission_id="client-1",
        state="audit_ready",
        created_at=datetime.now(timezone.utc),
    )
    result = PremiumGradeResult(
        comic_id="capture-id",
        current_grade="8.5",
        potential_grade="9.0",
        grade_confidence=.9,
    ).model_dump_json().encode()
    put(store, "result.json", result, "application/json")
    put(store, "front.jpg", b"synthetic-front", "image/jpeg")
    put(store, "back.jpg", b"must-not-be-read", "image/jpeg")
    db.add(submission)
    db.add(CaptureJob(
        id="job-1",
        user_id="owner",
        submission_id=submission.id,
        state="complete",
        manifest_object_key="manifest.json",
        result_object_key="result.json",
        created_at=datetime.now(timezone.utc),
    ))
    for slot, key in (("front_flat", "front.jpg"), ("back_flat", "back.jpg")):
        db.add(CaptureAsset(
            id=f"asset-{slot}",
            submission_id=submission.id,
            user_id="owner",
            slot=slot,
            revision=1,
            client_asset_id=f"client-{slot}",
            object_key=key,
            sha256="0" * 64,
            byte_size=1,
            mime_type="image/jpeg",
            raw_width=900,
            raw_height=1200,
        ))
    db.commit()
    return submission


@pytest.mark.asyncio
async def test_backfill_ocr_reads_front_only_and_never_runs_grading(db, tmp_path, monkeypatch):
    store = LocalCaptureObjectStore(tmp_path / "objects")
    submission = seed(db, store)
    reads = []
    original_read = store.read
    store.read = lambda key: (reads.append(key), original_read(key))[1]

    async def ocr(_path, provider=None):
        return CoverIdentityEvidence(series_title="Batman", issue_number="1", publisher="DC")

    class IdentityOnlyPipeline:
        def _apply_cover_identity_evidence(self, session, evidence, replace_existing):
            assert replace_existing is False
            session["identity"] = {
                "series_name": evidence.series_title,
                "issue_number": evidence.issue_number,
                "publisher": evidence.publisher,
                "source": "cover_ocr",
            }

        async def _maybe_confirm_identity_with_gcd(self, session):
            session["identity"]["verification_state"] = "gcd_confirmed"
            session["identity"]["gcd_issue_id"] = 42

    monkeypatch.setattr(
        "app.services.capture_identity_backfill.extract_cover_identity",
        ocr,
    )
    summary = await backfill_capture_identities(
        db,
        store,
        user_id="owner",
        apply=True,
        run_ocr=True,
        pipeline=IdentityOnlyPipeline(),
    )

    db.refresh(submission)
    assert summary == {
        "scanned": 1,
        "already_identified": 0,
        "result_projected": 0,
        "ocr_attempted": 1,
        "ocr_identified": 1,
        "unidentified": 0,
        "missing_result": 0,
        "missing_front": 0,
        "errors": [],
        "applied": True,
        "detector_runs": 0,
        "grade_runs": 0,
    }
    assert reads == ["result.json", "front.jpg"]
    assert submission.identity_snapshot["identity"]["series_name"] == "Batman"
    assert submission.identity_snapshot["identity"]["gcd_issue_id"] == 42


@pytest.mark.asyncio
async def test_backfill_dry_run_never_calls_ocr(db, tmp_path, monkeypatch):
    store = LocalCaptureObjectStore(tmp_path / "objects")
    seed(db, store)
    called = False

    async def ocr(*_args, **_kwargs):
        nonlocal called
        called = True

    monkeypatch.setattr("app.services.capture_identity_backfill.extract_cover_identity", ocr)
    summary = await backfill_capture_identities(
        db, store, user_id="owner", apply=False, run_ocr=False,
    )
    assert summary["scanned"] == 1
    assert not called
    with pytest.raises(ValueError, match="requires --apply"):
        await backfill_capture_identities(
            db, store, user_id="owner", apply=False, run_ocr=True,
        )


@pytest.mark.asyncio
async def test_failed_capture_without_result_can_be_named_from_front_only(db, tmp_path, monkeypatch):
    store = LocalCaptureObjectStore(tmp_path / "objects")
    submission = seed(db, store)
    submission.state = "failed"
    job = db.query(CaptureJob).one()
    job.state = "failed"
    job.result_object_key = None
    db.commit()

    async def ocr(_path, provider=None):
        return CoverIdentityEvidence(series_title="Amazing Fantasy", issue_number="15")

    class IdentityOnlyPipeline:
        def _apply_cover_identity_evidence(self, session, evidence, replace_existing):
            session["identity"] = {
                "series_name": evidence.series_title,
                "issue_number": evidence.issue_number,
                "source": "cover_ocr",
            }

        async def _maybe_confirm_identity_with_gcd(self, session):
            return None

    monkeypatch.setattr("app.services.capture_identity_backfill.extract_cover_identity", ocr)
    summary = await backfill_capture_identities(
        db,
        store,
        user_id="owner",
        apply=True,
        run_ocr=True,
        pipeline=IdentityOnlyPipeline(),
    )
    db.refresh(submission)
    assert summary["missing_result"] == 1
    assert summary["ocr_attempted"] == summary["ocr_identified"] == 1
    assert summary["detector_runs"] == summary["grade_runs"] == 0
    assert submission.identity_snapshot["identity"]["series_name"] == "Amazing Fantasy"


def test_apply_backfill_is_owner_scoped_idempotent_and_refuses_conflicts(db, tmp_path):
    store = LocalCaptureObjectStore(tmp_path / "objects")
    submission = seed(db, store, str(uuid4()))
    path = Path(__file__).resolve().parents[1] / "scripts/apply_capture_identity_backfill.py"
    spec = importlib.util.spec_from_file_location("apply_identity_backfill", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    snapshot = identity_snapshot_from_components(
        identity=module.ComicIssueIdentity(
            series_name="Cable",
            issue_number="9",
            source="gcd_confirmed",
            verification_state="gcd_confirmed",
            gcd_issue_id=54773,
        ),
        evidence=CoverIdentityEvidence(series_title="CAPTAIN AMERICA", issue_number="9"),
        source="local_identity_backfill",
    )
    payload = {
        "schema_version": "capture_identity_backfill_v1",
        "rows": [{"submission_id": submission.id, "identity_snapshot": snapshot}],
    }
    dry = module.apply_snapshots(db, user_id="owner", payload=payload, apply=False)
    assert dry["changed"] == 1 and submission.identity_snapshot is None
    applied = module.apply_snapshots(db, user_id="owner", payload=payload, apply=True)
    assert applied["changed"] == 1
    db.refresh(submission)
    assert submission.identity_snapshot["identity"]["series_name"] == "Cable"
    assert module.apply_snapshots(db, user_id="owner", payload=payload, apply=True)["skipped_identical"] == 1
    conflict = json.loads(json.dumps(payload))
    conflict["rows"][0]["identity_snapshot"]["identity"]["series_name"] = "Not Cable"
    with pytest.raises(ValueError, match="replace"):
        module.apply_snapshots(db, user_id="owner", payload=conflict, apply=True)
    with pytest.raises(ValueError, match="missing or foreign"):
        module.apply_snapshots(db, user_id="foreign", payload=payload, apply=True)
