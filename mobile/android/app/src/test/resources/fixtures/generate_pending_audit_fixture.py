"""
Extends the WO-F projected fixtures with a REAL pending_audit projection
(WO-H P1-2): current_grade=None, grading_status=pending_audit,
audit_lock_required=True, serialized by the backend's own GradeReport model,
exactly like generate_projected_fixtures.py does for the complete cases.

Run from impressable-node/ with its venv:
    .venv/bin/python ../mobile/android/app/src/test/resources/fixtures/generate_pending_audit_fixture.py
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[7] / "impressable-node"))

from app.core.provenance import ProvenanceHeader  # noqa: E402
from app.core.workspace_read_model import GradeReport  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent


def header() -> dict:
    return ProvenanceHeader(
        schema_version="1.0.0",
        rubric_version="a" * 64,
        policy_version="b" * 64,
        harness_version="unknown",
        model_refs={"yolo": "yolo26s", "qwen": "qwen3-vl-235b-a22b-instruct"},
        pipeline_run_id="00000000-0000-4000-8000-000000000002",
        created_at="2026-08-23T00:00:00+00:00",
    ).model_dump()


def main() -> None:
    base = json.loads((HERE / "audit_uncapped_projected.json").read_text())
    body = dict(base["grade_report"])
    body["comic_id"] = "comic-pending"
    body["current_grade"] = None
    body["potential_grade"] = None
    body["grading_status"] = "pending_audit"
    body["audit_lock_required"] = True
    body["audit_locked"] = False
    report = GradeReport.model_validate(body)
    projected = {
        "metadata": {"comic_id": "comic-pending"},
        "grade_report": report.model_dump(),
        "provenance": header(),
    }
    out = HERE / "audit_pending_audit_projected.json"
    out.write_text(json.dumps(projected, indent=1) + "\n")
    print(f"wrote {out.name}: status={report.grading_status} grade={report.current_grade} lock_required={report.audit_lock_required}")


if __name__ == "__main__":
    main()
