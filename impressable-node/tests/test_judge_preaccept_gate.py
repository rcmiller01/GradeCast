from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

from app.models.audit import AuditImportRequest
from app.models.premium import (
    DefectEvidence,
    PremiumGradeResult,
    SeverityLevel,
    ViewEvidence,
    ViewSlot,
)
from app.services.audit_import import build_audit_sessions_from_grading_result
from app.services.premium_live_preaccept import (
    LIVE_PREACCEPT_SCHEMA,
    evaluate_live_preaccept,
    load_live_preaccept_calibration,
)
from tests.private_files import needs_private


ROOT = Path(__file__).resolve().parents[2]
ANALYZER_PATH = ROOT / "impressable-node/scripts/analyze_judge_agreement.py"


def _load_script(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


analyzer = _load_script("judge_agreement_test", ANALYZER_PATH)


def _policy(*, qualifies: bool = True) -> dict:
    return {
        "schema_version": LIVE_PREACCEPT_SCHEMA,
        "policy_version": "fixture-live-v1",
        "policy": {
            "enabled": True,
            "minimum_samples": 50,
            "minimum_wilson_lower_95": 0.90,
            "require_no_review_reasons": True,
            "disallowed_review_reason_prefixes": ["reject", "context="],
        },
        "families": {
            "corner_wear": {
                "pre_accept": qualifies,
                "judge_conditioned_samples": 100,
                "judge_conditioned_wilson_lower_95": 0.95,
            }
        },
    }


def _candidate(index: int, *, family: str, verdict: str, final: str, reason: str | None = None) -> dict:
    review_reasons = [reason] if reason else []
    return {
        "candidate_id": f"candidate-{index}",
        "audit_session_id": "audit:premium_bulk_job_fixture:front_flat",
        "human_verified": True,
        "original": {
            "family": family,
            "status": "accepted" if verdict == "confirm" else "needs_review",
            "evidence": {},
            "vlm_notes": f"VLM verdict: {verdict}",
            "vlm_review_reasons": review_reasons,
        },
        "final": {
            "family": family,
            "status": final,
            "vlm_notes": f"VLM verdict: {verdict}",
            "vlm_review_reasons": review_reasons,
            "reviewer_note": "human fixture",
        },
        "events": [],
    }


def test_wilson_and_agreement_audit_fixture_math():
    candidates = [
        *[_candidate(index, family="corner_wear", verdict="confirm", final="accepted") for index in range(95)],
        *[_candidate(100 + index, family="corner_wear", verdict="confirm", final="rejected") for index in range(5)],
        *[_candidate(200 + index, family="corner_wear", verdict="reject", final="rejected") for index in range(10)],
    ]
    report = analyzer.build_report(
        {"exported_at": "2026-07-20T00:00:00Z", "candidates": candidates},
        source="fixture.json",
    )
    family = report["families"]["corner_wear"]

    assert round(analyzer.wilson_lower(95, 100), 6) == family["judge_accept_precision"]["wilson_lower_95"]
    assert family["judge_accept_precision"] == {
        "successes": 95,
        "n": 100,
        "precision": 0.95,
        "wilson_lower_95": 0.88825,
    }
    assert family["judge_reject_precision"]["precision"] == 1.0
    assert report["composite_grade_eligible_precision"]["overall"] == {
        "successes": 95,
        "n": 100,
        "precision": 0.95,
        "wilson_lower_95": 0.88825,
    }
    assert report["qualifying_families"] == []


def test_raw_preaccept_table_includes_live_rows_without_judge_and_excludes_staged():
    live_without_judge = _candidate(
        1,
        family="water_damage",
        verdict="confirm",
        final="rejected",
    )
    live_without_judge["original"]["vlm_notes"] = ""
    live_without_judge["final"]["vlm_notes"] = ""
    staged = _candidate(2, family="water_damage", verdict="confirm", final="accepted")
    staged["audit_session_id"] = "audit:legacy_gold_wave62:front_flat"
    report = analyzer.build_report(
        {"candidates": [live_without_judge, staged]},
        source="fixture.json",
    )

    assert report["coverage"]["joined_judge_rows"] == 0
    assert report["composite_grade_eligible_precision"]["overall"] == {
        "successes": 0,
        "n": 1,
        "precision": 0.0,
        "wilson_lower_95": 0.0,
    }


def test_live_calibration_loader_env_override_and_fail_closed(tmp_path):
    enabled = tmp_path / "enabled.json"
    enabled.write_text(json.dumps(_policy()), encoding="utf-8")
    invalid = tmp_path / "invalid.json"
    invalid.write_text("not-json", encoding="utf-8")

    loaded = load_live_preaccept_calibration(environ={"PREMIUM_LIVE_PREACCEPT_CALIBRATION_PATH": str(enabled)})
    failed = load_live_preaccept_calibration(environ={"PREMIUM_LIVE_PREACCEPT_CALIBRATION_PATH": str(invalid)})
    missing = load_live_preaccept_calibration(environ={"PREMIUM_LIVE_PREACCEPT_CALIBRATION_PATH": str(tmp_path / "missing")})

    assert loaded.config["policy"]["enabled"] is True
    assert failed.config["policy"]["enabled"] is False
    assert missing.config["policy"]["enabled"] is False
    assert failed.error == "JSONDecodeError"
    assert missing.error == "FileNotFoundError"


def test_live_preaccept_projection_matrix_and_grade_integrity(tmp_path, monkeypatch):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(_policy()), encoding="utf-8")
    monkeypatch.setenv("PREMIUM_LIVE_PREACCEPT_CALIBRATION_PATH", str(path))
    defects = [
        DefectEvidence(
            id="qualified-concurring",
            defect_type="corner_wear",
            class_id=1,
            view=ViewSlot.FRONT_FLAT,
            bbox=[10, 20, 80, 120],
            confidence=0.9,
            severity=SeverityLevel.MINOR,
            grade_eligible=True,
            vlm_judge_attempted=True,
            vlm_verdict="confirm",
        ),
        DefectEvidence(
            id="qualified-nonconcurring",
            defect_type="corner_wear",
            class_id=1,
            view=ViewSlot.FRONT_FLAT,
            bbox=[20, 30, 80, 120],
            confidence=0.9,
            severity=SeverityLevel.MINOR,
            grade_eligible=True,
            vlm_judge_attempted=True,
            vlm_verdict="reject",
        ),
        DefectEvidence(
            id="nonqualifying-family",
            defect_type="tear_chip",
            class_id=3,
            view=ViewSlot.FRONT_FLAT,
            bbox=[30, 40, 80, 120],
            confidence=0.9,
            severity=SeverityLevel.MINOR,
            grade_eligible=True,
            vlm_judge_attempted=True,
            vlm_verdict="confirm",
        ),
        DefectEvidence(
            id="needs-review-unchanged",
            defect_type="corner_wear",
            class_id=1,
            view=ViewSlot.FRONT_FLAT,
            bbox=[40, 50, 80, 120],
            confidence=0.9,
            severity=SeverityLevel.MINOR,
            grade_eligible=True,
            needs_human_review=True,
            vlm_judge_attempted=True,
            vlm_verdict="confirm",
        ),
    ]
    result = PremiumGradeResult(
        comic_id="preaccept-fixture",
        current_grade="8.5",
        potential_grade="9.0",
        views=[ViewEvidence(
            view=ViewSlot.FRONT_FLAT,
            image_width=1000,
            image_height=1400,
            defects=defects,
        )],
        defects=defects,
    )
    before = result.model_dump(mode="json")
    sessions = build_audit_sessions_from_grading_result(AuditImportRequest(
        grade_result=before,
        import_id="preaccept-fixture",
        submitted_cover_image_uris={"front_flat": "/front.jpg"},
    ))
    proposals = {proposal.proposal_id: proposal for proposal in sessions[0].proposals}

    assert proposals["qualified-concurring"].status == "accepted"
    evidence = proposals["qualified-concurring"].vlm["evidence"]
    assert evidence["live_preaccept"] is True
    assert evidence["pre_accept_policy_version"] == "fixture-live-v1"
    assert evidence["pre_accept_reason"] == "live_preaccept_judge_conditioned_gate_met"
    assert proposals["qualified-nonconcurring"].status == "pending"
    assert proposals["nonqualifying-family"].status == "pending"
    assert proposals["needs-review-unchanged"].status == "needs_review"
    assert result.model_dump(mode="json") == before
    assert result.current_grade == "8.5"
    assert result.potential_grade == "9.0"


def test_live_preaccept_evaluation_rejects_warning_reason():
    evaluation = evaluate_live_preaccept(
        _policy(),
        family="corner_wear",
        verdict="confirm",
        review_reasons=["context=printed art risk"],
    )
    assert evaluation.pre_accept is False
    assert evaluation.reason == "live_preaccept_judge_rejection_predictive_review_reason"


@needs_private("scripts/run_audit_closeout.py")
def test_closeout_runner_smoke_on_fixture(tmp_path):
    export = tmp_path / "export.json"
    export.write_text(json.dumps({
        "exported_at": "2026-07-20T00:00:00Z",
        "candidate_count": 2,
        "candidates": [
            _candidate(1, family="corner_wear", verdict="confirm", final="accepted"),
            _candidate(2, family="corner_wear", verdict="confirm", final="rejected"),
        ],
    }), encoding="utf-8")
    monitor = tmp_path / "monitor.json"
    judge = tmp_path / "judge.json"
    cumulative = tmp_path / "cumulative.json"
    completed = subprocess.run([
        sys.executable,
        str(ROOT / "scripts/run_audit_closeout.py"),
        "--export-existing", str(export),
        "--monitor-out", str(monitor),
        "--judge-out", str(judge),
        "--cumulative-evidence", str(cumulative),
    ], cwd=ROOT, check=True, text=True, capture_output=True)

    assert monitor.exists()
    assert judge.exists()
    assert cumulative.exists()
    assert '"judge_agreement"' in completed.stdout
