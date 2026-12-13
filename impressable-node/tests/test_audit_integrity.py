"""Synthetic, five-view captures through the normal save, promotion and lock paths."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.models.audit import AuditStatus, PageColor
from app.models.capture_audit import CaptureAuditSave
from app.models.db_models import PremiumGradeRecord
from app.services import capture_audit_queue as queue
from tests.test_capture_result import ai_result, book, db, lock  # noqa: F401
from tests.test_guided_audit import added


def test_event_state_keeps_counts_and_three_colour_break_answers():
    from app.models.audit import AuditEventState

    for answer in (None, True, False):
        state = AuditEventState.model_validate({"defect_count": 21, "color_break": answer})
        saved = state.model_dump(mode="json", exclude_unset=True)
        assert saved == {"defect_count": 21, "color_break": answer}


def test_reviewer_can_select_the_existing_slightly_brittle_cap(db):
    sub, store, body = draft(db)
    body.cases[0].page_color = PageColor("slightly_brittle")
    shown, record = finish(db, sub, store, body)
    assert record.grade_result["page_quality"] == "slightly_brittle"
    assert shown["grade"] == "6.5"


def draft(db, *, page=None, defects=(), configure=None):
    submission, _ = book(db)
    result = ai_result()
    result.defects = list(defects)
    result.page_quality = page
    if configure:
        configure(result)
    source = db.query(PremiumGradeRecord).filter_by(submission_id=submission.id).one()
    source.grade_result = result.model_dump(mode="json")
    db.commit()
    store = SimpleNamespace(read=lambda key: result.model_dump_json().encode())
    return submission, store, edit(db, store, submission)


def edit(db, store, submission):
    review = queue.read_review(db, store, "owner", submission.id)
    return CaptureAuditSave(version=review["version"], job_id=review["job_id"], mutation_id=uuid4(),
                            cases=review["cases"], state="completed")


def finish(db, submission, store, body):
    queue.save_review(db, store, "owner", submission.id, body)
    shown = lock(db, store, submission)
    record = db.query(PremiumGradeRecord).filter_by(submission_id=submission.id, status="confirmed").one()
    assert shown["grade"] == record.grade_result["current_grade"]
    return shown, record


@pytest.mark.parametrize("original,choice,grade", [
    (None, "white", "9.2"), (None, "tan", "7.5"), ("white", "brittle", "3.5"),
    ("brittle", "white", "9.2"), ("tan", "unknown", "7.5"),
])
def test_paper_correction_on_last_view_drives_grade_pressing_and_linked_reading(db, original, choice, grade):
    sub, store, body = draft(db, page=original)
    added(body.cases[0], "tear", "tear_chip", severityBand=2)
    body.cases[-1].page_color = PageColor(choice)
    shown, record = finish(db, sub, store, body)
    assert shown["grade"] == record.grade_result["potential_grade"] == grade
    snapshot = record.telemetry_snapshot
    assert snapshot["cross_side_link_shadow"]["grade_with_corner_links"]["grade"] == grade
    effective = original if choice == "unknown" else choice
    assert record.grade_result["page_quality"] == effective
    assert snapshot["paper"]["original"] == original
    assert snapshot["paper"]["effective"] == effective
    assert db.get(PremiumGradeRecord, record.previous_version_id).grade_result["page_quality"] == original


def test_conflicting_choices_can_be_saved_but_must_be_resolved_before_finishing(db):
    sub, store, body = draft(db)
    body.cases[1].page_color = PageColor.TAN
    body.cases[2].page_color = PageColor.BRITTLE
    body.state = "in_review"
    queue.save_review(db, store, "owner", sub.id, body)
    with pytest.raises(HTTPException, match="page") as blocked:
        finish(db, sub, store, edit(db, store, sub))
    assert blocked.value.status_code == 422


@pytest.mark.parametrize("initial", [None, "white"])
def test_clearing_a_correction_on_reopen_returns_to_the_worker_paper_even_when_unknown(db, initial):
    sub, store, body = draft(db, page=initial)
    body.cases[0].page_color = PageColor.BRITTLE
    _, old = finish(db, sub, store, body)
    queue.reopen_review(db, "owner", sub.id)
    again = edit(db, store, sub)
    for case in again.cases:
        case.page_color = PageColor.UNKNOWN
    shown, current = finish(db, sub, store, again)
    assert old.grade_result["page_quality"] == "brittle"
    assert current.grade_result["page_quality"] == initial
    assert shown["review_summary"]["page"] == (initial or "unknown")
    assert float(shown["grade"]) > 3.5


def test_reopen_retains_the_chosen_paper_and_original_machine_value(db):
    sub, store, body = draft(db, page="white")
    body.cases[-1].page_color = PageColor.BRITTLE
    _, old = finish(db, sub, store, body)
    queue.reopen_review(db, "owner", sub.id)
    again = edit(db, store, sub)
    assert {c.page_color for c in again.cases} == {PageColor.BRITTLE}
    for c in again.cases:
        c.page_color = PageColor.TAN
    _, current = finish(db, sub, store, again)
    assert old.grade_result["page_quality"] == "brittle"
    assert current.telemetry_snapshot["paper"]["original"] == "white"
    assert current.grade_result["page_quality"] == "tan"


@pytest.mark.parametrize("count,band,grade", [
    (1, 1, "9.8"), (2, 1, "9.8"), (3, 2, "9.4"), (5, 2, "9.4"), (6, 3, "9.0"), (10, 3, "9.0"),
    (11, 4, "8.0"), (20, 4, "8.0"), (21, 5, "7.0"), (50, 5, "7.0"),
])
def test_tick_count_overrides_a_stale_band_in_save_and_lock(db, count, band, grade):
    sub, store, body = draft(db)
    added(body.cases[0], "run", "spine_issue", severityBand=5 if band == 1 else 1, defectCount=count)
    shown, record = finish(db, sub, store, body)
    assert shown["grade"] == grade
    assert record.telemetry_snapshot["cross_side_link_shadow"]["grade_with_corner_links"]["grade"] == grade
    again = edit(db, store, sub)
    tick = again.cases[0].proposals[0]
    assert (tick.defect_count, tick.severity_band) == (count, band)


def test_spine_ticks_must_be_explicitly_counted_even_when_a_band_was_imported(db):
    sub, store, body = draft(db)
    added(body.cases[0], "run", "spine_issue", severityBand=5)
    with pytest.raises(HTTPException, match="tick") as blocked:
        finish(db, sub, store, body)
    assert blocked.value.status_code == 422


def test_audit_grade_and_report_do_not_borrow_ranges_or_confidence_from_another_engine(db):
    from app.models.premium import PremiumGradeResult
    from app.core.workspace_read_model import WorkspaceReadModel
    sub, store, body = draft(db)
    added(body.cases[0], "one", "corner_wear", severityBand=3, defectCount=20)
    added(body.cases[2], "two", "corner_wear", severityBand=3, defectCount=20)
    shown, record = finish(db, sub, store, body)
    assert record.grade_result["grade_range"] is None
    assert record.grade_confidence is None and record.grade_result["grade_confidence"] is None
    assert record.grade_result["dimension_scores"] == {}
    comparison = record.telemetry_snapshot["comparison_metrics"]
    assert comparison["source"] == "previous_engine_grade" and comparison["grade_confidence"] is not None
    # Old locks are read without patching historical records.
    source = PremiumGradeResult.model_validate({**record.grade_result, "grade_range": [.5, 1], "grade_confidence": .88})
    assert source.defect_count == 1
    report = WorkspaceReadModel.from_result(source).grade_report
    assert report.current_grade == shown["grade"]
    assert report.grade_range is None and report.grade_confidence is None
    assert report.to_summary_card()["confidence"] is None and "88%" not in report.to_human_readable()
    assert not report.worst_defects and not report.caps_applied and not report.per_defect_attribution
    assert report.defects_accepted == 1
