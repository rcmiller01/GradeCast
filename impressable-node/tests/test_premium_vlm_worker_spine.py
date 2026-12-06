"""wo20260822B external-audit fix: the jobs worker must route the spine slot.

raw_premium_v1 declares a "spine" capture slot. Before the fix,
premium_vlm_worker._SLOT_TO_VIEW had no "spine" entry, so the worker logged
"skipping unsupported slot" and raw_premium_v1 jobs could never finalize.
"""

import json

import pytest

from app.models.premium import ViewSlot
from app.services import job_store
from app.services import premium_vlm_worker


def test_spine_slot_is_mapped_to_view_slot():
    assert premium_vlm_worker._SLOT_TO_VIEW["spine"] is ViewSlot.SPINE


def test_canonical_and_legacy_slot_names_all_map():
    # Canonical ids are what routes_premium_jobs persists; legacy aliases
    # must keep working for jobs recorded before canonical-only storage.
    canonical = {"front_flat", "back_flat", "front_angled",
                 "back_angled", "centerfold", "spine"}
    legacy = {"front_cover", "back_cover", "angled_front"}
    assert canonical | legacy <= set(premium_vlm_worker._SLOT_TO_VIEW)


@pytest.mark.asyncio
async def test_spine_upload_routes_into_premium_pipeline(monkeypatch):
    comic_id = "bulk:unittest-spine-worker"
    job_id = "unittest-spine-job"
    keys = {
        "front_flat": f"{job_id}/front_flat.jpg",
        "back_flat": f"{job_id}/back_flat.jpg",
        "spine": f"{job_id}/spine.jpg",
    }

    monkeypatch.setattr(job_store, "_get_redis", lambda: None)
    job_store._mem_store.clear()
    job_store.create_job(job_id=job_id, user_id="user-1")
    job_store.update_job(job_id, image_s3_keys_json=json.dumps(keys))

    recorded_views = []

    async def fake_upload_view(**kwargs):
        view = kwargs["view"]
        recorded_views.append(view)
        session = premium_vlm_worker.premium_pipeline.get_or_create_session(
            kwargs["comic_id"]
        )
        session["views"][view.value] = {"filename": kwargs["filename"]}
        from app.models.premium import ViewUploadStatus

        return ViewUploadStatus(view=view, uploaded=True)

    class FakeResult:
        policy_version = None

        def model_dump(self, mode="json"):
            return {"warnings": []}

    async def fake_run_pipeline(_comic_id):
        return FakeResult()

    monkeypatch.setattr(
        premium_vlm_worker, "load_uploaded_image_bytes", lambda key: b"img"
    )
    monkeypatch.setattr(
        premium_vlm_worker.premium_pipeline, "upload_view", fake_upload_view
    )
    monkeypatch.setattr(
        premium_vlm_worker.premium_pipeline, "run_pipeline", fake_run_pipeline
    )

    result = await premium_vlm_worker._run_finalization(job_id, "user-1")

    # The spine slot reached the pipeline as ViewSlot.SPINE (not skipped).
    assert ViewSlot.SPINE in recorded_views
    assert result["slots_processed"] == list(keys.keys())

    # Cleanup so the in-memory session does not leak into other tests.
    from app.services.premium_pipeline import _sessions

    _sessions.pop(f"bulk:{job_id}", None)
    job_store._mem_store.clear()


@pytest.mark.asyncio
async def test_a_finished_run_survives_a_status_write_that_fails(monkeypatch):
    """Redis drops while the models are running. The run is paid for and finished, so the status
    line written after it must not throw the result away (alpha M1.9)."""
    job_id = "unittest-redis-drop-job"
    keys = {"front_flat": f"{job_id}/front_flat.jpg", "back_flat": f"{job_id}/back_flat.jpg"}
    monkeypatch.setattr(job_store, "_get_redis", lambda: None)
    job_store._mem_store.clear()
    job_store.create_job(job_id=job_id, user_id="user-1")
    job_store.update_job(job_id, image_s3_keys_json=json.dumps(keys))
    link = {"down": False}
    real_update = job_store.update_job

    def update_job(job, **fields):
        if link["down"]:
            raise ConnectionError("the link to Redis dropped")
        real_update(job, **fields)

    async def fake_upload_view(**kwargs):
        view = kwargs["view"]
        session = premium_vlm_worker.premium_pipeline.get_or_create_session(kwargs["comic_id"])
        session["views"][view.value] = {"filename": kwargs["filename"]}
        from app.models.premium import ViewUploadStatus

        return ViewUploadStatus(view=view, uploaded=True)

    class FakeResult:
        policy_version = None

        def model_dump(self, mode="json"):
            return {"warnings": []}

    async def fake_run_pipeline(_comic_id):
        link["down"] = True
        return FakeResult()

    monkeypatch.setattr(job_store, "update_job", update_job)
    monkeypatch.setattr(premium_vlm_worker, "load_uploaded_image_bytes", lambda key: b"img")
    monkeypatch.setattr(premium_vlm_worker.premium_pipeline, "upload_view", fake_upload_view)
    monkeypatch.setattr(premium_vlm_worker.premium_pipeline, "run_pipeline", fake_run_pipeline)
    try:
        result = await premium_vlm_worker._run_finalization(job_id, "user-1")
    finally:
        from app.services.premium_pipeline import _sessions

        _sessions.pop(f"bulk:{job_id}", None)
        job_store._mem_store.clear()

    assert result["job_id"] == job_id and result["slots_processed"] == list(keys)
