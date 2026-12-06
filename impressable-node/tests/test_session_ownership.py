"""wo20260822F regression tests: session reads are lookup-only.

Only the upload write path may create a session, and it must attach the
uploading user as owner BEFORE any metadata write. Status probes, the grade
readiness check, and switch-plan probes on unseen comic_ids must leave the
session store untouched — closing the external-audit session-squatting hole
where an ownerless record created by a read path later blocked the real
owner's switch-plan with a 404.
"""

from __future__ import annotations

import asyncio
import io

import pytest
from fastapi.testclient import TestClient

from app.api import routes_premium_grading
from app.services import premium_pipeline as premium_pipeline_module


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    """Fresh in-process session store per test."""
    monkeypatch.setattr(
        premium_pipeline_module, "_sessions", {}, raising=False
    )
    yield


@pytest.fixture()
def client():
    from app.main import app

    return TestClient(app)


def _session_store():
    return premium_pipeline_module._sessions


class TestStatusProbeIsLookupOnly:
    """(a) An authenticated status probe on an unseen comic returns the
    default empty status and creates NOTHING; a later switch-plan probe is
    still 404 and still creates nothing."""

    def test_probe_then_switch_attempt_create_nothing(self, client):
        comic_id = "ownf-probe-unseen"
        try:
            resp = client.get(
                f"/premium-grading/session/{comic_id}",
                headers={"X-User-Id": "ownf-prober"},  # dev-fallback auth
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["comic_id"] == comic_id
            assert body["ready_to_grade"] is False
            # Legacy default requiredness on the (non-stored) default status.
            assert {v for v in body["required_views"]} == {
                "front_flat",
                "back_flat",
            }
            assert {v for v in body["optional_views"]} == {
                "front_angled",
                "back_angled",
                "centerfold",
            }
            assert comic_id not in _session_store()

            # Dev-fallback-authenticated switch-plan attempt on the same id:
            # 404, and STILL nothing materialized.
            resp = client.post(
                f"/grading-pipeline/sessions/{comic_id}/switch-plan",
                json={"to": "slab_v1"},
                headers={"X-User-Id": "ownf-prober"},
            )
            assert resp.status_code == 404
            assert resp.json()["detail"] == "Session not found"
            assert comic_id not in _session_store()
        finally:
            _session_store().pop(comic_id, None)


class TestGradeSubmissionNeverUploaded:
    """(c) Grade submission for a never-uploaded comic: 422 missing
    required views, and no session created (readiness check runs before
    any identity write — wo20260822F)."""

    USER = {"user_id": "ownf-grader"}

    def test_422_and_no_session_created(self, monkeypatch):
        import app.core.permissions as perms
        from app.models.subscription import SubscriptionTier, UserAccount

        stub_account = UserAccount(
            user_id=self.USER["user_id"],
            email="g@localhost",
            tier=SubscriptionTier.PRO,
        )

        async def _stub_user(request):
            return stub_account

        monkeypatch.setattr(
            routes_premium_grading, "get_current_user", _stub_user
        )
        monkeypatch.setattr(perms, "get_current_user", _stub_user)

        from starlette.requests import Request as StarletteRequest

        scope = {
            "type": "http",
            "method": "POST",
            "path": "/premium-grading/grade",
            "headers": [],
            "query_string": b"",
            "server": ("t", 80),
        }
        request = StarletteRequest(scope, receive=lambda: None)
        comic_id = "ownf-grade-unseen"
        try:
            with pytest.raises(Exception) as err:
                asyncio.run(
                    routes_premium_grading.submit_premium_grade(
                        request=request,
                        background_tasks=None,
                        user=self.USER,
                        comic_id=comic_id,
                        series_name=None,
                        issue_number=None,
                        publisher=None,
                        year=None,
                    )
                )
            assert getattr(err.value, "status_code", None) == 422
            assert err.value.detail["message"] == "Missing required views"
            assert comic_id not in _session_store()
        finally:
            _session_store().pop(comic_id, None)


class TestUploadAttachesOwnerBeforeIdentity:
    """(b) Full upload flow with series_name/issue_number identity fields:
    the owner-aware get_or_create runs before the metadata write, so the
    session's user_id is the uploader even as identity fields are recorded."""

    USER = {"user_id": "ownf-uploader"}

    def test_owner_recorded_despite_identity_fields(self, monkeypatch):
        import app.core.permissions as perms
        from app.models.premium import ViewSlot, ViewUploadStatus
        from app.models.subscription import SubscriptionTier, UserAccount

        stub_account = UserAccount(
            user_id=self.USER["user_id"],
            email="u@localhost",
            tier=SubscriptionTier.PRO,
        )

        async def _stub_user(request):
            return stub_account

        monkeypatch.setattr(
            routes_premium_grading, "get_current_user", _stub_user
        )
        monkeypatch.setattr(perms, "get_current_user", _stub_user)

        # Skip image validation/quality gate: this test targets ordering of
        # owner attachment vs identity write, not photo validation.
        async def _fake_upload_view(comic_id, view, file_bytes, filename, **kw):
            return ViewUploadStatus(view=view, uploaded=True, filename=filename)

        monkeypatch.setattr(
            routes_premium_grading.premium_pipeline,
            "upload_view",
            _fake_upload_view,
        )

        from starlette.datastructures import Headers, UploadFile
        from starlette.requests import Request as StarletteRequest

        scope = {
            "type": "http",
            "method": "POST",
            "path": "/premium-grading/upload",
            "headers": [],
            "query_string": b"",
            "server": ("t", 80),
        }
        request = StarletteRequest(scope, receive=lambda: None)
        upload_file = UploadFile(
            file=io.BytesIO(b"\xff\xd8\xff\xd9"),  # minimal JPEG-ish bytes
            filename="front.jpg",
            headers=Headers({"content-type": "image/jpeg"}),
        )

        comic_id = "ownf-upload-owned"
        try:
            result = asyncio.run(
                routes_premium_grading.upload_premium_view(
                    request=request,
                    user=self.USER,
                    file=upload_file,
                    comic_id=comic_id,
                    view=ViewSlot.FRONT_FLAT,
                    slot_plan=None,
                    series_name="Action Comics",
                    issue_number="232",
                    publisher=None,
                    year=None,
                    quality_acknowledged=False,
                )
            )
            assert result.uploaded is True
            session = _session_store()[comic_id]
            # Owner attached FIRST (before the identity write could have
            # squatted an ownerless record).
            assert session["user_id"] == self.USER["user_id"]
            assert session["identity"]["series_name"] == "Action Comics"
            assert session["identity"]["issue_number"] == "232"
        finally:
            _session_store().pop(comic_id, None)


class TestOwnerSwitchPlanStillWorks:
    """(d) Existing owner switch-plan happy path is unchanged."""

    def test_owner_switch_plan_200(self, client):
        from app.services.harness_pipeline import harness_pipeline as svc

        comic_id = "ownf-switch-ok"
        try:
            session = svc.get_or_create_session(
                comic_id, user_id="ownf-owner"
            )
            session["slot_plan"] = "raw_premium_v2"
            resp = client.post(
                f"/grading-pipeline/sessions/{comic_id}/switch-plan",
                json={"to": "slab_v1"},
                headers={"X-User-Id": "ownf-owner"},
            )
            assert resp.status_code == 200
            assert resp.json()["slot_plan"] == "slab_v1"
        finally:
            _session_store().pop(comic_id, None)


class TestForeignSessionAndJobAreHidden:
    """Owned Path A sessions and jobs 404 for other authenticated users."""

    def test_foreign_status_probe_is_404(self, client):
        from app.services.harness_pipeline import harness_pipeline as svc

        comic_id = "ownf-foreign-status"
        try:
            svc.get_or_create_session(comic_id, user_id="ownf-owner")
            resp = client.get(
                f"/premium-grading/session/{comic_id}",
                headers={"X-User-Id": "ownf-stranger"},
            )
            assert resp.status_code == 404
            assert resp.json()["detail"] == "Session not found"
        finally:
            _session_store().pop(comic_id, None)

    def test_foreign_job_poll_is_404(self, monkeypatch):
        from app.services import premium_pipeline as jobs_module

        monkeypatch.setattr(jobs_module, "_jobs", {}, raising=False)
        comic_id = "ownf-foreign-job"
        job_id = routes_premium_grading.premium_pipeline.create_job(
            comic_id, user_id="ownf-owner"
        )
        try:
            with pytest.raises(Exception) as err:
                asyncio.run(
                    routes_premium_grading.get_job_status(
                        job_id, {"user_id": "ownf-stranger"}
                    )
                )
            assert getattr(err.value, "status_code", None) == 404
            assert err.value.detail == "Job not found"
        finally:
            jobs_module._jobs.pop(job_id, None)

    def test_owner_job_poll_returns_status(self, monkeypatch):
        from app.services import premium_pipeline as jobs_module

        monkeypatch.setattr(jobs_module, "_jobs", {}, raising=False)
        comic_id = "ownf-owner-job"
        job_id = routes_premium_grading.premium_pipeline.create_job(
            comic_id, user_id="ownf-owner"
        )
        try:
            status = asyncio.run(
                routes_premium_grading.get_job_status(
                    job_id, {"user_id": "ownf-owner"}
                )
            )
            assert status.job_id == job_id
            assert status.comic_id == comic_id
            assert status.status == "pending"
        finally:
            jobs_module._jobs.pop(job_id, None)


class TestSessionApiDisabledOutsideLab:
    def test_status_probe_404s_when_session_api_disabled(self, monkeypatch):
        monkeypatch.setenv("APP_ENV", "beta")
        monkeypatch.delenv("PREMIUM_SESSION_API_ENABLED", raising=False)
        with pytest.raises(Exception) as err:
            asyncio.run(
                routes_premium_grading.get_session_status(
                    "ownf-disabled", {"user_id": "ownf-owner"}
                )
            )
        assert getattr(err.value, "status_code", None) == 404
        assert "disabled" in str(err.value.detail)
