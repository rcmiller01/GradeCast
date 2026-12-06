"""Regenerates the Audit fixtures as REAL served projections.

Loads each hand-authored grade_report body, validates it through the
backend's own GradeReport model (the exact object that
WorkspaceReadModel.to_dict() serialises via model_dump()), adds the real
served provenance/status fields, and writes the full projection envelope:

    {"metadata": {...}, "grade_report": {...}, "provenance": {...}}

Run from impressable-node/ with its venv:
    .venv/bin/python ../mobile/android/app/src/test/resources/fixtures/generate_projected_fixtures.py
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[7] / "impressable-node"))

from app.core.provenance import ProvenanceHeader  # noqa: E402
from app.core.workspace_read_model import GradeReport  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent


def header() -> dict:
    # Real ProvenanceHeader shape (app/core/provenance.py): versions +
    # run id only. No audit_lock object exists anywhere in the projection.
    return ProvenanceHeader(
        schema_version="1.0.0",
        rubric_version="a" * 64,
        policy_version="b" * 64,
        harness_version="unknown",
        model_refs={"yolo": "yolo26s", "qwen": "qwen3-vl-235b-a22b-instruct"},
        pipeline_run_id="00000000-0000-4000-8000-000000000001",
        created_at="2026-08-23T00:00:00+00:00",
    ).model_dump()


CASES = {
    # name: (grade_report overrides beyond the existing file's body)
    "audit_uncapped_projected.json": {
        "grading_status": "complete",
        "audit_locked": False,
        "views_analyzed": 2,
    },
    "audit_capped_projected.json": {
        "grading_status": "complete",
        "audit_locked": True,
        "views_analyzed": 2,
    },
    "audit_count_penalty_projected.json": {
        "grading_status": "complete",
        "audit_locked": False,
        "views_analyzed": 1,
    },
}


def main() -> None:
    for name, extra in CASES.items():
        path = HERE / name
        current = json.loads(path.read_text())
        body = dict(current["grade_report"])
        body.setdefault("comic_id", current.get("metadata", {}).get("comic_id", "comic-9"))
        body.update(extra)
        report = GradeReport.model_validate(body)
        projected = {
            "metadata": current.get("metadata", {"comic_id": body["comic_id"]}),
            "grade_report": report.model_dump(),
            "provenance": header(),
        }
        path.write_text(json.dumps(projected, indent=1) + "\n")
        print(f"wrote {name}: status={report.grading_status} locked={report.audit_locked} views={report.views_analyzed}")


if __name__ == "__main__":
    main()
