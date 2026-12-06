from __future__ import annotations

import io
import json
from copy import deepcopy

import pytest
from fastapi import HTTPException
from PIL import Image, ImageDraw

from app.harness.lanes import ViewLaneOutcome
from app.api import routes_premium_jobs
from app.services import job_store, premium_pipeline as premium_pipeline_module
from app.services import premium_vlm_worker
from app.services.slab_intake import SlabIntakeService, SlabLabelFieldDetection
from app.services.slab_ocr import LocalStubSlabOCRProvider, SlabOCRField, SlabOCRResult


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (2, 2), "white").save(buf, format="PNG")
    return buf.getvalue()


def _image_bytes(size: tuple[int, int]) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, "white").save(buf, format="PNG")
    return buf.getvalue()


def _colored_image_bytes(color: tuple[int, int, int]) -> bytes:
    buf = io.BytesIO()
    image = Image.new("RGB", (1000, 1400), color)
    if color[0] > color[2]:
        ImageDraw.Draw(image).rectangle((100, 420, 900, 1340), fill=(20, 20, 20))
    image.save(buf, format="PNG")
    return buf.getvalue()


def test_validate_slots_rejects_empty_unknown_and_duplicate_slots() -> None:
    plan = routes_premium_jobs.LEGACY_PREMIUM_SLOT_PLAN
    with pytest.raises(HTTPException) as empty:
        routes_premium_jobs._validate_slots([], plan)
    assert empty.value.status_code == 400

    # wo20260822C: legacy names alias to canonical BEFORE comparison, so a
    # legacy+canonical pair of the SAME slot is now a duplicate, not unknown.
    with pytest.raises(HTTPException) as duplicate_alias:
        routes_premium_jobs._validate_slots(["front_cover", "front_flat"], plan)
    assert duplicate_alias.value.status_code == 400
    assert "Duplicate slots" in str(duplicate_alias.value.detail)

    with pytest.raises(HTTPException) as unknown:
        routes_premium_jobs._validate_slots(["front_cover", "spine"], plan)
    assert unknown.value.status_code == 400
    assert "Unknown slots" in str(unknown.value.detail)

    with pytest.raises(HTTPException) as duplicate:
        routes_premium_jobs._validate_slots(["front_cover", "front_cover"], plan)
    assert duplicate.value.status_code == 400
    assert "Duplicate slots" in str(duplicate.value.detail)


def test_validate_finalize_image_keys_requires_front_and_back_for_job_owner() -> None:
    with pytest.raises(HTTPException) as missing:
        routes_premium_jobs._validate_finalize_image_keys(
            {
                "front_cover": "uploads/user-1/job-1/title__front_cover__100.jpg",
            },
            user_id="user-1",
            job_id="job-1",
        )
    assert missing.value.status_code == 400
    assert "Missing required cover image slots" in str(missing.value.detail)

    with pytest.raises(HTTPException) as wrong_job:
        routes_premium_jobs._validate_finalize_image_keys(
            {
                "front_cover": "uploads/user-1/other-job/title__front_cover__100.jpg",
                "back_cover": "uploads/user-1/job-1/title__back_cover__100.jpg",
            },
            user_id="user-1",
            job_id="job-1",
        )
    assert wrong_job.value.status_code == 400
    assert "does not belong" in str(wrong_job.value.detail)

    keys = routes_premium_jobs._validate_finalize_image_keys(
        {
            "front_cover": "uploads/user-1/job-1/title__front_cover__100.jpg",
            "back_cover": "uploads/user-1/job-1/title__back_cover__100.jpg",
        },
        user_id="user-1",
        job_id="job-1",
    )
    # wo20260822C: validated keys are returned under CANONICAL slot ids.
    assert sorted(keys) == ["back_flat", "front_flat"]


def test_validate_finalize_image_keys_allows_one_flat_cover_for_single_audit() -> None:
    keys = routes_premium_jobs._validate_finalize_image_keys(
        {
            "back_cover": "uploads/user-1/job-1/title__back_cover__100.jpg",
        },
        user_id="user-1",
        job_id="job-1",
        job_mode=routes_premium_jobs.AUDIT_SINGLE_JOB_MODE,
    )
    # wo20260822C: canonical storage — legacy input aliased to back_flat.
    assert keys == {"back_flat": "uploads/user-1/job-1/title__back_cover__100.jpg"}

    with pytest.raises(HTTPException) as too_many:
        routes_premium_jobs._validate_finalize_image_keys(
            {
                "front_cover": "uploads/user-1/job-1/title__front_cover__100.jpg",
                "back_cover": "uploads/user-1/job-1/title__back_cover__100.jpg",
            },
            user_id="user-1",
            job_id="job-1",
            job_mode=routes_premium_jobs.AUDIT_SINGLE_JOB_MODE,
        )
    assert too_many.value.status_code == 400
    assert "exactly one flat cover" in str(too_many.value.detail)

    with pytest.raises(HTTPException) as angled:
        routes_premium_jobs._validate_finalize_image_keys(
            {
                "angled_front": "uploads/user-1/job-1/title__angled_front__100.jpg",
            },
            user_id="user-1",
            job_id="job-1",
            job_mode=routes_premium_jobs.AUDIT_SINGLE_JOB_MODE,
        )
    # wo20260822C: the flat-cover allowlist comes from audit_single_v1, so an
    # angled slot is rejected as not-in-plan rather than by cardinality.
    assert angled.value.status_code == 400
    assert "Unknown slots" in str(angled.value.detail)


def test_pipeline_action_defaults_and_rejects_grading_for_single_audit() -> None:
    assert (
        routes_premium_jobs._validate_pipeline_action(
            None,
            routes_premium_jobs.PREMIUM_JOB_MODE,
        )
        == "grading"
    )
    assert (
        routes_premium_jobs._validate_pipeline_action(
            None,
            routes_premium_jobs.AUDIT_SINGLE_JOB_MODE,
        )
        == "auditing"
    )
    with pytest.raises(HTTPException) as wrong_action:
        routes_premium_jobs._validate_pipeline_action(
            "grading",
            routes_premium_jobs.AUDIT_SINGLE_JOB_MODE,
        )
    assert wrong_action.value.status_code == 400
    assert "audit_single jobs must use" in str(wrong_action.value.detail)


def test_validate_upload_key_rejects_unsafe_or_non_upload_paths() -> None:
    for key in [
        "../front.jpg",
        "results/user-1/job-1/final_result.json",
        "uploads/user-1/../job-1/front.jpg",
        "uploads/user-1/job-1",
    ]:
        with pytest.raises(HTTPException):
            routes_premium_jobs._validate_upload_key(key)

    assert (
        routes_premium_jobs._validate_upload_key("uploads/user-1/job-1/front.jpg")
        == "uploads/user-1/job-1/front.jpg"
    )


def test_validate_dev_upload_body_rejects_bad_content_cleanly() -> None:
    with pytest.raises(HTTPException) as empty:
        routes_premium_jobs._validate_dev_upload_body(b"", "image/jpeg", "0")
    assert empty.value.status_code == 400

    with pytest.raises(HTTPException) as wrong_type:
        routes_premium_jobs._validate_dev_upload_body(b"not an image", "text/plain", None)
    assert wrong_type.value.status_code == 415

    with pytest.raises(HTTPException) as invalid_image:
        routes_premium_jobs._validate_dev_upload_body(b"not an image", "image/jpeg", None)
    assert invalid_image.value.status_code == 400

    with pytest.raises(HTTPException) as too_large:
        routes_premium_jobs._validate_dev_upload_body(
            b"1",
            "image/jpeg",
            str(routes_premium_jobs.MAX_DEV_UPLOAD_BYTES + 1),
        )
    assert too_large.value.status_code == 413

    routes_premium_jobs._validate_dev_upload_body(_png_bytes(), "image/png", None)


@pytest.mark.asyncio
async def test_get_job_image_uses_shared_upload_loader(monkeypatch) -> None:
    image_key = "uploads/user-1/job-1/title__front_cover__100.jpg"
    payload = _png_bytes()

    monkeypatch.setattr(
        routes_premium_jobs.job_store,
        "get_job",
        lambda _job_id: {
            "user_id": "user-1",
            "image_s3_keys_json": f'{{"front_cover": "{image_key}"}}',
        },
    )

    def fake_load_job_image_bytes(key: str) -> bytes:
        assert key == image_key
        return payload

    monkeypatch.setattr(
        routes_premium_jobs,
        "_load_job_image_bytes",
        fake_load_job_image_bytes,
    )

    response = await routes_premium_jobs.get_job_image(
        "job-1",
        "front_cover",
        include_dev_all_users=False,
        user={"user_id": "user-1"},
        x_user_id=None,
    )

    assert response.body == payload
    assert response.media_type == "image/jpeg"


@pytest.mark.asyncio
async def test_get_uploaded_object_uses_key_without_job_store(monkeypatch) -> None:
    image_key = "uploads/user-1/job-1/title__back_cover__100.jpg"
    payload = _png_bytes()

    def fake_load_job_image_bytes(key: str) -> bytes:
        assert key == image_key
        return payload

    monkeypatch.setattr(
        routes_premium_jobs,
        "_load_job_image_bytes",
        fake_load_job_image_bytes,
    )

    response = await routes_premium_jobs.get_uploaded_object(
        image_key,
        user={"user_id": "user-1"},
        x_user_id=None,
    )

    assert response.body == payload
    assert response.media_type == "image/jpeg"

    with pytest.raises(HTTPException) as wrong_user:
        await routes_premium_jobs.get_uploaded_object(
            image_key,
            user={"user_id": "other-user"},
            x_user_id=None,
        )
    assert wrong_user.value.status_code == 404


@pytest.mark.asyncio
async def test_get_job_import_history_returns_audit_and_premium_upload_keys(monkeypatch) -> None:
    audit_key = (
        "uploads/user-1/job-a/"
        "2019_01_27_13_19_41_unknown_75f91e81ad3d_#unknown_issue__front_cover__1781301915.jpg"
    )
    premium_key = "uploads/user-1/job-b/title__front_cover__100.jpg"
    jobs = {
        "job-a": {
            "job_id": "job-a",
            "user_id": "user-1",
            "status_final": job_store.FinalStatus.FINAL_COMPLETE,
            "image_s3_keys_json": json.dumps({"front_cover": audit_key}),
            "local_summary_json": json.dumps({
                "cover_import_source_refs": {
                    "front_cover": {
                        "relative_path": "v2_highres_singles/singles/batman-118/unknown-a.jpg",
                        "original_filename": "unknown-a.jpg",
                        "sha256": "75f91e81ad3d0000000000000000000000000000000000000000000000000000",
                        "size_bytes": 123,
                        "mime_type": "image/jpeg",
                        "side": "front",
                    },
                },
            }),
            "pipeline_version": "audit_single_bulk_import_v1",
            "job_mode": routes_premium_jobs.AUDIT_SINGLE_JOB_MODE,
            "pipeline_action": "auditing",
            "created_at": "10",
            "updated_at": "20",
        },
        "job-b": {
            "job_id": "job-b",
            "user_id": "user-1",
            "status_final": job_store.FinalStatus.FINAL_COMPLETE,
            "image_s3_keys_json": json.dumps({"front_cover": premium_key}),
            "local_summary_json": json.dumps({
                "cover_import_source_refs": {
                    "front_cover": {
                        "relative_path": "comic_scraper_2026_7_17/title_front.jpg",
                        "original_filename": "title_front.jpg",
                        "sha256": "aa" * 32,
                    },
                },
            }),
            "pipeline_version": "premium_v1",
            "job_mode": routes_premium_jobs.PREMIUM_JOB_MODE,
            "pipeline_action": "grading",
            "created_at": "11",
            "updated_at": "21",
        },
        "job-c": {
            "job_id": "job-c",
            "user_id": "user-1",
            "status_final": job_store.FinalStatus.FINAL_FAILED,
            "image_s3_keys_json": "{}",
            "pipeline_version": "audit_single_bulk_import_v1",
            "job_mode": routes_premium_jobs.AUDIT_SINGLE_JOB_MODE,
            "pipeline_action": "auditing",
            "created_at": "12",
            "updated_at": "22",
        },
    }

    monkeypatch.setattr(
        routes_premium_jobs.job_store,
        "list_user_jobs",
        lambda user_id, limit: ["job-a", "job-b", "job-c"],
    )
    monkeypatch.setattr(
        routes_premium_jobs.job_store,
        "get_job",
        lambda job_id: jobs[job_id],
    )

    response = await routes_premium_jobs.get_job_import_history(
        limit=100,
        include_dev_all_users=False,
        user={"user_id": "user-1"},
        x_user_id=None,
    )

    assert [item.job_id for item in response.items] == ["job-b", "job-a"]
    assert response.items[0].source_image_refs["front_cover"].relative_path == (
        "comic_scraper_2026_7_17/title_front.jpg"
    )
    assert response.items[0].source_image_refs["front_cover"].sha256 == "aa" * 32
    assert response.items[1].image_s3_keys == {"front_cover": audit_key}
    assert response.items[1].source_image_refs["front_cover"].relative_path == (
        "v2_highres_singles/singles/batman-118/unknown-a.jpg"
    )
    assert response.items[1].source_image_refs["front_cover"].sha256 == (
        "75f91e81ad3d0000000000000000000000000000000000000000000000000000"
    )


def test_job_import_history_entry_falls_back_to_comic_title_source_ref() -> None:
    image_key = (
        "uploads/user-1/job-old/"
        "comic_scraper_2026_6_13_comedy_comics_1948_marvel__#unknown_issue__front_cover__1781997930.jpg"
    )
    entry = routes_premium_jobs._job_import_history_entry({
        "job_id": "job-old",
        "user_id": "user-1",
        "status_final": job_store.FinalStatus.FINAL_COMPLETE,
        "image_s3_keys_json": json.dumps({"front_cover": image_key}),
        "comic_title": "comic scraper 2026 6 13 comedy comics 1948 marvel 3 gd 1 8 41",
        "pipeline_version": "audit_single_bulk_import_v1",
        "job_mode": routes_premium_jobs.AUDIT_SINGLE_JOB_MODE,
        "pipeline_action": "auditing",
        "created_at": "10",
        "updated_at": "20",
    })

    assert entry is not None
    assert entry.source_image_refs["front_cover"].relative_path == (
        "comic scraper 2026 6 13 comedy comics 1948 marvel 3 gd 1 8 41"
    )
    assert entry.source_image_refs["front_cover"].s3_key == image_key


@pytest.mark.asyncio
async def test_get_job_import_ready_results_returns_projected_audit_results(monkeypatch) -> None:
    user_1_key = "uploads/user-1/job-a/title__front_cover__100.jpg"
    user_2_key = "uploads/user-2/job-b/title__front_cover__100.jpg"
    records = [
        {
            "job_id": "job-a",
            "user_id": "user-1",
            "status_final": job_store.FinalStatus.FINAL_COMPLETE,
            "stage_final": "complete",
            "progress_final": "100",
            "image_s3_keys_json": json.dumps({"front_cover": user_1_key}),
            "result_s3_key": "results/user-1/job-a/final_result.json",
            "pipeline_version": "audit_single_bulk_import_v1",
            "job_mode": routes_premium_jobs.AUDIT_SINGLE_JOB_MODE,
            "pipeline_action": "auditing",
            "created_at": "30",
            "updated_at": "31",
        },
        {
            "job_id": "job-b",
            "user_id": "user-2",
            "status_final": job_store.FinalStatus.FINAL_COMPLETE,
            "stage_final": "complete",
            "progress_final": "100",
            "image_s3_keys_json": json.dumps({"front_cover": user_2_key}),
            "result_s3_key": "results/user-2/job-b/final_result.json",
            "pipeline_version": "audit_single_bulk_import_v1",
            "job_mode": routes_premium_jobs.AUDIT_SINGLE_JOB_MODE,
            "pipeline_action": "auditing",
            "created_at": "20",
            "updated_at": "21",
        },
        {
            "job_id": "job-c",
            "user_id": "user-2",
            "status_final": job_store.FinalStatus.FINAL_COMPLETE,
            "stage_final": "complete",
            "progress_final": "100",
            "image_s3_keys_json": json.dumps({"front_cover": "uploads/user-2/job-c/title.jpg"}),
            "result_s3_key": "results/user-2/job-c/final_result.json",
            "pipeline_version": "premium_v1",
            "job_mode": routes_premium_jobs.PREMIUM_JOB_MODE,
            "pipeline_action": "grading",
            "created_at": "40",
            "updated_at": "41",
        },
    ]

    monkeypatch.setattr(
        routes_premium_jobs.job_store,
        "list_recent_jobs",
        lambda limit, status_final=None: [
            record for record in records
            if status_final is None or record.get("status_final") == status_final
        ],
    )
    monkeypatch.setattr(routes_premium_jobs, "dev_auth_fallbacks_allowed", lambda: True)
    monkeypatch.setattr(routes_premium_jobs, "x_user_id_allowed", lambda: True)
    monkeypatch.setattr(
        routes_premium_jobs.s3_client,
        "load_result",
        lambda user_id, job_id: {
            "job_id": job_id,
            "user_id": user_id,
            "defects": [],
            **(
                {"grade_scope": "full_book", "grading_status": "pending_audit"}
                if job_id == "job-c"
                else {}
            ),
        },
    )
    monkeypatch.setattr(routes_premium_jobs, "project_premium_payload", lambda raw: raw)

    response = await routes_premium_jobs.get_job_import_ready_results(
        limit=10,
        include_dev_all_users=True,
        exclude_audited=False,
        user={"user_id": "user-1"},
        x_user_id=None,
    )

    assert [item.job_id for item in response.items] == ["job-c", "job-a", "job-b"]
    assert response.items[0].final_result == {
        "job_id": "job-c",
        "user_id": "user-2",
        "defects": [],
        "grade_scope": "full_book",
        "grading_status": "pending_audit",
    }
    assert response.items[2].image_s3_keys == {"front_cover": user_2_key}


@pytest.mark.asyncio
async def test_get_job_import_ready_results_rejects_non_pending_premium_result(
    monkeypatch,
) -> None:
    record = {
        "job_id": "job-confirmed",
        "user_id": "user-1",
        "status_final": job_store.FinalStatus.FINAL_COMPLETE,
        "stage_final": "complete",
        "progress_final": "100",
        "image_s3_keys_json": json.dumps(
            {"front_cover": "uploads/user-1/job-confirmed/front.jpg"}
        ),
        "result_s3_key": "results/user-1/job-confirmed/final_result.json",
        "pipeline_version": "premium_v1",
        "job_mode": routes_premium_jobs.PREMIUM_JOB_MODE,
        "pipeline_action": "grading",
        "created_at": "30",
        "updated_at": "31",
    }
    monkeypatch.setattr(
        routes_premium_jobs.job_store,
        "list_recent_jobs",
        lambda limit, status_final=None: [record],
    )
    monkeypatch.setattr(routes_premium_jobs, "dev_auth_fallbacks_allowed", lambda: True)
    monkeypatch.setattr(routes_premium_jobs, "x_user_id_allowed", lambda: True)
    monkeypatch.setattr(
        routes_premium_jobs.s3_client,
        "load_result",
        lambda user_id, job_id: {
            "job_id": job_id,
            "grade_scope": "full_book",
            "grading_status": "confirmed",
        },
    )
    monkeypatch.setattr(routes_premium_jobs, "project_premium_payload", lambda raw: raw)

    response = await routes_premium_jobs.get_job_import_ready_results(
        limit=10,
        include_dev_all_users=True,
        exclude_audited=False,
        user={"user_id": "user-1"},
        x_user_id=None,
    )

    assert response.items == []


@pytest.mark.asyncio
async def test_get_job_import_ready_results_requires_every_expected_cover_session(
    monkeypatch,
) -> None:
    def record(job_id: str, created_at: int) -> dict:
        return {
            "job_id": job_id,
            "user_id": "user-1",
            "status_final": job_store.FinalStatus.FINAL_COMPLETE,
            "stage_final": "complete",
            "progress_final": "100",
            "image_s3_keys_json": json.dumps(
                {
                    "front_cover": f"uploads/user-1/{job_id}/front.jpg",
                    "back_cover": f"uploads/user-1/{job_id}/back.jpg",
                }
            ),
            "result_s3_key": f"results/user-1/{job_id}/final_result.json",
            "pipeline_version": "premium_v1",
            "job_mode": routes_premium_jobs.PREMIUM_JOB_MODE,
            "pipeline_action": "grading",
            "created_at": str(created_at),
            "updated_at": str(created_at),
        }

    partial = record("job-partial", 30)
    audited = record("job-audited", 20)
    older = record("job-older", 10)
    records = [partial, audited, older]
    monkeypatch.setattr(
        routes_premium_jobs.job_store,
        "list_recent_jobs",
        lambda limit, status_final=None: records,
    )
    monkeypatch.setattr(routes_premium_jobs, "dev_auth_fallbacks_allowed", lambda: True)
    monkeypatch.setattr(routes_premium_jobs, "x_user_id_allowed", lambda: True)
    monkeypatch.setattr(
        routes_premium_jobs,
        "_load_audited_session_ids",
        lambda db, jobs: {
            "audit:job-partial:back_flat",
            "audit:job-audited:front_flat",
            "audit:job-audited:back_flat",
        },
    )
    monkeypatch.setattr(
        routes_premium_jobs.s3_client,
        "load_result",
        lambda user_id, job_id: {
            "job_id": job_id,
            "grade_scope": "full_book",
            "grading_status": "pending_audit",
        },
    )
    monkeypatch.setattr(routes_premium_jobs, "project_premium_payload", lambda raw: raw)

    response = await routes_premium_jobs.get_job_import_ready_results(
        limit=1,
        include_dev_all_users=True,
        exclude_audited=True,
        user={"user_id": "user-1"},
        x_user_id=None,
        db=object(),
    )

    assert [item.job_id for item in response.items] == ["job-partial"]


@pytest.mark.asyncio
async def test_get_job_import_ready_results_applies_limit_after_audit_filter(
    monkeypatch,
) -> None:
    def record(job_id: str, created_at: int) -> dict:
        return {
            "job_id": job_id,
            "user_id": "user-1",
            "status_final": job_store.FinalStatus.FINAL_COMPLETE,
            "stage_final": "complete",
            "progress_final": "100",
            "image_s3_keys_json": json.dumps(
                {
                    "front_cover": f"uploads/user-1/{job_id}/front.jpg",
                    "back_cover": f"uploads/user-1/{job_id}/back.jpg",
                }
            ),
            "result_s3_key": f"results/user-1/{job_id}/final_result.json",
            "pipeline_version": "premium_v1",
            "job_mode": routes_premium_jobs.PREMIUM_JOB_MODE,
            "pipeline_action": "grading",
            "created_at": str(created_at),
            "updated_at": str(created_at),
        }

    newest = record("job-newest", 30)
    middle = record("job-middle", 20)
    older = record("job-older", 10)
    records = [newest, middle, older]
    monkeypatch.setattr(
        routes_premium_jobs.job_store,
        "list_recent_jobs",
        lambda limit, status_final=None: records,
    )
    monkeypatch.setattr(routes_premium_jobs, "dev_auth_fallbacks_allowed", lambda: True)
    monkeypatch.setattr(routes_premium_jobs, "x_user_id_allowed", lambda: True)
    monkeypatch.setattr(
        routes_premium_jobs,
        "_load_audited_session_ids",
        lambda db, jobs: {
            "audit:job-newest:front_flat",
            "audit:job-newest:back_flat",
            "audit:job-middle:front_flat",
            "audit:job-middle:back_flat",
        },
    )
    monkeypatch.setattr(
        routes_premium_jobs.s3_client,
        "load_result",
        lambda user_id, job_id: {
            "job_id": job_id,
            "grade_scope": "full_book",
            "grading_status": "pending_audit",
        },
    )
    monkeypatch.setattr(routes_premium_jobs, "project_premium_payload", lambda raw: raw)

    response = await routes_premium_jobs.get_job_import_ready_results(
        limit=1,
        include_dev_all_users=True,
        exclude_audited=True,
        user={"user_id": "user-1"},
        x_user_id=None,
        db=object(),
    )

    assert [item.job_id for item in response.items] == ["job-older"]


@pytest.mark.asyncio
async def test_get_job_status_surfaces_identity_and_slab_metadata(monkeypatch) -> None:
    """WO-2026-07-17-A: GET /jobs/{job_id} must carry identity + slab_metadata
    (incl. cert_no, grade, page_quality, restoration, rejected_cert_candidates)
    through to the PWA when the intake stages populated them."""
    from app.models.premium import (
        ComicIssueIdentity,
        IdentitySource,
        PremiumGradeResult,
        PressingAnalysis,
        SlabMetadata,
    )

    result = PremiumGradeResult(
        comic_id="job-identity-1",
        current_grade="9.0",
        potential_grade="9.2",
        identity=ComicIssueIdentity(
            series_name="Action Comics",
            issue_number="1",
            publisher="DC Comics",
            year=1938,
            source=IdentitySource.LABEL_OCR,
        ),
        slab_metadata=SlabMetadata(
            is_slabbed=True,
            cert_no="1234567890",
            label_grade="9.8",
            label_page_quality="white",
            label_restoration="none",
            rejected_cert_candidates=["0000000001"],
        ),
        pressing=PressingAnalysis(),
    )
    raw_payload = result.model_dump(mode="json")

    job = {
        "job_id": "job-identity-1",
        "user_id": "user-1",
        "status_final": job_store.FinalStatus.FINAL_COMPLETE,
        "stage_final": "complete",
        "progress_final": "100",
        "image_s3_keys_json": json.dumps(
            {"front_cover": "uploads/user-1/job-identity-1/front.jpg"}
        ),
        "result_s3_key": "results/user-1/job-identity-1/final_result.json",
        "pipeline_version": "premium_v1",
        "job_mode": routes_premium_jobs.PREMIUM_JOB_MODE,
        "pipeline_action": "grading",
        "created_at": "10",
        "updated_at": "20",
    }

    monkeypatch.setattr(routes_premium_jobs.job_store, "get_job", lambda job_id: job)
    monkeypatch.setattr(
        routes_premium_jobs.s3_client,
        "load_result",
        lambda user_id, job_id: raw_payload,
    )

    response = await routes_premium_jobs.get_job_status(
        "job-identity-1",
        user={"user_id": "user-1"},
        x_user_id=None,
    )

    identity = response.final_result["metadata"]["identity"]
    assert identity["series_name"] == "Action Comics"
    assert identity["issue_number"] == "1"
    assert identity["source"] == "label_ocr"
    slab = response.final_result["metadata"]["slab_metadata"]
    assert slab["cert_no"] == "1234567890"
    assert slab["label_grade"] == "9.8"
    assert slab["label_page_quality"] == "white"
    assert slab["label_restoration"] == "none"
    assert slab["rejected_cert_candidates"] == ["0000000001"]


@pytest.mark.asyncio
async def test_get_job_status_identity_and_slab_metadata_null_when_absent(monkeypatch) -> None:
    """Flags off / stages never ran: fields must be null, not just missing —
    and the rest of the payload stays byte-identical."""
    from app.models.premium import PremiumGradeResult, PressingAnalysis

    result = PremiumGradeResult(
        comic_id="job-no-identity-1",
        current_grade="9.0",
        potential_grade="9.2",
        pressing=PressingAnalysis(),
    )
    raw_payload = result.model_dump(mode="json")

    job = {
        "job_id": "job-no-identity-1",
        "user_id": "user-1",
        "status_final": job_store.FinalStatus.FINAL_COMPLETE,
        "stage_final": "complete",
        "progress_final": "100",
        "image_s3_keys_json": json.dumps(
            {"front_cover": "uploads/user-1/job-no-identity-1/front.jpg"}
        ),
        "result_s3_key": "results/user-1/job-no-identity-1/final_result.json",
        "pipeline_version": "premium_v1",
        "job_mode": routes_premium_jobs.PREMIUM_JOB_MODE,
        "pipeline_action": "grading",
        "created_at": "10",
        "updated_at": "20",
    }

    monkeypatch.setattr(routes_premium_jobs.job_store, "get_job", lambda job_id: job)
    monkeypatch.setattr(
        routes_premium_jobs.s3_client,
        "load_result",
        lambda user_id, job_id: raw_payload,
    )

    response = await routes_premium_jobs.get_job_status(
        "job-no-identity-1",
        user={"user_id": "user-1"},
        x_user_id=None,
    )

    assert response.final_result["metadata"]["identity"] is None
    assert response.final_result["metadata"]["slab_metadata"] is None
    assert response.final_result["metadata"]["cover_identity_evidence"] is None
    assert response.final_result["metadata"]["identity_match_verdict"] is None


@pytest.mark.asyncio
async def test_get_job_import_ready_results_surfaces_identity_and_slab_metadata(
    monkeypatch,
) -> None:
    """WO-2026-07-17-A: GET /jobs/import-ready-results (the audit-recovery
    endpoint the PWA bulk-import flow polls) must carry the same
    identity/slab_metadata as GET /jobs/{job_id}."""
    from app.models.premium import (
        ComicIssueIdentity,
        IdentitySource,
        PremiumGradeResult,
        PressingAnalysis,
        SlabMetadata,
    )

    result = PremiumGradeResult(
        comic_id="job-ready-identity",
        current_grade="9.0",
        potential_grade="9.2",
        identity=ComicIssueIdentity(
            series_name="Amazing Spider-Man",
            issue_number="300",
            source=IdentitySource.COVER_OCR,
        ),
        slab_metadata=SlabMetadata(is_slabbed=True, cert_no="9876543210"),
        pressing=PressingAnalysis(),
    )
    raw_payload = result.model_dump(mode="json")

    record = {
        "job_id": "job-ready-identity",
        "user_id": "user-1",
        "status_final": job_store.FinalStatus.FINAL_COMPLETE,
        "stage_final": "complete",
        "progress_final": "100",
        "image_s3_keys_json": json.dumps(
            {"front_cover": "uploads/user-1/job-ready-identity/front.jpg"}
        ),
        "result_s3_key": "results/user-1/job-ready-identity/final_result.json",
        "pipeline_version": "audit_single_bulk_import_v1",
        "job_mode": routes_premium_jobs.AUDIT_SINGLE_JOB_MODE,
        "pipeline_action": "auditing",
        "created_at": "30",
        "updated_at": "31",
    }

    monkeypatch.setattr(
        routes_premium_jobs.job_store,
        "list_recent_jobs",
        lambda limit, status_final=None: [record],
    )
    monkeypatch.setattr(routes_premium_jobs, "dev_auth_fallbacks_allowed", lambda: True)
    monkeypatch.setattr(routes_premium_jobs, "x_user_id_allowed", lambda: True)
    monkeypatch.setattr(
        routes_premium_jobs.s3_client,
        "load_result",
        lambda user_id, job_id: raw_payload,
    )

    response = await routes_premium_jobs.get_job_import_ready_results(
        limit=10,
        include_dev_all_users=True,
        exclude_audited=False,
        user={"user_id": "user-1"},
        x_user_id=None,
    )

    assert len(response.items) == 1
    identity = response.items[0].final_result["metadata"]["identity"]
    assert identity["series_name"] == "Amazing Spider-Man"
    slab = response.items[0].final_result["metadata"]["slab_metadata"]
    assert slab["cert_no"] == "9876543210"


@pytest.mark.asyncio
async def test_get_job_import_history_can_include_dev_all_user_records(monkeypatch) -> None:
    user_1_key = (
        "uploads/user-1/job-a/"
        "2019_06_01_21_10_02_unknown_499319fc6104_#unknown_issue__front_cover__1781301915.jpg"
    )
    user_2_key = (
        "uploads/user-2/job-b/"
        "2019_06_01_21_05_59_unknown_1bf4d1763a5f_#unknown_issue__front_cover__1781301915.jpg"
    )
    records = [
        {
            "job_id": "job-a",
            "user_id": "user-1",
            "status_final": job_store.FinalStatus.FINAL_COMPLETE,
            "image_s3_keys_json": json.dumps({"front_cover": user_1_key}),
            "pipeline_version": "audit_single_bulk_import_v1",
            "job_mode": routes_premium_jobs.AUDIT_SINGLE_JOB_MODE,
            "created_at": "30",
            "updated_at": "31",
        },
        {
            "job_id": "job-b",
            "user_id": "user-2",
            "status_final": job_store.FinalStatus.FINAL_COMPLETE,
            "image_s3_keys_json": json.dumps({"front_cover": user_2_key}),
            "pipeline_version": "audit_single_bulk_import_v1",
            "job_mode": routes_premium_jobs.AUDIT_SINGLE_JOB_MODE,
            "created_at": "20",
            "updated_at": "21",
        },
    ]

    monkeypatch.setattr(
        routes_premium_jobs.job_store,
        "list_recent_jobs",
        lambda limit: records,
    )
    monkeypatch.setattr(routes_premium_jobs, "dev_auth_fallbacks_allowed", lambda: True)
    monkeypatch.setattr(routes_premium_jobs, "x_user_id_allowed", lambda: True)

    response = await routes_premium_jobs.get_job_import_history(
        limit=100,
        include_dev_all_users=True,
        user={"user_id": "user-1"},
        x_user_id=None,
    )

    assert [item.job_id for item in response.items] == ["job-a", "job-b"]
    assert response.items[0].image_s3_keys == {"front_cover": user_1_key}
    assert response.items[1].image_s3_keys == {"front_cover": user_2_key}


@pytest.mark.asyncio
async def test_get_job_import_history_applies_limit_after_mode_filter(monkeypatch) -> None:
    records = [
        {
            "job_id": "unsupported-newest",
            "user_id": "user-1",
            "job_mode": "unrelated_mode",
            "updated_at": "30",
        },
        {
            "job_id": "import-older",
            "user_id": "user-1",
            "status_final": job_store.FinalStatus.FINAL_COMPLETE,
            "image_s3_keys_json": json.dumps(
                {"front_cover": "uploads/user-1/import-older/front.jpg"}
            ),
            "pipeline_version": "premium_v1",
            "job_mode": routes_premium_jobs.PREMIUM_JOB_MODE,
            "pipeline_action": "grading",
            "created_at": "20",
            "updated_at": "20",
        },
    ]
    monkeypatch.setattr(
        routes_premium_jobs.job_store,
        "list_recent_jobs",
        lambda limit: records[:limit],
    )
    monkeypatch.setattr(routes_premium_jobs, "dev_auth_fallbacks_allowed", lambda: True)
    monkeypatch.setattr(routes_premium_jobs, "x_user_id_allowed", lambda: True)

    response = await routes_premium_jobs.get_job_import_history(
        limit=1,
        include_dev_all_users=True,
        user={"user_id": "user-1"},
        x_user_id=None,
    )

    assert [item.job_id for item in response.items] == ["import-older"]


@pytest.mark.asyncio
async def test_get_job_image_dev_all_users_supports_audit_ready_jobs(monkeypatch) -> None:
    audit_key = "uploads/user-2/job-a/title__front_cover__100.jpg"
    premium_key = "uploads/user-2/job-b/title__front_cover__100.jpg"
    jobs = {
        "job-a": {
            "job_id": "job-a",
            "user_id": "user-2",
            "image_s3_keys_json": json.dumps({"front_cover": audit_key}),
            "pipeline_version": "audit_single_bulk_import_v1",
            "job_mode": routes_premium_jobs.AUDIT_SINGLE_JOB_MODE,
        },
        "job-b": {
            "job_id": "job-b",
            "user_id": "user-2",
            "status_final": job_store.FinalStatus.FINAL_COMPLETE,
            "image_s3_keys_json": json.dumps({"front_cover": premium_key}),
            "pipeline_version": "premium_v1",
            "job_mode": routes_premium_jobs.PREMIUM_JOB_MODE,
            "pipeline_action": "grading",
        },
    }
    payload = _png_bytes()

    monkeypatch.setattr(routes_premium_jobs.job_store, "get_job", lambda job_id: jobs[job_id])
    monkeypatch.setattr(routes_premium_jobs, "dev_auth_fallbacks_allowed", lambda: True)
    monkeypatch.setattr(routes_premium_jobs, "x_user_id_allowed", lambda: True)
    monkeypatch.setattr(routes_premium_jobs, "_load_job_image_bytes", lambda _key: payload)

    response = await routes_premium_jobs.get_job_image(
        "job-a",
        "front_cover",
        include_dev_all_users=True,
        user={"user_id": "user-1"},
        x_user_id=None,
    )

    assert response.body == payload

    premium_response = await routes_premium_jobs.get_job_image(
        "job-b",
        "front_cover",
        include_dev_all_users=True,
        user={"user_id": "user-1"},
        x_user_id=None,
    )
    assert premium_response.body == payload


@pytest.mark.asyncio
async def test_finalization_persists_job_scoped_openrouter_usage(monkeypatch, tmp_path) -> None:
    from app.harness import agents

    job_id = "usage-telemetry-job"
    user_id = "user-1"
    saved: dict[str, object] = {}

    monkeypatch.setattr(job_store, "_get_redis", lambda: None)
    job_store._mem_store.clear()
    usage_path = tmp_path / "openrouter_usage.jsonl"
    monkeypatch.setenv("PREMIUM_OPENROUTER_USAGE_JSONL", str(usage_path))
    job_store.create_job(job_id=job_id, user_id=user_id)

    async def fake_run_finalization(_job_id: str, _user_id: str):
        agents._write_openrouter_usage_row(
            model="qwen/model",
            response_payload={
                "model": "qwen/model",
                "id": "response-1",
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 20,
                    "cost": 0.01,
                },
            },
            latency_ms=1000,
        )
        agents._write_openrouter_usage_row(
            model="anthropic/model",
            response_payload={
                "model": "anthropic/model",
                "id": "response-2",
                "usage": {
                    "prompt_tokens": 50,
                    "completion_tokens": 10,
                    "cost": 0.02,
                },
            },
            latency_ms=2000,
            attempts=2,
            retry_sleep_ms=500,
        )
        return {"telemetry_snapshot": {"vlm_calls": 2}}

    def fake_save_result(_user_id: str, _job_id: str, result: dict) -> str:
        saved.update(result)
        return f"results/{_user_id}/{_job_id}/final_result.json"

    monkeypatch.setattr(premium_vlm_worker, "_run_finalization", fake_run_finalization)
    monkeypatch.setattr(premium_vlm_worker, "_persist_provisional_grade_record", lambda **_: None)
    monkeypatch.setattr(premium_vlm_worker.s3_client, "save_result", fake_save_result)

    await premium_vlm_worker.run_finalization_worker(job_id, user_id)

    usage = saved["telemetry_snapshot"]["openrouter_usage"]
    assert usage["calls"] == 2
    assert usage["attempts"] == 3
    assert usage["retries"] == 1
    assert usage["failures"] == 0
    assert usage["cost_usd"] == pytest.approx(0.03)
    assert usage["cost_telemetry_complete"] is True
    assert usage["models"]["anthropic/model"]["calls"] == 1

    job = job_store.get_job(job_id) or {}
    assert job["status_final"] == job_store.FinalStatus.FINAL_COMPLETE
    persisted_usage = json.loads(job["openrouter_usage_json"])
    assert persisted_usage["job_id"] == job_id
    assert persisted_usage["cost_usd"] == pytest.approx(0.03)
    usage_rows = [json.loads(line) for line in usage_path.read_text().splitlines()]
    assert {row["job_id"] for row in usage_rows} == {job_id}
    assert {row["user_id"] for row in usage_rows} == {user_id}


@pytest.mark.asyncio
async def test_openrouter_job_budget_fails_before_excess_http_attempt(monkeypatch) -> None:
    from app.harness.usage_context import (
        OpenRouterJobBudgetExceeded,
        begin_openrouter_usage,
        end_openrouter_usage,
        reserve_openrouter_attempt,
    )

    monkeypatch.setenv("PREMIUM_MAX_OPENROUTER_ATTEMPTS_PER_JOB", "2")
    token, usage_run = begin_openrouter_usage("budget-job", "user-1")
    try:
        await reserve_openrouter_attempt()
        await reserve_openrouter_attempt()
        with pytest.raises(OpenRouterJobBudgetExceeded):
            await reserve_openrouter_attempt()
        snapshot = usage_run.snapshot()
    finally:
        end_openrouter_usage(token)

    assert snapshot["attempts"] == 2
    assert snapshot["max_attempts"] == 2
    assert snapshot["budget_exhausted"] is True


@pytest.mark.asyncio
async def test_openrouter_budget_bypasses_describe_fallbacks(monkeypatch) -> None:
    from app.harness import agents
    from app.harness.crop_service import CropArtifact
    from app.harness.usage_context import OpenRouterJobBudgetExceeded
    from app.models.premium import ViewSlot

    async def exhausted_call(**_kwargs):
        raise OpenRouterJobBudgetExceeded("test hard stop")

    monkeypatch.setattr(agents, "_openrouter_call", exhausted_call)
    describe_agent = agents.VlmDescribeAgent(
        describe_classes={"tear_chip"},
        api_key="test-key",
        fallback_models=["fallback/model"],
    )
    crop = CropArtifact(
        key="budget-crop",
        image=Image.new("RGB", (64, 64), "white"),
        image_width=64,
        image_height=64,
        crop_xyxy=[0, 0, 64, 64],
        context_ratio=0.0,
        view=ViewSlot.FRONT_FLAT,
    )

    with pytest.raises(OpenRouterJobBudgetExceeded):
        await describe_agent.describe(crop, "tear_chip")


@pytest.mark.asyncio
async def test_terminal_finalization_failure_persists_raw_intake_evidence(
    monkeypatch,
) -> None:
    job_id = "failed-slab-intake-evidence"
    user_id = "user-1"
    comic_id = f"bulk:{job_id}"

    monkeypatch.setattr(job_store, "_get_redis", lambda: None)
    job_store._mem_store.clear()
    job_store.create_job(job_id=job_id, user_id=user_id)
    session = premium_vlm_worker.premium_pipeline.get_or_create_session(comic_id)
    session.update(
        {
            "intake_book_format": "slab",
            "intake_route_source": "unified_vlm",
            "intake_evidence_by_view": {
                "front_flat": {
                    "book_format": "slab",
                    "grade": None,
                    "raw_payload": {
                        "fields": {
                            "grade": {"text": ".5", "confidence": 0.95}
                        }
                    },
                    "rejection_reasons": ["noncanonical_grade_token:.5"],
                }
            },
            "slab_metadata": {"is_slabbed": True, "label_grade": None},
            "views": {
                "front_flat": {
                    "original_filename": "Amazing_Fantasy_15_CGC_0.5_front.jpg"
                }
            },
        }
    )

    async def fail_finalization(_job_id: str, _user_id: str):
        raise ValueError("missing slab grade")

    monkeypatch.setattr(
        premium_vlm_worker,
        "_run_finalization",
        fail_finalization,
    )

    try:
        await premium_vlm_worker.run_finalization_worker(job_id, user_id)
    finally:
        premium_pipeline_module._sessions.pop(comic_id, None)

    job = job_store.get_job(job_id) or {}
    evidence = json.loads(job["intake_failure_evidence_json"])
    assert evidence["schema_version"] == "intake_failure_evidence.v1"
    assert evidence["intake_book_format"] == "slab"
    assert evidence["intake_evidence_by_view"]["front_flat"]["raw_payload"][
        "fields"
    ]["grade"] == {"text": ".5", "confidence": 0.95}
    assert evidence["original_filenames_by_view"] == {
        "front_flat": "Amazing_Fantasy_15_CGC_0.5_front.jpg"
    }


@pytest.mark.asyncio
async def test_finalization_retries_empty_usable_views_before_failing(monkeypatch) -> None:
    job_id = "retry-empty-views"
    user_id = "user-1"
    front_key = f"uploads/{user_id}/{job_id}/title__front_cover__100.jpg"
    back_key = f"uploads/{user_id}/{job_id}/title__back_cover__100.jpg"
    attempts = 0

    monkeypatch.setattr(job_store, "_get_redis", lambda: None)
    job_store._mem_store.clear()
    monkeypatch.setenv("PREMIUM_FINALIZATION_UPLOAD_RETRY_LIMIT", "2")
    monkeypatch.setenv("PREMIUM_FINALIZATION_UPLOAD_RETRY_DELAY_SEC", "0")

    job_store.create_job(
        job_id=job_id,
        user_id=user_id,
        comic_title="Retry Race",
        issue_number="1",
        slots=["front_cover", "back_cover"],
    )
    job_store.set_image_s3_key(job_id, "front_cover", front_key)
    job_store.set_image_s3_key(job_id, "back_cover", back_key)

    async def fake_run_finalization(_job_id: str, _user_id: str):
        nonlocal attempts
        attempts += 1
        raise ValueError("No usable views were processed for this comic")

    def unreadable_upload(_key: str) -> bytes:
        raise FileNotFoundError("upload is not readable yet")

    monkeypatch.setattr(premium_vlm_worker, "_run_finalization", fake_run_finalization)
    monkeypatch.setattr(premium_vlm_worker, "load_uploaded_image_bytes", unreadable_upload)

    await premium_vlm_worker.run_finalization_worker(job_id, user_id)

    job = job_store.get_job(job_id) or {}
    assert attempts == 3
    assert job["status_final"] == job_store.FinalStatus.FINAL_FAILED
    assert job["stage_final"] == "error"
    assert job["final_retry_count"] == "2"
    assert job["error"] == "No usable views were processed for this comic"
    retry_reason = json.loads(job["final_retry_reason"])
    assert retry_reason["unreadable_slots"] == ["front_cover", "back_cover"]


@pytest.mark.asyncio
async def test_finalization_validation_rejected_views_fail_without_retry(monkeypatch) -> None:
    job_id = "validation-rejected-views"
    user_id = "user-1"
    front_key = f"uploads/{user_id}/{job_id}/title__front_cover__100.jpg"
    back_key = f"uploads/{user_id}/{job_id}/title__back_cover__100.jpg"
    comic_id = f"bulk:{job_id}"
    load_calls = 0
    run_pipeline_calls = 0

    monkeypatch.setattr(job_store, "_get_redis", lambda: None)
    job_store._mem_store.clear()
    monkeypatch.setenv("PREMIUM_FINALIZATION_UPLOAD_RETRY_LIMIT", "2")
    monkeypatch.setenv("PREMIUM_FINALIZATION_UPLOAD_RETRY_DELAY_SEC", "0")
    premium_pipeline_module._sessions.pop(comic_id, None)

    job_store.create_job(
        job_id=job_id,
        user_id=user_id,
        comic_title="Low Res Reject",
        issue_number="1",
        slots=["front_cover", "back_cover"],
    )
    job_store.set_image_s3_key(job_id, "front_cover", front_key)
    job_store.set_image_s3_key(job_id, "back_cover", back_key)

    def low_res_upload(_key: str) -> bytes:
        nonlocal load_calls
        load_calls += 1
        if load_calls <= 2:
            return _image_bytes((600, 777))
        raise FileNotFoundError("validation-rejected slots should not be retried")

    monkeypatch.setattr(premium_vlm_worker, "load_uploaded_image_bytes", low_res_upload)

    async def fake_run_pipeline(_comic_id: str):
        nonlocal run_pipeline_calls
        run_pipeline_calls += 1
        raise ValueError(premium_vlm_worker._NO_USABLE_VIEWS_ERROR)

    monkeypatch.setattr(premium_vlm_worker.premium_pipeline, "run_pipeline", fake_run_pipeline)

    try:
        await premium_vlm_worker.run_finalization_worker(job_id, user_id)
        retryable, diagnostics = await premium_vlm_worker._empty_views_retry_diagnostics(
            job_id,
            ValueError(premium_vlm_worker._NO_USABLE_VIEWS_ERROR),
        )
    finally:
        premium_pipeline_module._sessions.pop(comic_id, None)

    expected_error = "Resolution too low: 600x777 (need 800px on long side)"
    job = job_store.get_job(job_id) or {}
    assert load_calls == 2
    assert run_pipeline_calls == 1
    assert job["status_final"] == job_store.FinalStatus.FINAL_FAILED
    assert job["stage_final"] == "error"
    assert job["final_retry_count"] == "0"
    assert job["error"] == (
        f"front_cover: {expected_error}; back_cover: {expected_error}"
    )
    assert len(job["error"]) <= 500
    assert retryable is False
    assert diagnostics["unreadable_slots"] == []
    assert diagnostics["session_unusable_slots"] == []
    assert diagnostics["validation_rejected_slots"] == [
        {"slot": "front_cover", "errors": [expected_error]},
        {"slot": "back_cover", "errors": [expected_error]},
    ]


@pytest.mark.asyncio
async def test_empty_views_diagnostics_missing_upload_slots_remain_retryable(monkeypatch) -> None:
    job_id = "missing-upload-retry"
    user_id = "user-1"
    front_key = f"uploads/{user_id}/{job_id}/title__front_cover__100.jpg"
    comic_id = f"bulk:{job_id}"

    monkeypatch.setattr(job_store, "_get_redis", lambda: None)
    job_store._mem_store.clear()
    premium_pipeline_module._sessions.pop(comic_id, None)

    job_store.create_job(
        job_id=job_id,
        user_id=user_id,
        comic_title="Missing Upload",
        issue_number="1",
        slots=["front_cover", "back_cover"],
    )
    job_store.set_image_s3_key(job_id, "front_cover", front_key)
    monkeypatch.setattr(
        premium_vlm_worker,
        "load_uploaded_image_bytes",
        lambda _key: _image_bytes((1000, 1400)),
    )

    try:
        retryable, diagnostics = await premium_vlm_worker._empty_views_retry_diagnostics(
            job_id,
            ValueError(premium_vlm_worker._NO_USABLE_VIEWS_ERROR),
        )
    finally:
        premium_pipeline_module._sessions.pop(comic_id, None)

    assert retryable is True
    assert diagnostics["missing_slots"] == ["back_cover"]
    assert diagnostics["unreadable_slots"] == []
    assert diagnostics["session_unusable_slots"] == []
    assert diagnostics["validation_rejected_slots"] == []


@pytest.mark.asyncio
async def test_audit_single_worker_retains_native_resolution_for_detectors(
    tmp_path,
    monkeypatch,
) -> None:
    service = premium_vlm_worker.premium_pipeline
    job_id = "native-worker-trace"
    user_id = "user-1"
    image_key = f"uploads/{user_id}/{job_id}/title__front_cover__100.jpg"
    comic_id = f"bulk:{job_id}"

    monkeypatch.setattr(job_store, "_get_redis", lambda: None)
    job_store._mem_store.clear()
    monkeypatch.setenv("PREMIUM_AUDIT_USE_NATIVE_IMAGES", "1")
    monkeypatch.setattr(premium_pipeline_module, "UPLOAD_DIR", tmp_path / "uploads")
    premium_pipeline_module._sessions.pop(comic_id, None)

    job_store.create_job(
        job_id=job_id,
        user_id=user_id,
        comic_title="Native Trace",
        issue_number="1",
        slots=["front_cover"],
    )
    job_store.set_image_s3_key(job_id, "front_cover", image_key)
    job_store.update_job(
        job_id,
        job_mode=routes_premium_jobs.AUDIT_SINGLE_JOB_MODE,
        pipeline_action="auditing",
    )

    monkeypatch.setattr(
        premium_vlm_worker,
        "load_uploaded_image_bytes",
        lambda key: _image_bytes((1600, 2400)),
    )

    detector_sizes = []

    async def fake_detect_view(image, slot):
        detector_sizes.append(image.size)
        return [], []

    async def fake_analyze_view(detections, **_kwargs):
        assert detections == []
        return ViewLaneOutcome()

    async def fake_reference_stage(*_args, **_kwargs):
        return []

    monkeypatch.setattr(service, "_detect_view", fake_detect_view)
    monkeypatch.setattr(service, "_run_dino_reference_proposals", fake_reference_stage)
    monkeypatch.setattr(service, "_run_clean_cover_diff", fake_reference_stage)
    monkeypatch.setattr(service._lane_runtime, "analyze_view", fake_analyze_view)

    try:
        payload = await premium_vlm_worker._run_finalization(job_id, user_id)
    finally:
        premium_pipeline_module._sessions.pop(comic_id, None)

    assert payload["pipeline_action"] == "auditing"
    assert payload["grade_scope"] == "audit_only"
    assert payload["grading_status"] == "not_requested"
    assert any("grading and pressing recommendations are not requested" in warning for warning in payload["warnings"])
    assert detector_sizes == [(1600, 2400)]
    view_resolution = payload["telemetry_snapshot"]["view_resolution"]["front_flat"]
    assert view_resolution == {
        "detector_width": 1600,
        "detector_height": 2400,
        "detector_source_width": 1600,
        "detector_source_height": 2400,
        "detector_target_long_side": 2400,
        "detector_max_pixels": 6000000,
        "detector_scale": 1.0,
        "estimated_sahi_slices": 24,
        "native_width": 1600,
        "native_height": 2400,
        "working_width": 800,
        "working_height": 1200,
        "used_native": True,
        "resolution_mode": "native",
    }
    front_view = payload["views"][0]
    assert front_view["image_width"] == 1600
    assert front_view["image_height"] == 2400
    assert front_view["native_image_width"] == 1600
    assert front_view["native_image_height"] == 2400
    assert front_view["working_image_width"] == 800
    assert front_view["working_image_height"] == 1200
    assert front_view["used_native_image"] is True


@pytest.mark.asyncio
async def test_audit_single_worker_allows_low_resolution_reference_image(
    tmp_path,
    monkeypatch,
) -> None:
    service = premium_vlm_worker.premium_pipeline
    job_id = "low-res-worker-trace"
    user_id = "user-1"
    image_key = f"uploads/{user_id}/{job_id}/title__front_cover__100.jpg"
    comic_id = f"bulk:{job_id}"

    monkeypatch.setattr(job_store, "_get_redis", lambda: None)
    job_store._mem_store.clear()
    monkeypatch.setenv("PREMIUM_AUDIT_USE_NATIVE_IMAGES", "0")
    monkeypatch.setattr(premium_pipeline_module, "UPLOAD_DIR", tmp_path / "uploads")
    premium_pipeline_module._sessions.pop(comic_id, None)

    job_store.create_job(
        job_id=job_id,
        user_id=user_id,
        comic_title="Low Res Reference",
        issue_number="1",
        slots=["front_cover"],
    )
    job_store.set_image_s3_key(job_id, "front_cover", image_key)
    job_store.update_job(
        job_id,
        job_mode=routes_premium_jobs.AUDIT_SINGLE_JOB_MODE,
        pipeline_action="auditing",
    )

    monkeypatch.setattr(
        premium_vlm_worker,
        "load_uploaded_image_bytes",
        lambda key: _image_bytes((600, 773)),
    )

    detector_sizes = []

    async def fake_detect_view(image, slot):
        detector_sizes.append(image.size)
        return [], []

    async def fake_analyze_view(detections, **_kwargs):
        assert detections == []
        return ViewLaneOutcome()

    async def fake_reference_stage(*_args, **_kwargs):
        return []

    monkeypatch.setattr(service, "_detect_view", fake_detect_view)
    monkeypatch.setattr(service, "_run_dino_reference_proposals", fake_reference_stage)
    monkeypatch.setattr(service, "_run_clean_cover_diff", fake_reference_stage)
    monkeypatch.setattr(service._lane_runtime, "analyze_view", fake_analyze_view)

    try:
        payload = await premium_vlm_worker._run_finalization(job_id, user_id)
    finally:
        premium_pipeline_module._sessions.pop(comic_id, None)

    assert payload["pipeline_action"] == "auditing"
    assert payload["grade_scope"] == "audit_only"
    assert payload["grading_status"] == "not_requested"
    assert detector_sizes == [(600, 773)]
    view_resolution = payload["telemetry_snapshot"]["view_resolution"]["front_flat"]
    assert view_resolution == {
        "detector_width": 600,
        "detector_height": 773,
        "detector_source_width": 600,
        "detector_source_height": 773,
        "detector_target_long_side": 2400,
        "detector_max_pixels": 6000000,
        "detector_scale": 1.0,
        "estimated_sahi_slices": 4,
        "native_width": 600,
        "native_height": 773,
        "working_width": 600,
        "working_height": 773,
        "used_native": True,
        "resolution_mode": "native",
    }


@pytest.mark.asyncio
async def test_worker_preserves_slab_label_authoritative_result_contract(
    monkeypatch,
) -> None:
    from app.models.premium import (
        PremiumSessionStatus,
        ViewSlot,
        ViewUploadStatus,
    )

    service = premium_vlm_worker.premium_pipeline
    job_id = "slab-label-worker-contract"
    user_id = "user-1"
    comic_id = f"bulk:{job_id}"
    front_key = f"uploads/{user_id}/{job_id}/slab__front_cover.jpg"
    back_key = f"uploads/{user_id}/{job_id}/slab__back_cover.jpg"
    uploaded_filenames: list[str] = []

    class Result:
        policy_version = "slab-label-authority-v1"

        def model_dump(self, *, mode):
            assert mode == "json"
            return {
                "warnings": [],
                "current_grade": "9.8",
                "potential_grade": "9.8",
                "pipeline_action": "grading",
                "grade_scope": "slab_label",
                "grading_status": "slab_label_authoritative",
            }

    async def fake_upload_view(**kwargs):
        uploaded_filenames.append(kwargs["filename"])
        return None

    async def fake_run_pipeline(_comic_id: str):
        assert _comic_id == comic_id
        return Result()

    monkeypatch.setattr(job_store, "_get_redis", lambda: None)
    job_store._mem_store.clear()
    job_store.create_job(
        job_id=job_id,
        user_id=user_id,
        comic_title="Action Comics",
        issue_number="16",
        slots=["front_cover", "back_cover"],
    )
    job_store.set_image_s3_key(job_id, "front_cover", front_key)
    job_store.set_image_s3_key(job_id, "back_cover", back_key)
    job_store.update_job(
        job_id,
        local_summary_json=json.dumps(
            {
                "cover_import_source_refs": {
                    "front_cover": {
                        "original_filename": "Action_Comics_16_CGC_9.8_front.jpg"
                    },
                    "back_cover": {
                        "original_filename": "Action_Comics_16_CGC_9.8_back.jpg"
                    },
                }
            }
        ),
    )
    monkeypatch.setattr(
        premium_vlm_worker,
        "load_uploaded_image_bytes",
        lambda _key: _image_bytes((1000, 1400)),
    )
    monkeypatch.setattr(service, "upload_view", fake_upload_view)
    monkeypatch.setattr(
        service,
        "get_session_status",
        lambda _comic_id: PremiumSessionStatus(
            comic_id=_comic_id,
            views=[
                ViewUploadStatus(
                    view=ViewSlot.FRONT_FLAT,
                    uploaded=True,
                    grading_ready=True,
                ),
                ViewUploadStatus(
                    view=ViewSlot.BACK_FLAT,
                    uploaded=True,
                    grading_ready=True,
                ),
            ],
        ),
    )
    monkeypatch.setattr(service, "run_pipeline", fake_run_pipeline)
    premium_pipeline_module._sessions.pop(comic_id, None)

    try:
        payload = await premium_vlm_worker._run_finalization(job_id, user_id)
    finally:
        premium_pipeline_module._sessions.pop(comic_id, None)

    assert payload["pipeline"] == "slab_label_intake"
    assert payload["pipeline_version"] == "slab-label-authority-v1"
    assert payload["pipeline_action"] == "grading"
    assert payload["grade_scope"] == "slab_label"
    assert payload["grading_status"] == "slab_label_authoritative"
    assert uploaded_filenames == [
        "Action_Comics_16_CGC_9.8_front.jpg",
        "Action_Comics_16_CGC_9.8_back.jpg",
    ]


@pytest.mark.asyncio
async def test_mixed_raw_and_slab_bulk_finalization_isolates_intake_metadata(
    tmp_path,
    monkeypatch,
) -> None:
    """A slab job and a raw retry must derive metadata independently."""
    service = premium_vlm_worker.premium_pipeline
    user_id = "mixed-import-user"
    slab_job_id = "mixed-slab-job"
    raw_job_id = "mixed-raw-job"
    slab_comic_id = f"bulk:{slab_job_id}"
    raw_comic_id = f"bulk:{raw_job_id}"

    class ColorSlabDetector:
        def detect(self, image_path):
            with Image.open(image_path) as image:
                red, _green, blue = image.convert("RGB").getpixel((0, 0))
            if red <= blue:
                return []
            return [
                SlabLabelFieldDetection(
                    field_name="cgc_front",
                    bbox_xyxy=[40, 40, 420, 160],
                    confidence=0.99,
                ),
                SlabLabelFieldDetection(
                    field_name="grade",
                    bbox_xyxy=[40, 170, 260, 270],
                    confidence=0.99,
                ),
                SlabLabelFieldDetection(
                    field_name="cert_no",
                    bbox_xyxy=[270, 170, 560, 270],
                    confidence=0.99,
                ),
            ]

    slab_intake = SlabIntakeService(
        detector=ColorSlabDetector(),
        ocr_provider=LocalStubSlabOCRProvider(
            result=SlabOCRResult(
                fields={
                    "grade": SlabOCRField(text="9.8", confidence=0.99),
                    "cert_no": SlabOCRField(text="1234567890", confidence=0.99),
                },
                raw_lines=["CGC Universal Grade", "Action Comics #168"],
                confidence=0.99,
                model="mixed-import-test",
            )
        ),
    )
    uploads = {
        f"uploads/{user_id}/{slab_job_id}/slab__front_cover.jpg": _colored_image_bytes((220, 20, 20)),
        f"uploads/{user_id}/{slab_job_id}/slab__back_cover.jpg": _colored_image_bytes((220, 20, 20)),
        f"uploads/{user_id}/{raw_job_id}/raw__front_cover.jpg": _colored_image_bytes((20, 20, 220)),
        f"uploads/{user_id}/{raw_job_id}/raw__back_cover.jpg": _colored_image_bytes((20, 20, 220)),
    }
    seen_sessions = {}

    class Result:
        policy_version = "mixed-import-test"

        def model_dump(self, *, mode):
            assert mode == "json"
            return {"warnings": [], "current_grade": "10.0"}

    monkeypatch.setattr(job_store, "_get_redis", lambda: None)
    job_store._mem_store.clear()
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("INTAKE_VISION_ENABLED", "0")
    monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "0")
    monkeypatch.setattr(premium_pipeline_module, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(service, "slab_intake", slab_intake)
    monkeypatch.setattr(
        premium_vlm_worker,
        "load_uploaded_image_bytes",
        lambda key: uploads[key],
    )

    async def fake_run_pipeline(comic_id: str):
        seen_sessions[comic_id] = deepcopy(service.get_or_create_session(comic_id))
        return Result()

    monkeypatch.setattr(service, "run_pipeline", fake_run_pipeline)
    premium_pipeline_module._sessions.pop(slab_comic_id, None)
    premium_pipeline_module._sessions.pop(raw_comic_id, None)

    for job_id, title, issue in [
        (slab_job_id, "Action Comics", "168"),
        (raw_job_id, "Amazing Spider-Man", "300"),
    ]:
        job_store.create_job(
            job_id=job_id,
            user_id=user_id,
            comic_title=title,
            issue_number=issue,
            slots=["front_cover", "back_cover"],
        )
        job_store.set_image_s3_key(
            job_id,
            "front_cover",
            f"uploads/{user_id}/{job_id}/{'slab' if job_id == slab_job_id else 'raw'}__front_cover.jpg",
        )
        job_store.set_image_s3_key(
            job_id,
            "back_cover",
            f"uploads/{user_id}/{job_id}/{'slab' if job_id == slab_job_id else 'raw'}__back_cover.jpg",
        )

    # Simulate a previous failed attempt on the raw job that had incorrectly
    # acquired slab-derived state. The retry must start clean.
    stale_raw_session = service.get_or_create_session(raw_comic_id)
    stale_raw_session.update(
        {
            "identity": {"series_name": "Old Slab", "issue_number": "1"},
            "slab_metadata": {"is_slabbed": True, "label_grade": "9.8"},
            "slab_label_crop_paths": {"front_flat": {"grade": "/tmp/old-grade.jpg"}},
            "matched_reference": {"reference_path": "/tmp/old-reference.jpg"},
            "cover_footprints": {"front_flat": {"source": "stale"}},
        }
    )

    try:
        slab_payload = await premium_vlm_worker._run_finalization(slab_job_id, user_id)
        raw_payload = await premium_vlm_worker._run_finalization(raw_job_id, user_id)
    finally:
        premium_pipeline_module._sessions.pop(slab_comic_id, None)
        premium_pipeline_module._sessions.pop(raw_comic_id, None)

    slab_session = seen_sessions[slab_comic_id]
    raw_session = seen_sessions[raw_comic_id]
    assert slab_payload["slots_processed"] == ["front_cover", "back_cover"]
    assert raw_payload["slots_processed"] == ["front_cover", "back_cover"]
    assert slab_session["slab_metadata"]["is_slabbed"] is True
    assert slab_session["slab_metadata"]["label_grade"] == "9.8"
    assert slab_session["slab_metadata"]["cert_no"] == "1234567890"
    assert set(slab_session["slab_label_crop_paths"]) == {"front_flat", "back_flat"}
    assert set(slab_session["slab_book_windows"]) == {"front_flat", "back_flat"}
    assert slab_session["views"]["front_flat"]["slab_book_window"]["state"] == "resolved"
    assert slab_session["views"]["front_flat"]["path"].endswith("book_window.jpg")
    assert slab_session["views"]["front_flat"]["original_path"].endswith("front_flat_native.jpg")
    assert raw_session["identity"]["series_name"] == "Amazing Spider-Man"
    assert raw_session["identity"]["issue_number"] == "300"
    for key in (
        "slab_metadata",
        "slab_label_crop_paths",
        "matched_reference",
        "cover_footprints",
        "slab_book_windows",
    ):
        assert key not in raw_session


@pytest.mark.asyncio
async def test_stream_worker_failure_propagates_after_recording_final_failed(monkeypatch) -> None:
    job_id = "propagate-failure"
    monkeypatch.setattr(job_store, "_get_redis", lambda: None)
    job_store._mem_store.clear()
    job_store.create_job(job_id=job_id, user_id="user-1")

    async def failing_run(*_args, **_kwargs):
        raise RuntimeError("boom")

    async def not_retryable(_job_id, _exc):
        return False, {}

    monkeypatch.setattr(premium_vlm_worker, "_run_finalization", failing_run)
    monkeypatch.setattr(premium_vlm_worker, "_empty_views_retry_diagnostics", not_retryable)

    await premium_vlm_worker.run_finalization_worker(job_id, "user-1")
    assert (job_store.get_job(job_id) or {})["status_final"] == job_store.FinalStatus.FINAL_FAILED

    with pytest.raises(RuntimeError, match="boom"):
        await premium_vlm_worker.run_finalization_worker(job_id, "user-1", propagate_failure=True)
    assert (job_store.get_job(job_id) or {})["status_final"] == job_store.FinalStatus.FINAL_FAILED
