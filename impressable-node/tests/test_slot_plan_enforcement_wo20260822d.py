"""wo20260822D regression tests: slot-plan enforcement gaps.

Covers the three findings from the post-commit review round:

1. Declared raw_premium_v2 session requires all five slots; grade submission
   rejects two-slot completion (pinning the plan-aware requiredness path).
2. A declared plan cannot be bypassed by omitting slot_plan on a later
   upload: out-of-plan views are rejected even without re-declaration.
3. Audit exclusion uses the job's DECLARED plan, not the legacy default: a
   declared five-slot job is not treated as audited after front/back review.

Also covers the plan/job-mode mismatch rejection on audit exclusion.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.api import routes_premium_grading
from app.api import routes_premium_jobs
from app.core import slot_plans
from app.services import job_store
from app.services import premium_pipeline as premium_pipeline_module
from app.services.premium_pipeline import premium_pipeline


USER = {"user_id": "user-planfix"}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    """Fresh in-process premium session store + job store per test."""
    monkeypatch.setattr(
        premium_pipeline_module, "_sessions", {}, raising=False
    )
    monkeypatch.setattr(job_store, "_mem_store", {})
    monkeypatch.setattr(
        routes_premium_jobs.job_store, "_mem_store", job_store._mem_store,
        raising=False,
    )
    yield


# ---------------------------------------------------------------------------
# Finding 1: declared plan drives requiredness end-to-end
# ---------------------------------------------------------------------------


class TestDeclaredPlanRequiredness:
    def test_declared_raw_premium_v2_requires_five_slots(self):
        session = premium_pipeline.get_or_create_session("fix-1")
        premium_pipeline.declare_slot_plan(session, "raw_premium_v2")
        status = premium_pipeline.get_session_status("fix-1")
        assert [v.value for v in status.required_views] == [
            "front_flat", "front_angled", "back_flat", "back_angled",
            "centerfold",
        ]
        assert status.ready_to_grade is False

        # Two-slot completion (legacy front/back) must NOT be ready.
        for view in ("front_flat", "back_flat"):
            session["views"][view] = {"filename": f"{view}.jpg"}
        status = premium_pipeline.get_session_status("fix-1")
        assert status.ready_to_grade is False

        # All five -> ready.
        for view in ("front_angled", "back_angled", "centerfold"):
            session["views"][view] = {"filename": f"{view}.jpg"}
        status = premium_pipeline.get_session_status("fix-1")
        assert status.ready_to_grade is True

    def test_grade_submission_rejects_two_slot_completion(self, monkeypatch):
        """The /grade route gates on plan-aware readiness (422 with the
        missing plan slots listed), not on the legacy front/back pair."""
        session = premium_pipeline.get_or_create_session(
            "fix-1b",
            user_id=USER["user_id"],
        )
        premium_pipeline.declare_slot_plan(session, "raw_premium_v2")
        for view in ("front_flat", "back_flat"):
            session["views"][view] = {"filename": f"{view}.jpg"}

        async def fake_run_job(job_id):
            raise AssertionError("job must not be created for an unready session")

        monkeypatch.setattr(
            routes_premium_grading.premium_pipeline, "run_job", fake_run_job
        )
        # Bypass the Pro-tier feature gate; this test targets readiness
        # enforcement, not permissions. require_feature resolves the user via
        # get_current_user(request); patch that to a Pro-tier stub.
        import app.core.permissions as perms

        from app.models.subscription import SubscriptionTier, UserAccount

        stub_account = UserAccount(
            user_id="user-planfix",
            email="p@localhost",
            tier=SubscriptionTier.PRO,
        )

        async def _stub_user(request):
            return stub_account

        monkeypatch.setattr(
            routes_premium_grading, "get_current_user", _stub_user
        )
        monkeypatch.setattr(perms, "get_current_user", _stub_user)

        from starlette.requests import Request as StarletteRequest

        def _noop_send(msg):
            return None

        scope = {
            "type": "http", "method": "POST", "path": "/grade",
            "headers": [], "query_string": b"", "server": ("t", 80),
        }
        request = StarletteRequest(scope, receive=lambda: None, send=_noop_send)
        with pytest.raises(Exception) as err:
            asyncio.run(
                routes_premium_grading.submit_premium_grade(
                    request=request,
                    background_tasks=None,
                    user=USER,
                    comic_id="fix-1b",
                    series_name=None,
                    issue_number=None,
                    publisher=None,
                    year=None,
                )
            )
        assert getattr(err.value, "status_code", None) == 422
        missing = set(err.value.detail["missing"])
        assert missing == {"front_angled", "back_angled", "centerfold"}


# ---------------------------------------------------------------------------
# Finding 2: later uploads cannot bypass the declared plan
# ---------------------------------------------------------------------------


class TestPlanBypass:
    def test_out_of_plan_upload_rejected_without_redeclaration(self):
        """Omitting slot_plan on a later upload must still validate against
        the session's declared plan."""
        session = premium_pipeline.get_or_create_session("fix-2")
        premium_pipeline.declare_slot_plan(session, "raw_premium_v2")

        # Simulate a later upload that omits the slot_plan form field: the
        # route-level validation must still run against the declared plan.
        error = premium_pipeline.validate_upload_against_plan(session, "spine")
        assert error is not None
        assert error["code"] == "view_not_in_slot_plan"
        assert error["slot_plan"] == "raw_premium_v2"

        # In-plan views still pass.
        assert premium_pipeline.validate_upload_against_plan(
            session, "centerfold"
        ) is None

    def test_route_validates_even_when_slot_plan_omitted(self):
        """Route source guard: validate_upload_against_plan must be called
        outside the `if slot_plan:` declaration block in /upload."""
        import inspect

        source = inspect.getsource(
            routes_premium_grading.upload_premium_view
        )
        assert "# wo20260822D fix: validate against the session's DECLARED plan" in source
        declare_idx = source.index("declare_slot_plan(session, slot_plan)")
        upload_marker = source.index("result = await premium_pipeline.upload_view")
        # The unconditional (comment-marked) validation must sit between the
        # declaration call and the upload, at function-body indent (4 spaces),
        # i.e. NOT nested inside `if slot_plan:` (8 spaces).
        fix_comment = source.index("# wo20260822D fix")
        validate_call = source.index("validate_upload_against_plan(", fix_comment)
        line_start = source.rfind("\n", 0, validate_call) + 1
        indent = len(source[line_start:validate_call]) - len(source[line_start:validate_call].lstrip())
        assert indent == 4, "validation must be unconditional at body level"
        assert declare_idx < fix_comment < upload_marker


# ---------------------------------------------------------------------------
# Finding 3: audit exclusion follows the declared plan
# ---------------------------------------------------------------------------


def _full_grade_job(job_id: str, slot_plan=None) -> dict:
    keys = {
        "front_flat": f"uploads/user-planfix/{job_id}/front_flat.jpg",
        "back_flat": f"uploads/user-planfix/{job_id}/back_flat.jpg",
    }
    if slot_plan == "raw_premium_v2":
        keys.update(
            {
                "front_angled": f"uploads/user-planfix/{job_id}/front_angled.jpg",
                "back_angled": f"uploads/user-planfix/{job_id}/back_angled.jpg",
                "centerfold": f"uploads/user-planfix/{job_id}/centerfold.jpg",
            }
        )
    return {
        "job_id": job_id,
        "user_id": "user-planfix",
        "status_final": job_store.FinalStatus.FINAL_COMPLETE,
        "stage_final": "complete",
        "progress_final": "100",
        "image_s3_keys_json": json.dumps(keys),
        "pipeline_version": "premium_v1",
        "job_mode": routes_premium_jobs.PREMIUM_JOB_MODE,
        "pipeline_action": "grading",
        "slot_plan": slot_plan,
        "created_at": "30",
        "updated_at": "30",
    }


class TestAuditExclusionDeclaredPlan:
    def test_expected_ids_use_declared_plan(self):
        declared = _full_grade_job("fix-3a", slot_plan="raw_premium_v2")
        expected = routes_premium_jobs._expected_audit_session_ids(declared)
        assert expected == {
            "audit:fix-3a:front_flat",
            "audit:fix-3a:front_angled",
            "audit:fix-3a:back_flat",
            "audit:fix-3a:back_angled",
            "audit:fix-3a:centerfold",
        }

    def test_undeclared_job_keeps_legacy_default(self):
        legacy = _full_grade_job("fix-3b", slot_plan=None)
        expected = routes_premium_jobs._expected_audit_session_ids(legacy)
        assert expected == {
            "audit:fix-3b:front_flat",
            "audit:fix-3b:back_flat",
        }

    def test_five_slot_job_not_audited_after_front_back_review(self):
        """Regression for the reported defect: front/back-only audit sessions
        must NOT satisfy a declared five-slot job."""
        declared = _full_grade_job("fix-3c", slot_plan="raw_premium_v2")
        audited_ids = {
            "audit:fix-3c:front_flat",
            "audit:fix-3c:back_flat",
        }
        expected = routes_premium_jobs._expected_audit_session_ids(declared)
        assert not expected.issubset(audited_ids)
        # The exclusion filter in get_job_import_ready_results therefore
        # keeps the job in the ready list.
        keep = (
            not expected
            or not expected.issubset(audited_ids)
        )
        assert keep is True

    def test_audit_single_uses_effective_plan(self):
        job = _full_grade_job("fix-3d", slot_plan="raw_premium_v2")
        job["job_mode"] = routes_premium_jobs.AUDIT_SINGLE_JOB_MODE
        expected = routes_premium_jobs._expected_audit_session_ids(job)
        # raw_premium_v2's first plan-ordered flat cover is front_flat.
        assert expected == {"audit:fix-3d:front_flat"}

    def test_audit_single_job_with_non_audit_plan_rejected(self):
        """Plan/job-mode mismatch: audit_single finalizing under a
        non-audit plan is rejected (400)."""
        from fastapi import BackgroundTasks

        with pytest.raises(Exception) as bad:
            asyncio.run(
                routes_premium_jobs.finalize_job(
                    routes_premium_jobs.FinalizeRequest(
                        job_id="fix-3e",
                        comic_title="M",
                        issue_number="1",
                        job_mode=routes_premium_jobs.AUDIT_SINGLE_JOB_MODE,
                        slot_plan="raw_premium_v2",
                        image_s3_keys={
                            "front_flat": (
                                "uploads/user-planfix/fix-3e/front_flat.jpg"
                            ),
                        },
                    ),
                    BackgroundTasks(),
                    user=USER,
                    x_user_id=None,
                )
            )
        assert getattr(bad.value, "status_code", None) == 400
