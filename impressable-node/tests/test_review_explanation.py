"""A review can change without a different detector family or severity."""
from copy import deepcopy

from app.models.audit import AuditEventType, AuditStatus, PageColor
from app.models.premium import DefectEvidence
from app.services import capture_audit_queue as queue, capture_result
from tests.test_audit_integrity import draft, edit, finish
from tests.test_capture_result import db  # noqa: F401
from tests.test_guided_audit import added


def test_count_only_relock_explains_previous_value_and_retains_the_original(db):
    original = DefectEvidence(id="corner", defect_type="corner_wear", class_id=1, view="front_flat",
                              bbox=[765, 48, 90, 120], confidence=.8)
    sub, store, body = draft(db, defects=[original])
    p = body.cases[0].proposals[0]
    p.status, p.defect_count = AuditStatus.ACCEPTED, 2
    first, record = finish(db, sub, store, body)
    saved = deepcopy(record.telemetry_snapshot)
    assert first["review_summary"]["compared_to"] == "worker"
    assert any("Count" in line and "2" in line for line in first["review_summary"]["changes"])
    queue.reopen_review(db, "owner", sub.id)
    again = edit(db, store, sub)
    again.cases[0].proposals[0].defect_count = 20
    shown, revision = finish(db, sub, store, again)
    assert shown["grade"] != first["grade"]
    assert shown["review_summary"]["compared_to"] == "prior_review"
    line, = shown["review_summary"]["changes"]
    assert "Count" in line and "2 → 20" in line
    evidence = revision.telemetry_snapshot["audit_revision"]
    assert evidence["original"] == saved["audit_revision"]["original"]
    assert evidence["reviewed"]["rows"][0]["defectCount"] == 20
    assert evidence["original"]["rows"][0]["defectCount"] is None
    delta, = evidence["edits"]
    assert delta["before"] == 2 and delta["after"] == 20
    assert record.telemetry_snapshot["audit_revision"] == saved["audit_revision"]
    assert capture_result.read_result(db, "owner", sub.id) == shown
    assert "_worker_evidence" not in queue.read_review(db, store, "owner", sub.id)


def test_revision_distinguishes_geometry_attachments_colour_page_and_omissions(db):
    sub, store, body = draft(db, page="white")
    added(body.cases[0], "crease", "crease_bend", severityBand=3)
    added(body.cases[0], "off", "detached_cover", attachmentState="one_staple")
    added(body.cases[0], "gone", "corner_wear", severityBand=1)
    finish(db, sub, store, body)
    queue.reopen_review(db, "owner", sub.id)
    again = edit(db, store, sub)
    crease, cover, _ = again.cases[0].proposals
    crease.bbox, crease.color_break = [60, 30, 260, 130], False
    cover.attachment_state = "detached"
    again.cases[0].proposals.pop()
    created = next(e for e in again.cases[0].audit_log if e.proposal_id == "gone")
    again.cases[0].audit_log.insert(0, created.model_copy(update={
        "event_id": "removed", "client_event_id": "removed", "event_type": AuditEventType.BOX_DELETED,
        "before": created.after, "after": created.before,
    }))
    again.cases[0].page_color = PageColor.TAN
    shown, revision = finish(db, sub, store, again)
    edits = {e["field"]: e for e in revision.telemetry_snapshot["audit_revision"]["edits"]}
    assert set(edits) == {"bbox", "colorBreak", "attachmentState", "pageColor", "removed"}
    assert edits["colorBreak"]["before"] is None and edits["colorBreak"]["after"] is False
    assert edits["bbox"]["before"] == [100, 100, 300, 200]
    assert edits["bbox"]["after"] == [60, 30, 260, 130]
    assert edits["attachmentState"]["before"] == "one_staple"
    assert edits["removed"]["id"] == "gone"
    assert shown["review_summary"]["page"] == "tan"
    assert len(shown["review_summary"]["changes"]) == 5


def test_linked_observations_show_the_one_resolved_answer_without_changing_either_review_row(db):
    sub, store, body = draft(db)
    added(body.cases[0], "f", "tear_chip", severityBand=3)
    added(body.cases[2], "a", "tear_chip", severityBand=5)
    shown, _ = finish(db, sub, store, body)
    summary = shown["review_summary"]
    assert (summary["observed_boxes"], summary["linked_pairs"], summary["counted_boxes"]) == (2, 1, 1)
    flat, angle = shown["defects"]
    assert flat["severity"] == "Moderate" and angle["severity"] == "Severe"
    assert flat["counted"] and not angle["counted"]
    assert "Severe" in flat["grade_note"] and "once" in angle["grade_note"]
    assert "worker" not in str(shown["defects"])
