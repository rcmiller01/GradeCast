import copy
import hashlib
import io
import json
from datetime import datetime, timedelta, timezone
from threading import Event, Thread

import pytest
from fastapi import HTTPException, UploadFile
from PIL import ExifTags, Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.capture import (
    CaptureEventBatch,
    CaptureEventInput,
    CaptureSubmissionCreate,
    ReplicationReceiptInput,
)
from app.models.db_models import (
    CaptureArtifact,
    CaptureAsset,
    CaptureEvent,
    CaptureJob,
    CaptureReplicationReceipt,
    CaptureSubmission,
    PremiumGradeRecord,
)
from app.models.premium import PremiumGradeResult
from app.services import capture_intake, job_store
from app.services.capture_object_store import LocalCaptureObjectStore
from app.services.capture_execution import (
    DURABLE_EXECUTION_PROTOCOL,
    claim_capture_execution,
    record_capture_result_ready,
    record_capture_terminal_failure,
)
from app.services.capture_result_ingester import (
    DurableResultReconcileCursor,
    ingest_capture_result,
    reconcile_durable_result_ready_jobs,
    requeue_queued_capture_jobs,
)


TABLES = (
    CaptureSubmission.__table__,
    CaptureAsset.__table__,
    CaptureJob.__table__,
    CaptureArtifact.__table__,
    CaptureEvent.__table__,
    CaptureReplicationReceipt.__table__,
    PremiumGradeRecord.__table__,
)


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'capture.db'}")
    for table in TABLES:
        table.create(engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("CAPTURE_MIN_FREE_BYTES", "0")
    return LocalCaptureObjectStore(tmp_path / "archive")


def jpeg_bytes(color=(120, 60, 30)) -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (900, 1200), color).save(output, format="JPEG", quality=90)
    return output.getvalue()


def upload(data: bytes) -> UploadFile:
    return UploadFile(filename="synthetic.jpg", file=io.BytesIO(data))


def create(db, client_id="client-submission-1", capture_plan="raw_premium_v2"):
    return capture_intake.create_submission(
        db,
        "user-1",
        CaptureSubmissionCreate(
            client_submission_id=client_id,
            capture_plan=capture_plan,
        ),
    )


def test_capture_api_acceptance_is_served_from_the_slot_plan_contract(db):
    """Every non-deprecated plan states whether this archive accepts it."""
    from app.core.slot_plans import list_slot_plans

    offered = [plan for plan in list_slot_plans(full=True) if not plan["deprecated"]]
    assert offered
    accepted = []
    rejected = []
    for index, plan in enumerate(offered):
        request = CaptureSubmissionCreate(
            client_submission_id=f"plan-contract-{index}",
            capture_plan=plan["name"],
        )
        if plan["capture_api_enabled"]:
            accepted.append(capture_intake.create_submission(db, "user-1", request))
        else:
            with pytest.raises(HTTPException) as error:
                capture_intake.create_submission(db, "user-1", request)
            assert error.value.status_code == 422
            assert error.value.detail["code"] == "capture_plan_not_accepted"
            rejected.append(plan["name"])

    assert [submission.capture_plan for submission in accepted] == [
        "five_view_acquisition_v1",
        "raw_premium_v2",
    ]
    assert set(rejected) == {"slab_v1", "web_import_v1", "audit_single_v1"}


@pytest.mark.asyncio
async def test_submission_and_assets_are_owner_scoped_idempotent_and_immutable(db, store):
    created = create(db)
    repeated = create(db)
    assert repeated.submission_id == created.submission_id

    first_bytes = jpeg_bytes()
    first = await capture_intake.archive_slot(
        db,
        store,
        "user-1",
        created.submission_id,
        "front_flat",
        "asset-client-1",
        upload(first_bytes),
        {"transport": "wifi"},
        datetime.now(timezone.utc),
    )
    duplicate = await capture_intake.archive_slot(
        db,
        store,
        "user-1",
        created.submission_id,
        "front_flat",
        "asset-client-1",
        upload(first_bytes),
        {"transport": "wifi"},
        None,
    )
    assert duplicate.asset_id == first.asset_id
    assert first.sha256 == hashlib.sha256(first_bytes).hexdigest()

    # Retrying bytes is idempotent only within the originally assigned view.
    with pytest.raises(HTTPException) as wrong_slot:
        await capture_intake.archive_slot(
            db, store, "user-1", created.submission_id, "back_flat", "asset-client-1",
            upload(first_bytes), {}, None,
        )
    assert wrong_slot.value.status_code == 409

    with pytest.raises(HTTPException) as conflict:
        await capture_intake.archive_slot(
            db,
            store,
            "user-1",
            created.submission_id,
            "front_flat",
            "asset-client-1",
            upload(jpeg_bytes((0, 0, 0))),
            {},
            None,
        )
    assert conflict.value.status_code == 409

    retake = await capture_intake.archive_slot(
        db,
        store,
        "user-1",
        created.submission_id,
        "front_flat",
        "asset-client-2",
        upload(jpeg_bytes((20, 30, 40))),
        {},
        None,
    )
    assert retake.revision == 2
    states = db.query(CaptureAsset.state).order_by(CaptureAsset.revision).all()
    assert states == [("superseded",), ("current",)]

    with pytest.raises(HTTPException) as hidden:
        capture_intake.get_submission(db, "other-user", created.submission_id)
    assert hidden.value.status_code == 404


@pytest.mark.asyncio
# ios_camera: the iPhone app's own camera (alpha plan M5.2).
@pytest.mark.parametrize("source", ["web_photo_library", "android_photo_library", "ios_photo_library", "ios_camera"])
async def test_supplied_photos_preserve_unknown_and_old_capture_times_and_queue_same_plan(
    db, store, monkeypatch, source,
):
    from app.core.slot_plans import plan_slot_ids

    created = create(db, capture_plan="five_view_acquisition_v1")
    selected = datetime(2026, 9, 12, 12, tzinfo=timezone.utc)
    old_capture = datetime(2020, 1, 2, 10, tzinfo=timezone.utc)
    raw = jpeg_bytes()  # Deliberately no EXIF, including no orientation.
    for index, slot in enumerate(plan_slot_ids(created.capture_plan)):
        metadata = {"capture_source": source, "private_client_note": "not public"}
        if source == "android_photo_library":
            metadata["selected_at_ms"] = int(selected.timestamp() * 1000)
        else:
            metadata["selected_at"] = selected.isoformat()
        receipt = await capture_intake.archive_slot(
            db, store, "user-1", created.submission_id, slot, f"supplied-{index}",
            upload(raw), metadata, old_capture if index else None,
        )
        assert receipt.sha256 == hashlib.sha256(raw).hexdigest()
        asset = db.get(CaptureAsset, receipt.asset_id)
        assert store.read(asset.object_key) == raw

    db.expire_all()
    view = capture_intake.get_submission(db, "user-1", created.submission_id)
    front = next(asset for asset in view.assets if asset.slot == "front_flat")
    assert front.captured_at is None
    for asset in view.assets:
        assert asset.capture_source == source
        assert asset.selected_at == selected
        assert asset.exif_orientation is None
        assert asset.uploaded_at == asset.archived_at
        if asset.slot != "front_flat":
            assert asset.captured_at.replace(tzinfo=timezone.utc) == old_capture
        assert "private_client_note" not in asset.model_dump_json()
    assert db.get(CaptureSubmission, created.submission_id).dataset_use_allowed is False

    queued = []
    monkeypatch.setattr(job_store, "dispatch_capture_job", lambda *args: (
        queued.append(args), job_store.CaptureDispatchReceipt("enqueued", "1-0")
    )[1])
    completed = capture_intake.complete_submission(db, store, "user-1", created.submission_id)
    repeated = capture_intake.complete_submission(db, store, "user-1", created.submission_id)
    assert completed.job_id == repeated.job_id
    assert len(queued) == 1
    assert db.query(CaptureJob).filter_by(submission_id=created.submission_id).count() == 1


@pytest.mark.parametrize("metadata", [
    {}, {"capture_source": {"untrusted": "value"}},
    {"capture_source": "authenticated_live", "selected_at": "invalid"},
    {"selected_at": "2026-09-12T12:00:00"},
    {"selected_at_ms": 10 ** 100}, {"selected_at_ms": True},
])
def test_legacy_or_malformed_provenance_stays_unknown(metadata):
    asset = CaptureAsset(capture_metadata=metadata, captured_at=None,
                         uploaded_at=datetime(2026, 9, 12, tzinfo=timezone.utc))
    result = capture_intake.asset_provenance(asset)
    assert result["capture_source"] == "unknown"
    assert result["captured_at"] is None
    assert result["selected_at"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("original,offset,expected", [
    ("2020:01:02 10:00:00", "-05:00", datetime(2020, 1, 2, 15, tzinfo=timezone.utc)),
    ("2020:01:02 10:00:00", None, None),
    ("2020:01:02 10:00:00", "not a zone", None),
    ("2020:99:99 10:00:00", "+00:00", None),
])
async def test_web_capture_time_reads_only_explicit_offset_exif_without_rewriting(
    db, store, original, offset, expected,
):
    exif = Image.Exif()
    fields = {36867: original}
    if offset is not None:
        fields[36881] = offset
    exif[ExifTags.IFD.Exif] = fields
    buffer = io.BytesIO()
    Image.new("RGB", (900, 1200)).save(buffer, format="JPEG", exif=exif)
    raw = buffer.getvalue()
    created = create(db)
    receipt = await capture_intake.archive_slot(
        db, store, "user-1", created.submission_id, "front_flat", "exif-photo",
        upload(raw), {"capture_source": "web_photo_library"}, None,
    )
    asset = db.get(CaptureAsset, receipt.asset_id)
    assert store.read(asset.object_key) == raw
    observed = asset.captured_at.replace(tzinfo=timezone.utc) if asset.captured_at else None
    assert observed == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["android_photo_library", "web_photo_library", "ios_photo_library", "ios_camera"])
async def test_supplied_photo_multipart_and_account_readback_contract(db, store, monkeypatch, source):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from app.api import routes_capture
    from app.core.slot_plans import plan_slot_ids

    app = FastAPI()
    app.include_router(routes_capture.router)
    owner = {"user_id": "user-1"}
    app.dependency_overrides[routes_capture.get_current_user] = lambda: owner
    app.dependency_overrides[routes_capture.get_db] = lambda: db
    app.dependency_overrides[routes_capture.capture_store] = lambda: store
    monkeypatch.setattr(routes_capture.limiter, "enabled", False)
    queued = []
    monkeypatch.setattr(job_store, "dispatch_capture_job", lambda *args: (
        queued.append(args), job_store.CaptureDispatchReceipt("enqueued", "1-0")
    )[1])
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post("/capture-submissions", json={
            "client_submission_id": "photo-http", "capture_plan": "five_view_acquisition_v1",
        })
        assert created.status_code == 201
        sid = created.json()["submission_id"]
        for index, slot in enumerate(plan_slot_ids("five_view_acquisition_v1")):
            form = {"client_asset_id": f"http-{index}", "metadata_json": json.dumps({
                "capture_source": source, "selected_at": "2026-09-12T12:00:00Z",
            })}
            if index:
                form["captured_at"] = "2020-01-02T10:00:00-05:00"
            response = await client.put(f"/capture-submissions/{sid}/slots/{slot}", data=form,
                                        files={"file": ("existing.jpg", jpeg_bytes(), "image/jpeg")})
            assert response.status_code == 200, response.text
            assert response.json()["sha256"] == hashlib.sha256(jpeg_bytes()).hexdigest()
        read = await client.get(f"/capture-submissions/{sid}")
        assert read.status_code == 200
        assert "no-store" in read.headers["cache-control"]
        assert len(read.json()["assets"]) == 5
        for asset in read.json()["assets"]:
            assert asset["capture_source"] == source
            assert asset["selected_at"] == "2026-09-12T12:00:00Z"
            assert asset["uploaded_at"] == asset["archived_at"]
            assert (asset["captured_at"] is None) == (asset["slot"] == "front_flat")
        complete = await client.post(f"/capture-submissions/{sid}/complete")
        retry = await client.post(f"/capture-submissions/{sid}/complete")
        assert complete.status_code == retry.status_code == 200
        assert complete.json()["job_id"] == retry.json()["job_id"]
        assert len(queued) == 1
        owner = {"user_id": "other-user"}
        hidden = await client.get(f"/capture-submissions/{sid}")
        assert hidden.status_code == 404


@pytest.mark.asyncio
async def test_complete_requires_front_and_back_then_enqueues_durable_manifest(
    db,
    store,
    monkeypatch,
):
    created = create(db)
    await capture_intake.archive_slot(
        db, store, "user-1", created.submission_id, "front_flat", "a1",
        upload(jpeg_bytes()), {}, None,
    )
    with pytest.raises(HTTPException) as missing:
        capture_intake.complete_submission(db, store, "user-1", created.submission_id)
    assert missing.value.status_code == 422

    await capture_intake.archive_slot(
        db, store, "user-1", created.submission_id, "back_flat", "a2",
        upload(jpeg_bytes((5, 10, 15))), {}, None,
    )
    enqueued = []
    monkeypatch.setattr(
        job_store,
        "dispatch_capture_job",
        lambda *args: (enqueued.append(args), job_store.CaptureDispatchReceipt("enqueued", "1-0"))[1],
    )
    completed = capture_intake.complete_submission(
        db, store, "user-1", created.submission_id
    )
    assert completed.state == "queued"
    assert len(enqueued) == 1
    job = db.query(CaptureJob).one()
    manifest = store.read(job.manifest_object_key)
    assert hashlib.sha256(manifest).hexdigest() == completed.manifest_sha256
    # The worker keeps its attempt records in the manifest's folder (#172), one folder per job.
    from app.services import capture_attempt_record
    assert capture_attempt_record.job_folder(job.manifest_object_key, job.id) is not None

    repeated = capture_intake.complete_submission(
        db, store, "user-1", created.submission_id
    )
    assert repeated.job_id == completed.job_id
    assert len(enqueued) == 1


@pytest.mark.asyncio
async def test_acquisition_plan_completion_requires_all_five_served_slots(
    db,
    store,
    monkeypatch,
):
    """The durable handoff uses plan requiredness, not a universal slot list."""
    created = create(
        db,
        client_id="five-view-acquisition",
        capture_plan="five_view_acquisition_v1",
    )
    for index, slot in enumerate((
        "front_flat",
        "front_angled",
        "back_flat",
        "back_angled",
    )):
        await capture_intake.archive_slot(
            db,
            store,
            "user-1",
            created.submission_id,
            slot,
            f"five-view-{slot}",
            upload(jpeg_bytes((10 + index, 20, 30))),
            {},
            None,
        )

    with pytest.raises(HTTPException) as missing:
        capture_intake.complete_submission(
            db, store, "user-1", created.submission_id
        )
    assert missing.value.status_code == 422
    assert missing.value.detail == {"missing_required_slots": ["centerfold"]}

    await capture_intake.archive_slot(
        db,
        store,
        "user-1",
        created.submission_id,
        "centerfold",
        "five-view-centerfold",
        upload(jpeg_bytes((20, 30, 40))),
        {},
        None,
    )
    monkeypatch.setattr(
        job_store,
        "dispatch_capture_job",
        lambda *_args: job_store.CaptureDispatchReceipt("enqueued", "five-1"),
    )
    completed = capture_intake.complete_submission(
        db, store, "user-1", created.submission_id
    )
    assert completed.state == "queued"


@pytest.mark.asyncio
async def test_archive_rejects_malformed_oversized_and_low_disk_inputs(
    db, store, monkeypatch
):
    created = create(db)
    with pytest.raises(HTTPException) as malformed:
        await capture_intake.archive_slot(
            db,
            store,
            "user-1",
            created.submission_id,
            "front_flat",
            "malformed",
            upload(b"\xff\xd8\xffnot-a-jpeg"),
            {},
            None,
        )
    assert malformed.value.status_code == 422

    monkeypatch.setenv("CAPTURE_MAX_JPEG_BYTES", "10")
    with pytest.raises(HTTPException) as oversized:
        await capture_intake.archive_slot(
            db,
            store,
            "user-1",
            created.submission_id,
            "front_flat",
            "oversized",
            upload(jpeg_bytes()),
            {},
            None,
        )
    assert oversized.value.status_code == 413

    monkeypatch.setenv("CAPTURE_MAX_JPEG_BYTES", str(50 * 1024 * 1024))
    monkeypatch.setenv("CAPTURE_MIN_FREE_BYTES", str(10**18))
    with pytest.raises(HTTPException) as disk_floor:
        await capture_intake.archive_slot(
            db,
            store,
            "user-1",
            created.submission_id,
            "front_flat",
            "disk-floor",
            upload(jpeg_bytes()),
            {},
            None,
        )
    assert disk_floor.value.status_code == 507


@pytest.mark.asyncio
async def test_archive_rejects_decompression_dimension_limit(db, store, monkeypatch):
    created = create(db)
    monkeypatch.setenv("CAPTURE_MAX_IMAGE_PIXELS", "1000")
    with pytest.raises(HTTPException) as rejected:
        await capture_intake.archive_slot(
            db,
            store,
            "user-1",
            created.submission_id,
            "front_flat",
            "pixel-limit",
            upload(jpeg_bytes()),
            {},
            None,
        )
    assert rejected.value.status_code == 422


def mpo_bytes() -> bytes:
    """An iPhone-style JPEG: a primary image plus a second (gain map) frame, which Pillow reads as MPO."""
    output = io.BytesIO()
    primary = Image.new("RGB", (900, 1200), (120, 60, 30))
    primary.save(output, format="MPO", save_all=True, append_images=[Image.new("RGB", (450, 600), (10, 10, 10))])
    return output.getvalue()


@pytest.mark.asyncio
async def test_archive_accepts_iphone_multi_picture_jpeg_originals(db, store, tmp_path):
    """Robert's web upload, 13 Nov 2026: iPhone 16e originals (MPO, photo + HDR gain map) were refused as "not a JPEG"."""
    data = mpo_bytes()
    assert data[:3] == b"\xff\xd8\xff"
    with Image.open(io.BytesIO(data)) as probe:
        assert probe.format == "MPO"
    path = tmp_path / "iphone.jpg"
    path.write_bytes(data)
    assert capture_intake._validate_jpeg(path)[:2] == (900, 1200)

    created = create(db)
    await capture_intake.archive_slot(
        db, store, "user-1", created.submission_id, "front_flat", "iphone-mpo", upload(data), {}, None,
    )
    asset = db.query(CaptureAsset).filter_by(submission_id=created.submission_id).one()
    assert asset.byte_size == len(data) and asset.sha256 == hashlib.sha256(data).hexdigest()


def test_telemetry_rejects_sensitive_fields_and_is_idempotent(db):
    created = create(db)
    batch = CaptureEventBatch(
        events=[CaptureEventInput(event_id="e1", sequence=1, event_type="upload_started")]
    )
    assert capture_intake.append_events(
        db, "user-1", created.submission_id, batch
    ).accepted_event_ids == ["e1"]
    assert capture_intake.append_events(
        db, "user-1", created.submission_id, batch
    ).accepted_event_ids == ["e1"]

    forbidden = CaptureEventBatch(
        events=[
            CaptureEventInput(
                event_id="e2",
                sequence=2,
                event_type="upload_failed",
                payload={"authorization": "Bearer secret"},
            )
        ]
    )
    with pytest.raises(HTTPException) as rejected:
        capture_intake.append_events(db, "user-1", created.submission_id, forbidden)
    assert rejected.value.status_code == 422


def acquisition_event(event_id="acq-1", sequence=1, **changes):
    event = {
        "event_id": event_id,
        "sequence": sequence,
        "event_type": "session_started",
        "payload": {
            "contract_version": "acquisition_event_v1",
            "facts": {"detector_state": "AVAILABLE", "frame_latency": "LT_34MS"},
        },
    }
    event.update(changes)
    return CaptureEventInput(**event)


def test_acquisition_telemetry_is_strict_and_replay_is_exact(db):
    created = create(db, "acquisition-contract")
    item = acquisition_event()
    batch = CaptureEventBatch(events=[item])
    assert capture_intake.append_events(db, "user-1", created.submission_id, batch).accepted_event_ids == ["acq-1"]
    # The exact retry is acknowledged; a changed same-id fact is a conflict.
    assert capture_intake.append_events(db, "user-1", created.submission_id, batch).accepted_event_ids == ["acq-1"]
    with pytest.raises(HTTPException) as conflict:
        capture_intake.append_events(
            db,
            "user-1",
            created.submission_id,
            CaptureEventBatch(events=[acquisition_event(sequence=2)]),
        )
    assert conflict.value.status_code == 409

    for changed in (
        acquisition_event(
            event_type="upload_retry",
            payload={
                "contract_version": "acquisition_event_v1",
                "facts": {"detector_state": "AVAILABLE", "frame_latency": "LT_34MS"},
            },
        ),
        acquisition_event(
            payload={
                "contract_version": "acquisition_event_v1",
                "facts": {"detector_state": "UNAVAILABLE", "frame_latency": "LT_34MS"},
            },
        ),
    ):
        with pytest.raises(HTTPException) as changed_conflict:
            capture_intake.append_events(
                db,
                "user-1",
                created.submission_id,
                CaptureEventBatch(events=[changed]),
            )
        assert changed_conflict.value.status_code == 409

    legacy_shaped_replay = CaptureEventInput(
        event_id="acq-1",
        sequence=999,
        event_type="legacy_unknown_event",
        asset_id="legacy-asset",
        created_at_client=datetime.now(timezone.utc),
        payload={"arbitrary": "changed"},
    )
    with pytest.raises(HTTPException) as legacy_conflict:
        capture_intake.append_events(
            db,
            "user-1",
            created.submission_id,
            CaptureEventBatch(events=[legacy_shaped_replay]),
        )
    assert legacy_conflict.value.status_code == 409

    other = create(db, "acquisition-contract-other")
    with pytest.raises(HTTPException) as cross_submission:
        capture_intake.append_events(db, "user-1", other.submission_id, batch)
    assert cross_submission.value.status_code == 404

    with pytest.raises(Exception):
        acquisition_event(
            event_id="acq-forbidden",
            payload={
                "contract_version": "acquisition_event_v1",
                "facts": {"detector_state": "AVAILABLE", "image_path": "/private/photo.jpg"},
            },
        )
    with pytest.raises(Exception):
        CaptureEventInput(
            event_id="acq-missing-contract",
            sequence=3,
            event_type="shutter_completed",
            payload={},
        )
    with pytest.raises(Exception):
        CaptureEventInput(
            event_id="acq-unknown-type",
            sequence=3,
            event_type="future_acquisition_event",
            payload={"contract_version": "acquisition_event_v1", "facts": {}},
        )
    for invalid_payload in (
        {"contract_version": "acquisition_event_v1", "slot": "secret-slot", "attempt": 1, "facts": {}},
        {"contract_version": "acquisition_event_v1", "facts": {"correction_id": "SECRET_PATH"}},
        {"contract_version": "acquisition_event_v1", "facts": {"frame_latency": "12.345ms"}},
        {"contract_version": "acquisition_event_v1", "facts": {"retake_reason": "/private/photo.jpg"}},
    ):
        with pytest.raises(Exception):
            acquisition_event(payload=invalid_payload)
    for forbidden_outer in (
        {"asset_id": "asset-id"},
        {"created_at_client": datetime.now(timezone.utc)},
        {"unexpected": "secret"},
    ):
        with pytest.raises(Exception):
            acquisition_event(**forbidden_outer)
    with pytest.raises(Exception):
        CaptureEventBatch(events=[item], unexpected="secret")
    with pytest.raises(Exception):
        acquisition_event(
            event_id="review-missing-slot",
            event_type="review_accepted",
            payload={
                "contract_version": "acquisition_event_v1",
                "facts": {"review_outcome": "ACCEPTED_COMPLETE"},
            },
        )
    accepted = CaptureEventInput(
        event_id="review-valid",
        sequence=4,
        event_type="review_accepted",
        payload={
            "contract_version": "acquisition_event_v1",
            "slot": "front_flat",
            "attempt": 1,
            "facts": {"review_outcome": "ACCEPTED_COMPLETE"},
        },
    )
    assert accepted.payload["facts"]["review_outcome"] == "ACCEPTED_COMPLETE"


@pytest.mark.asyncio
async def test_replication_receipt_protects_submission_idempotently(
    db, store, monkeypatch
):
    created = create(db)
    monkeypatch.setattr(
        job_store,
        "dispatch_capture_job",
        lambda *args: job_store.CaptureDispatchReceipt("enqueued", "1-0"),
    )
    assets = []
    for index, slot in enumerate(("front_flat", "back_flat")):
        assets.append(
            await capture_intake.archive_slot(
                db,
                store,
                "user-1",
                created.submission_id,
                slot,
                f"replica-{slot}",
                upload(jpeg_bytes((100 + index, 50, 20))),
                {},
                None,
            )
        )
    completed = capture_intake.complete_submission(
        db, store, "user-1", created.submission_id
    )
    job = db.query(CaptureJob).filter(CaptureJob.id == completed.job_id).one()
    manifest = store.head(job.manifest_object_key)
    assert manifest is not None
    payload = ReplicationReceiptInput(
        replica_id="primary-mac",
        manifest_sha256=completed.manifest_sha256,
        object_count=3,
        total_bytes=sum(asset.byte_size for asset in assets) + manifest.byte_size,
        verified_at=datetime.now(timezone.utc),
    )
    first = capture_intake.record_replication_receipt(
        db, store, "user-1", created.submission_id, payload
    )
    second = capture_intake.record_replication_receipt(
        db, store, "user-1", created.submission_id, payload
    )
    assert first.state == second.state == "protected"
    assert db.query(CaptureReplicationReceipt).count() == 1


def test_local_store_never_overwrites_different_bytes(store):
    first = b"first"
    handle, path = store.staging_file()
    with handle:
        handle.write(first)
    store.put_immutable(path, "safe/object.bin", hashlib.sha256(first).hexdigest(), len(first), "x")
    path.unlink()

    second = b"second"
    handle, path = store.staging_file()
    with handle:
        handle.write(second)
    with pytest.raises(FileExistsError):
        store.put_immutable(path, "safe/object.bin", hashlib.sha256(second).hexdigest(), len(second), "x")
    assert store.read("safe/object.bin") == first


def test_dispatch_guard_has_no_expiry_and_returns_already_enqueued(monkeypatch):
    class FakeRedis:
        def __init__(self):
            self.guards = set()
            self.scripts = []

        def eval(self, script, _key_count, guard_key, _stream, *_args):
            self.scripts.append(script)
            if guard_key in self.guards:
                return ""
            self.guards.add(guard_key)
            return "1-0"

    fake = FakeRedis()
    monkeypatch.setattr(job_store, "_get_redis", lambda: fake)
    monkeypatch.setattr(job_store, "ensure_capture_group", lambda: None)

    first = job_store.dispatch_capture_job("job-1", "user-1", "manifest.json")
    repeated = job_store.dispatch_capture_job("job-1", "user-1", "manifest.json")

    assert first.outcome == "enqueued"
    assert repeated.outcome == "already_enqueued"
    assert len(fake.guards) == 1
    assert "'EX'" not in fake.scripts[0]


def test_dispatch_requires_atomic_lua_instead_of_unsafe_xadd(monkeypatch):
    class NoLuaRedis:
        def xadd(self, *_args, **_kwargs):
            raise AssertionError("unsafe non-atomic xadd must not run")

    monkeypatch.setattr(job_store, "_get_redis", lambda: NoLuaRedis())
    monkeypatch.setattr(job_store, "ensure_capture_group", lambda: None)

    receipt = job_store.dispatch_capture_job("job-1", "user-1", "manifest.json")

    assert receipt.outcome == "unavailable"
    assert receipt.error == "redis_lua_unavailable"


def test_dispatch_lua_releases_guard_when_xadd_fails(monkeypatch):
    class XaddFailureRedis:
        def __init__(self):
            self.guards = set()
            self.scripts = []
            self.fail_once = True

        def eval(self, script, _key_count, guard_key, _stream, *_args):
            self.scripts.append(script)
            if guard_key in self.guards:
                return ""
            self.guards.add(guard_key)
            if self.fail_once:
                self.fail_once = False
                # Simulates the Lua pcall error branch and its DEL rollback.
                self.guards.remove(guard_key)
                raise RuntimeError("WRONGTYPE stream key")
            return "2-0"

    fake = XaddFailureRedis()
    monkeypatch.setattr(job_store, "_get_redis", lambda: fake)
    monkeypatch.setattr(job_store, "ensure_capture_group", lambda: None)

    with pytest.raises(RuntimeError, match="WRONGTYPE"):
        job_store.dispatch_capture_job("job-xadd-failure", "user-1", "manifest.json")
    assert fake.guards == set()
    assert "redis.pcall('XADD'" in fake.scripts[0]
    assert "redis.call('DEL', KEYS[1])" in fake.scripts[0]
    assert job_store.dispatch_capture_job(
        "job-xadd-failure", "user-1", "manifest.json"
    ).outcome == "enqueued"


def test_dispatch_guard_cleanup_is_nonfatal_when_redis_client_lookup_fails(monkeypatch):
    monkeypatch.setattr(
        job_store,
        "_get_redis",
        lambda: (_ for _ in ()).throw(RuntimeError("redis client unavailable")),
    )

    # This runs only after the result commit, so cleanup must never turn that
    # completed result into a failed/retried ingestion.
    job_store.retire_capture_dispatch_guard("completed-job")


@pytest.mark.asyncio
async def test_complete_recovers_a_committed_job_after_redis_unavailable(db, store, monkeypatch):
    created = create(db, "redis-recovery")
    for slot, asset_id in (("front_flat", "front"), ("back_flat", "back")):
        await capture_intake.archive_slot(
            db, store, "user-1", created.submission_id, slot, asset_id,
            upload(jpeg_bytes()), {}, None,
        )
    attempts = []

    def dispatch(*args):
        attempts.append(args)
        if len(attempts) == 1:
            return job_store.CaptureDispatchReceipt("unavailable", error="redis_unavailable")
        return job_store.CaptureDispatchReceipt("enqueued", "2-0")

    monkeypatch.setattr(job_store, "dispatch_capture_job", dispatch)
    first = capture_intake.complete_submission(db, store, "user-1", created.submission_id)
    job = db.query(CaptureJob).filter_by(id=first.job_id).one()
    assert job.state == "queued"
    assert job.dispatch_state == "pending"
    assert job.dispatch_last_error == "redis_unavailable"

    repeated = capture_intake.complete_submission(db, store, "user-1", created.submission_id)
    db.refresh(job)
    assert repeated.job_id == first.job_id
    assert job.dispatch_state == "dispatched"
    assert job.dispatch_attempt_count == 2
    assert len(attempts) == 2


@pytest.mark.asyncio
async def test_complete_preserves_a_recoverable_job_when_strict_dispatch_is_interrupted(
    db, store, monkeypatch,
):
    created = create(db, "strict-interruption")
    for slot, asset_id in (("front_flat", "front"), ("back_flat", "back")):
        await capture_intake.archive_slot(
            db, store, "user-1", created.submission_id, slot, asset_id,
            upload(jpeg_bytes()), {}, None,
        )
    monkeypatch.setattr(
        job_store, "dispatch_capture_job", lambda *_args: (_ for _ in ()).throw(
            RuntimeError("Redis is required for capture dispatch")
        ),
    )

    with pytest.raises(RuntimeError, match="Redis is required"):
        capture_intake.complete_submission(db, store, "user-1", created.submission_id)

    job = db.query(CaptureJob).one()
    assert job.state == "queued"
    assert job.dispatch_state == "failed"
    assert job.dispatch_last_error == "RuntimeError"
    assert job.dispatch_attempt_count == 1


def test_reconciler_idempotently_republishes_queued_jobs_after_interruption(db, monkeypatch):
    created = create(db, "reconciler")
    job = CaptureJob(
        id="queued-for-reconcile",
        submission_id=created.submission_id,
        user_id="user-1",
        job_type="premium_grade",
        state="queued",
        attempt_count=0,
        max_attempts=3,
        manifest_object_key="manifest.json",
        created_at=datetime.now(timezone.utc),
        dispatch_state="failed",
        dispatch_attempt_count=1,
    )
    db.add(job)
    db.commit()
    calls = []
    monkeypatch.setattr(
        job_store,
        "dispatch_capture_job",
        lambda *args: (calls.append(args), job_store.CaptureDispatchReceipt("enqueued", "3-0"))[1],
    )

    assert requeue_queued_capture_jobs(db) == 1
    db.refresh(job)
    assert calls == [(job.id, job.user_id, job.manifest_object_key)]
    assert job.dispatch_state == "dispatched"
    assert job.dispatch_attempt_count == 2


def test_reconciler_skips_dispatched_and_waits_for_live_dispatch_lease(db, monkeypatch):
    created = create(db, "lease-guard")
    job = CaptureJob(
        id="queued-dispatch-lease",
        submission_id=created.submission_id,
        user_id="user-1",
        job_type="premium_grade",
        state="queued",
        attempt_count=0,
        max_attempts=3,
        manifest_object_key="manifest.json",
        created_at=datetime.now(timezone.utc),
        dispatch_state="dispatching",
        dispatch_attempt_count=1,
        dispatch_last_attempt_at=datetime.now(timezone.utc),
    )
    db.add(job)
    db.commit()
    calls = []
    monkeypatch.setattr(
        job_store,
        "dispatch_capture_job",
        lambda *args: (calls.append(args), job_store.CaptureDispatchReceipt("already_enqueued"))[1],
    )

    # A second reconciler cannot steal a live publisher's lease.
    assert requeue_queued_capture_jobs(db) == 0
    assert calls == []
    db.refresh(job)
    assert job.dispatch_state == "dispatching"

    # A crashed publisher is reclaimable. Redis reports its still-live guard,
    # so recovery records success without a duplicate stream publication.
    job.dispatch_last_attempt_at = datetime.now(timezone.utc) - timedelta(minutes=6)
    db.commit()
    assert requeue_queued_capture_jobs(db) == 0
    assert calls == [(job.id, job.user_id, job.manifest_object_key)]
    db.refresh(job)
    assert job.dispatch_state == "dispatched"
    assert job.dispatch_attempt_count == 2

    # Once dispatched, repeated reconcilers are pure observers.
    assert requeue_queued_capture_jobs(db) == 0
    assert len(calls) == 1


def test_concurrent_reconcilers_observe_the_database_dispatch_claim(db, monkeypatch):
    created = create(db, "concurrent-reconcile")
    job = CaptureJob(
        id="queued-concurrent-reconcile",
        submission_id=created.submission_id,
        user_id="user-1",
        job_type="premium_grade",
        state="queued",
        attempt_count=0,
        max_attempts=3,
        manifest_object_key="manifest.json",
        created_at=datetime.now(timezone.utc),
        dispatch_state="pending",
    )
    db.add(job)
    db.commit()
    calls = []
    first_publisher_entered = Event()
    allow_first_publisher_to_finish = Event()

    def dispatch(*args):
        calls.append(args)
        first_publisher_entered.set()
        assert allow_first_publisher_to_finish.wait(timeout=2)
        return job_store.CaptureDispatchReceipt("enqueued", "4-0")

    monkeypatch.setattr(
        job_store,
        "dispatch_capture_job",
        dispatch,
    )
    Session = sessionmaker(bind=db.get_bind())
    results = []
    errors = []

    def reconcile():
        session = Session()
        try:
            results.append(requeue_queued_capture_jobs(session))
        except Exception as exc:  # Test should report worker-thread failures.
            errors.append(exc)
        finally:
            session.close()

    first = Thread(target=reconcile)
    first.start()
    assert first_publisher_entered.wait(timeout=2)
    second = Thread(target=reconcile)
    second.start()
    second.join(timeout=2)
    assert not second.is_alive()
    allow_first_publisher_to_finish.set()
    first.join(timeout=2)
    assert not first.is_alive()

    assert errors == []
    assert sorted(results) == [0, 1]
    assert calls == [(job.id, job.user_id, job.manifest_object_key)]


def test_expired_publisher_cannot_overwrite_a_reclaimed_dispatch_claim(
    db, monkeypatch,
):
    created = create(db, "expired-publisher")
    job = CaptureJob(
        id="queued-expired-publisher",
        submission_id=created.submission_id,
        user_id="user-1",
        job_type="premium_grade",
        state="queued",
        attempt_count=0,
        max_attempts=3,
        manifest_object_key="manifest.json",
        created_at=datetime.now(timezone.utc),
        dispatch_state="pending",
    )
    db.add(job)
    db.commit()
    monkeypatch.setenv("CAPTURE_DISPATCH_LEASE_SECONDS", "1")
    first_publisher_entered = Event()
    allow_first_publisher_to_finish = Event()
    dispatch_calls = []

    def dispatch(*args):
        dispatch_calls.append(args)
        if len(dispatch_calls) == 1:
            first_publisher_entered.set()
            assert allow_first_publisher_to_finish.wait(timeout=2)
            return job_store.CaptureDispatchReceipt(
                "unavailable", error="old_publisher_lost_redis"
            )
        return job_store.CaptureDispatchReceipt("enqueued", "5-0")

    monkeypatch.setattr(job_store, "dispatch_capture_job", dispatch)
    Session = sessionmaker(bind=db.get_bind())
    first_errors = []

    def first_publish():
        session = Session()
        try:
            capture_intake._dispatch_committed_capture_job(session, session.get(CaptureJob, job.id))
        except Exception as exc:
            first_errors.append(exc)
        finally:
            session.close()

    first = Thread(target=first_publish)
    first.start()
    assert first_publisher_entered.wait(timeout=2)

    reclaim_session = Session()
    try:
        # Simulate passage of the lease while the first publisher is blocked
        # outside the database. The second publisher gets a higher attempt
        # generation and succeeds.
        reclaimed = reclaim_session.get(CaptureJob, job.id)
        reclaimed.dispatch_last_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=2)
        reclaim_session.commit()
        assert requeue_queued_capture_jobs(reclaim_session) == 1
    finally:
        reclaim_session.close()

    allow_first_publisher_to_finish.set()
    first.join(timeout=2)
    assert not first.is_alive()
    assert first_errors == []
    db.refresh(job)
    assert job.dispatch_state == "dispatched"
    assert job.dispatch_attempt_count == 2
    assert len(dispatch_calls) == 2


def test_result_ingester_validates_hash_and_is_idempotent(db, store):
    created = create(db)
    job = CaptureJob(
        id="job-result-1",
        submission_id=created.submission_id,
        user_id="user-1",
        job_type="premium_grade",
        state="queued",
        attempt_count=0,
        max_attempts=3,
        manifest_object_key="manifest.json",
        created_at=datetime.now(timezone.utc),
    )
    db.add(job)
    db.commit()
    result = json.dumps(
        PremiumGradeResult(
            comic_id="capture-result-comic",
            current_grade="8.5",
            potential_grade="9.0",
            grade_confidence=0.9,
        ).model_dump(mode="json"),
        sort_keys=True,
    ).encode()
    result_hash = hashlib.sha256(result).hexdigest()
    handle, path = store.staging_file()
    with handle:
        handle.write(result)
    store.put_immutable(path, "results/job-result-1.json", result_hash, len(result), "application/json")
    path.unlink()

    worker_started_at = datetime.now(timezone.utc).timestamp() - 1
    assert ingest_capture_result(
        db,
        store,
        "job-result-1",
        "results/job-result-1.json",
        result_hash,
        attempt_count=1,
        worker_started_at=worker_started_at,
    )
    assert not ingest_capture_result(
        db,
        store,
        "job-result-1",
        "results/job-result-1.json",
        result_hash,
    )
    assert db.query(CaptureArtifact).filter_by(kind="pipeline_result").count() == 1
    grade_record = db.query(PremiumGradeRecord).one()
    assert grade_record.submission_id == created.submission_id
    assert db.query(CaptureSubmission).one().state == "audit_ready"
    completed_job = db.query(CaptureJob).one()
    assert completed_job.attempt_count == 1
    assert completed_job.started_at is not None


@pytest.mark.parametrize("failure_json", ["", '{"code":"input_quality","retryable":false,"can_acknowledge":true}'])
def test_v1_claim_is_single_owner_and_stale_failure_cannot_win(db, failure_json):
    created = create(db, "durable-claim")
    job = CaptureJob(
        id="job-durable-claim",
        submission_id=created.submission_id,
        user_id="user-1",
        job_type="premium_grade",
        state="queued",
        attempt_count=0,
        max_attempts=3,
        manifest_object_key="manifest.json",
        created_at=datetime.now(timezone.utc),
        dispatch_state="dispatched",
        execution_protocol=DURABLE_EXECUTION_PROTOCOL,
        execution_state="queued",
        execution_generation=1,
        durable_result_state="absent",
    )
    db.add(job)
    db.commit()

    claim = claim_capture_execution(
        db,
        job_id=job.id,
        user_id=job.user_id,
        manifest_object_key=job.manifest_object_key,
        submission_id=job.submission_id,
        generation=1,
        worker_id="synthetic-worker",
    )
    db.commit()
    assert claim is not None
    assert claim_capture_execution(
        db,
        job_id=job.id,
        user_id=job.user_id,
        manifest_object_key=job.manifest_object_key,
        submission_id=job.submission_id,
        generation=1,
        worker_id="duplicate-worker",
    ) is None
    assert not record_capture_terminal_failure(
        db,
        job_id=job.id,
        generation=1,
        claim_token="not-the-owner",
        error_class="StaleWorker",
        failure_json=failure_json,
    )
    db.refresh(job)
    assert job.state == "running"
    assert job.execution_state == "running"
    assert record_capture_terminal_failure(
        db,
        job_id=job.id,
        generation=1,
        claim_token=claim.claim_token,
        error_class="SyntheticFailure",
        failure_json=failure_json,
    )
    db.commit()
    db.refresh(job)
    assert job.state == "failed"
    assert job.terminal_failure_generation == 1
    assert json.loads(job.error_message)["code"] == ("input_quality" if failure_json else "processing_failed")
    if failure_json:
        assert job.error_message == failure_json


def test_v1_claim_accepts_publish_before_dispatch_bookkeeping_commit(db):
    created = create(db, "dispatching-race")
    job = CaptureJob(
        id="job-dispatching-race",
        submission_id=created.submission_id,
        user_id="user-1",
        job_type="premium_grade",
        state="queued",
        attempt_count=0,
        max_attempts=3,
        manifest_object_key="manifest.json",
        created_at=datetime.now(timezone.utc),
        dispatch_state="dispatching",
        execution_protocol=DURABLE_EXECUTION_PROTOCOL,
        execution_state="queued",
        execution_generation=1,
        durable_result_state="absent",
    )
    db.add(job)
    db.commit()

    claim = claim_capture_execution(
        db,
        job_id=job.id,
        user_id=job.user_id,
        manifest_object_key=job.manifest_object_key,
        submission_id=job.submission_id,
        generation=1,
        worker_id="publish-race-worker",
    )
    db.commit()
    assert claim is not None
    db.refresh(job)
    assert job.state == "running"
    assert job.attempt_count == 1


def test_v1_claim_rejects_mismatched_delivery_binding_without_mutation(db):
    created = create(db, "binding-race")
    job = CaptureJob(
        id="job-binding-race",
        submission_id=created.submission_id,
        user_id="user-1",
        job_type="premium_grade",
        state="queued",
        attempt_count=0,
        max_attempts=3,
        manifest_object_key="manifest.json",
        created_at=datetime.now(timezone.utc),
        dispatch_state="dispatched",
        execution_protocol=DURABLE_EXECUTION_PROTOCOL,
        execution_state="queued",
        execution_generation=1,
        durable_result_state="absent",
    )
    db.add(job)
    db.commit()

    assert claim_capture_execution(
        db,
        job_id=job.id,
        user_id="wrong-user",
        manifest_object_key=job.manifest_object_key,
        submission_id=job.submission_id,
        generation=1,
        worker_id="wrong-worker",
    ) is None
    db.refresh(job)
    assert job.state == "queued"
    assert job.attempt_count == 0


def test_v1_concurrent_database_claims_have_one_owner(db):
    created = create(db, "concurrent-v1-claim")
    job = CaptureJob(
        id="job-concurrent-v1-claim",
        submission_id=created.submission_id,
        user_id="user-1",
        job_type="premium_grade",
        state="queued",
        attempt_count=0,
        max_attempts=3,
        manifest_object_key="manifest.json",
        created_at=datetime.now(timezone.utc),
        dispatch_state="dispatched",
        execution_protocol=DURABLE_EXECUTION_PROTOCOL,
        execution_state="queued",
        execution_generation=1,
        durable_result_state="absent",
    )
    db.add(job)
    db.commit()
    # Read the columns once here: after the commit they are expired, and reloading
    # them from two threads would use this session's single connection concurrently.
    job_id, user_id, manifest_object_key, submission_id = (
        job.id, job.user_id, job.manifest_object_key, job.submission_id,
    )
    Session = sessionmaker(bind=db.get_bind())
    entered = Event()
    release = Event()
    claims = []
    errors = []

    def claim(worker_name: str) -> None:
        session = Session()
        try:
            entered.set()
            assert release.wait(timeout=2)
            claims.append(claim_capture_execution(
                session,
                job_id=job_id,
                user_id=user_id,
                manifest_object_key=manifest_object_key,
                submission_id=submission_id,
                generation=1,
                worker_id=worker_name,
            ))
            session.commit()
        except Exception as exc:
            errors.append(exc)
        finally:
            session.close()

    first = Thread(target=claim, args=("claim-worker-a",))
    second = Thread(target=claim, args=("claim-worker-b",))
    first.start()
    assert entered.wait(timeout=2)
    second.start()
    release.set()
    first.join(timeout=5)
    second.join(timeout=5)
    assert not first.is_alive()
    assert not second.is_alive()
    assert errors == []
    assert sum(item is not None for item in claims) == 1
    db.refresh(job)
    assert job.state == "running"
    assert job.attempt_count == 1


def test_v1_result_ready_scan_ingests_without_a_completion_stream(db, store):
    created = create(db, "durable-result")
    result = json.dumps(
        PremiumGradeResult(
            comic_id="durable-result-comic",
            current_grade="8.5",
            potential_grade="9.0",
            grade_confidence=0.9,
        ).model_dump(mode="json"),
        sort_keys=True,
    ).encode()
    result_hash = hashlib.sha256(result).hexdigest()
    result_key = "results/durable-result.json"
    handle, path = store.staging_file()
    with handle:
        handle.write(result)
    store.put_immutable(path, result_key, result_hash, len(result), "application/json")
    path.unlink()
    job = CaptureJob(
        id="job-durable-result",
        submission_id=created.submission_id,
        user_id="user-1",
        job_type="premium_grade",
        state="running",
        attempt_count=1,
        max_attempts=3,
        manifest_object_key="manifest.json",
        created_at=datetime.now(timezone.utc),
        dispatch_state="dispatched",
        execution_protocol=DURABLE_EXECUTION_PROTOCOL,
        execution_state="result_ready",
        execution_generation=1,
        durable_result_state="ready",
        durable_result_generation=1,
        durable_result_object_key=result_key,
        durable_result_sha256=result_hash,
        durable_result_byte_size=len(result),
        durable_result_schema_version="premium_result_v1",
        durable_result_recorded_at=datetime.now(timezone.utc),
    )
    db.add(job)
    malformed = CaptureJob(
        id="job-durable-malformed",
        submission_id=created.submission_id,
        user_id="user-1",
        job_type="premium_grade",
        state="running",
        attempt_count=1,
        max_attempts=3,
        manifest_object_key="malformed-manifest.json",
        created_at=datetime.now(timezone.utc) - timedelta(minutes=2),
        dispatch_state="dispatched",
        execution_protocol=DURABLE_EXECUTION_PROTOCOL,
        execution_state="result_ready",
        execution_generation=1,
        durable_result_state="ready",
        durable_result_generation=1,
        durable_result_object_key="results/missing.json",
        durable_result_sha256="a" * 64,
        durable_result_byte_size=1,
        durable_result_schema_version="premium_result_v1",
        durable_result_recorded_at=datetime.now(timezone.utc) - timedelta(minutes=1),
    )
    db.add(malformed)
    db.commit()

    assert not ingest_capture_result(
        db,
        store,
        job.id,
        result_key,
        result_hash,
        execution_protocol=DURABLE_EXECUTION_PROTOCOL,
        execution_generation=2,
    )
    # The missing first object remains held, but cannot starve the valid
    # second ready result in the same bounded pass.
    assert reconcile_durable_result_ready_jobs(db, store, limit=2) == 1
    db.refresh(job)
    assert job.state == "complete"
    assert job.execution_state == "complete"
    db.refresh(malformed)
    assert malformed.state == "running"


def test_result_ready_cursor_advances_past_held_rows_without_mutating_them(db, store, monkeypatch):
    created = create(db, "durable-cursor")
    result = json.dumps(
        PremiumGradeResult(
            comic_id="durable-cursor-comic",
            current_grade="8.5",
            potential_grade="9.0",
            grade_confidence=0.9,
        ).model_dump(mode="json"),
        sort_keys=True,
    ).encode()
    result_hash = hashlib.sha256(result).hexdigest()
    result_key = "results/durable-cursor.json"
    handle, path = store.staging_file()
    with handle:
        handle.write(result)
    store.put_immutable(path, result_key, result_hash, len(result), "application/json")
    path.unlink()

    read_keys = []
    original_read = store.read

    def tracked_read(key):
        read_keys.append(key)
        return original_read(key)

    monkeypatch.setattr(store, "read", tracked_read)

    def ready_job(job_id, *, key, sha256, byte_size, schema="premium_result_v1"):
        return CaptureJob(
            id=job_id,
            submission_id=created.submission_id,
            user_id="user-1",
            job_type="premium_grade",
            state="running",
            attempt_count=1,
            max_attempts=3,
            manifest_object_key=f"{job_id}-manifest.json",
            created_at=datetime.now(timezone.utc),
            dispatch_state="dispatched",
            execution_protocol=DURABLE_EXECUTION_PROTOCOL,
            execution_state="result_ready",
            execution_generation=1,
            durable_result_state="ready",
            durable_result_generation=1,
            durable_result_object_key=key,
            durable_result_sha256=sha256,
            durable_result_byte_size=byte_size,
            durable_result_schema_version=schema,
            durable_result_recorded_at=datetime.now(timezone.utc),
        )

    # Both held rows sort before the valid result.  The first also has missing
    # metadata, while the second has valid metadata for a missing object.
    missing_metadata = ready_job(
        "a-held-metadata", key=None, sha256="a" * 64, byte_size=1,
    )
    missing_object = ready_job(
        "b-held-object", key="results/does-not-exist.json", sha256="b" * 64, byte_size=1,
    )
    valid = ready_job("c-valid-result", key=result_key, sha256=result_hash, byte_size=len(result))
    legacy = CaptureJob(
        id="0-legacy-not-selected",
        submission_id=created.submission_id,
        user_id="user-1",
        job_type="premium_grade",
        state="queued",
        attempt_count=0,
        max_attempts=3,
        manifest_object_key="legacy-manifest.json",
        created_at=datetime.now(timezone.utc),
        execution_protocol="legacy_v0",
        execution_state="legacy",
        execution_generation=0,
    )
    db.add_all((missing_metadata, missing_object, valid, legacy))
    db.commit()
    held_before = {
        job.id: {column.name: copy.deepcopy(getattr(job, column.name)) for column in CaptureJob.__table__.columns}
        for job in (missing_metadata, missing_object)
    }

    cursor = DurableResultReconcileCursor()
    assert reconcile_durable_result_ready_jobs(db, store, limit=2, cursor=cursor) == 0
    assert len(read_keys) <= 2
    assert (cursor.after_id, cursor.cycle_high_water_id) == ("b-held-object", "c-valid-result")

    # This arrival sorts past the established high-water mark and therefore
    # cannot postpone completion of the current bounded cycle.
    new_result_key = "results/z-new-arrival.json"
    handle, path = store.staging_file()
    with handle:
        handle.write(result)
    store.put_immutable(path, new_result_key, result_hash, len(result), "application/json")
    path.unlink()
    new_arrival = ready_job("z-new-arrival", key=new_result_key, sha256=result_hash, byte_size=len(result))
    db.add(new_arrival)
    db.commit()

    read_keys.clear()
    assert reconcile_durable_result_ready_jobs(db, store, limit=2, cursor=cursor) == 1
    assert len(read_keys) <= 2
    db.refresh(valid)
    assert valid.state == "complete"
    assert cursor.after_id == "c-valid-result"

    # Cycle exhaustion resets scheduling only; it does not alter held evidence.
    assert reconcile_durable_result_ready_jobs(db, store, limit=2, cursor=cursor) == 0
    assert (cursor.after_id, cursor.cycle_high_water_id) == (None, None)

    # Wrap begins a new cycle, revisits held rows, then reaches the valid
    # arrival that was excluded by the prior cycle's high-water mark.
    read_keys.clear()
    assert reconcile_durable_result_ready_jobs(db, store, limit=2, cursor=cursor) == 0
    assert len(read_keys) <= 2
    assert (cursor.after_id, cursor.cycle_high_water_id) == ("b-held-object", "z-new-arrival")
    read_keys.clear()
    assert reconcile_durable_result_ready_jobs(db, store, limit=2, cursor=cursor) == 1
    assert len(read_keys) <= 2
    db.refresh(new_arrival)
    assert new_arrival.state == "complete"

    db.refresh(missing_metadata)
    db.refresh(missing_object)
    db.refresh(legacy)
    held_after = {
        job.id: {column.name: copy.deepcopy(getattr(job, column.name)) for column in CaptureJob.__table__.columns}
        for job in (missing_metadata, missing_object)
    }
    assert held_after == held_before
    assert legacy.state == "queued"

    # If an external completion removes the high-water job, the cursor resets
    # instead of scanning beyond it. An empty ready queue is also inert.
    disappearing = ready_job("z-disappearing-high-water", key=None, sha256="d" * 64, byte_size=1)
    db.add(disappearing)
    db.commit()
    high_water_cursor = DurableResultReconcileCursor()
    assert reconcile_durable_result_ready_jobs(db, store, limit=2, cursor=high_water_cursor) == 0
    assert high_water_cursor.cycle_high_water_id == "z-disappearing-high-water"
    disappearing.state = "complete"
    disappearing.execution_state = "complete"
    db.commit()
    assert reconcile_durable_result_ready_jobs(db, store, limit=2, cursor=high_water_cursor) == 0
    assert (high_water_cursor.after_id, high_water_cursor.cycle_high_water_id) == (None, None)
    missing_metadata.state = missing_object.state = "complete"
    missing_metadata.execution_state = missing_object.execution_state = "complete"
    db.commit()
    assert reconcile_durable_result_ready_jobs(db, store, limit=2, cursor=high_water_cursor) == 0
    assert (high_water_cursor.after_id, high_water_cursor.cycle_high_water_id) == (None, None)


def test_legacy_job_rejects_versioned_failure_payload(db):
    created = create(db, "legacy-versioned-failure")
    job = CaptureJob(
        id="legacy-versioned-failure-job",
        submission_id=created.submission_id,
        user_id="user-1",
        job_type="premium_grade",
        state="queued",
        attempt_count=0,
        max_attempts=3,
        manifest_object_key="manifest.json",
        created_at=datetime.now(timezone.utc),
        execution_protocol="legacy_v0",
        execution_state="legacy",
        execution_generation=0,
    )
    db.add(job)
    db.commit()
    from app.services.capture_result_ingester import ingest_capture_failure

    assert not ingest_capture_failure(db, {
        "job_id": job.id,
        "execution_protocol": DURABLE_EXECUTION_PROTOCOL,
        "execution_generation": "1",
    })
    db.refresh(job)
    assert job.state == "queued"


@pytest.mark.asyncio
async def test_client_lookup_is_owner_scoped_and_never_creates_a_submission(db, monkeypatch):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from app.api import routes_capture

    sent = create(db, "web_local_id")
    app = FastAPI()
    app.include_router(routes_capture.router)
    monkeypatch.setattr(routes_capture.limiter, "enabled", False)
    app.dependency_overrides[routes_capture.get_db] = lambda: db
    owner = {"user_id": "user-1"}
    app.dependency_overrides[routes_capture.get_current_user] = lambda: owner
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for account, key, expected in (("user-1", "web_local_id", sent.submission_id),
                                       ("other", "web_local_id", None), ("user-1", "missing", None)):
            owner["user_id"] = account
            reply = await client.get("/capture-submissions", params={"client_submission_id": key})
            assert reply.status_code == 200
            assert reply.json() == {"client_submission_id": key, "submission_id": expected}
            assert "no-store" in reply.headers["cache-control"]
        assert (await client.get("/capture-submissions")).status_code == 422
    assert db.query(CaptureSubmission).count() == 1
