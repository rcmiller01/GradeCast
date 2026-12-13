"""The level table's grade is the locked grade (alpha plan Track G, 12 Nov 2026).

Robert, 12 Nov, on decision 4 ("wire the level engine into the product in place of today's engine"):
"Yes, wire it now". On the level table's two open points: keep the draft's way of adding short and long
defects, and in the audit "add spine roll and split, spine ticks are too similar to tear/chip to easily
differentiate; fully split spines will be detached cover", with a spine box kept as plain "Spine damage"
graded as ticks, as in round 3 (the reading that passed on the 97 books).

So, for the grade locked from a tester's audit:
- it is the level table's grade of the boxes the tester kept, with the band, count, colour break and
  detached-cover state they recorded;
- a box kept as ``spine_issue`` ("Spine damage") is read as ``spine_stress`` (ticks); a spine roll or
  split is graded as itself;
- today's engine's grade is kept beside it in the record, for comparison, and shown to nobody;
- when the level grade cannot be worked out, the audit is not locked: no other engine's grade is shown
  in its place.

The AI's grade before the audit is not changed here: on real books the AI proposes about 300 boxes and
the level table floors them at 0.5 as today's engine does (measured on the three saved 12 Oct results).
Synthetic data only.
"""
import pytest
from fastapi import HTTPException

from app.core.audit_guide import audit_guide
from app.core.audit_levels import grade_levels
from app.core.level_grading import LevelItem, grade_levels as november
from app.models.db_models import PremiumGradeRecord
from app.services import audit_grade_lock, capture_result
from tests.test_capture_result import audit, book, db, lock, store  # noqa: F401  (fixtures and helpers)
from tests.test_guided_audit import added

KEPT = [LevelItem("corner", "corner_wear", 4), LevelItem("crease", "crease_bend", 2), LevelItem("missed-stain", "stain", 3)]


def confirmed(db, submission):
    return db.query(PremiumGradeRecord).filter_by(submission_id=submission.id, status="confirmed").one()


def test_the_locked_grade_is_the_level_grade_of_what_the_tester_kept(db, store):
    submission, _job = book(db)
    audit(db, store, submission)
    shown = lock(db, store, submission)
    expected = grade_levels(KEPT)
    record = confirmed(db, submission)
    assert shown["grade"] == expected.grade == record.grade_result["current_grade"] == str(record.current_grade)
    potential = expected.after_pressing.grade if expected.after_pressing else expected.grade
    assert record.grade_result["potential_grade"] == potential


def test_a_spine_box_kept_as_spine_damage_is_graded_as_ticks(db, store):
    submission, _job = book(db)
    audit(db, store, submission, extra=lambda _body, front, _back: added(front, "spine", "spine_issue", severityBand=3, defectCount=8))
    shown = lock(db, store, submission)
    as_ticks = grade_levels(KEPT + [LevelItem("spine", "spine_stress", 3)])
    assert shown["grade"] == as_ticks.grade
    assert grade_levels(KEPT + [LevelItem("spine", "spine_issue", 3)]).grade != as_ticks.grade      # the reading matters here


@pytest.mark.parametrize("family, band", [("spine_roll", 3), ("spine_split", 2)])
def test_a_spine_roll_or_split_is_graded_as_itself(db, store, family, band):
    submission, _job = book(db)
    audit(db, store, submission, extra=lambda _body, front, _back: added(front, "spine", family, severityBand=band,
                                                                    attachmentState="partial_split" if family == "spine_split" else None))
    assert lock(db, store, submission)["grade"] == grade_levels(KEPT + [LevelItem("spine", family, band)]).grade


def test_a_fully_split_spine_is_a_detached_cover(db, store):
    submission, _job = book(db)
    audit(db, store, submission, extra=lambda _body, front, _back: added(front, "split", "detached_cover", attachmentState="detached_split"))
    items = KEPT + [LevelItem("split", "detached_cover", 0, state="detached_split")]
    assert november(items).grade == "1.0"
    expected = grade_levels(items)
    assert lock(db, store, submission)["grade"] == expected.grade == "1.8"
    snapshot = confirmed(db, submission).telemetry_snapshot
    assert snapshot["cross_side_link_shadow"]["grade_with_corner_links"]["grade"] == expected.grade
    assert snapshot["level_grade"]["table_version"] == expected.table_version
    assert float(expected.grade) <= 1.8               # a full split holds the book at 1.8 or lower, with the rest added


def test_todays_engine_grade_is_kept_beside_it_and_shown_to_nobody(db, store):
    submission, _job = book(db)
    audit(db, store, submission)
    shown = lock(db, store, submission)
    telemetry = confirmed(db, submission).telemetry_snapshot
    assert telemetry["level_grade"]["grade"] == shown["grade"] and telemetry["level_grade"]["items"] == 3
    assert telemetry["level_grade"]["spine_issue_read_as"] == "spine_stress"
    previous = telemetry["previous_engine_grade"]
    assert set(previous) == {"current_grade", "potential_grade"} and float(previous["current_grade"]) >= 0.5
    assert "shadow_level_grade" not in telemetry
    for payload in (shown, capture_result.read_result(db, "owner", submission.id)):
        assert not any(word in str(payload).lower() for word in ("previous_engine", "level_grade", "score", "points"))


def test_when_the_level_grade_cannot_be_worked_out_the_audit_is_not_locked(db, store, monkeypatch):
    submission, _job = book(db)
    audit(db, store, submission)

    def broken(*_args, **_kwargs):
        raise ValueError("unknown kind")

    monkeypatch.setattr(audit_grade_lock, "grade_levels", broken)
    with pytest.raises(HTTPException) as refused:
        lock(db, store, submission)
    assert refused.value.status_code == 409 and "grade could not be worked out" in str(refused.value.detail)
    assert db.query(PremiumGradeRecord).filter_by(submission_id=submission.id, status="confirmed").count() == 0


def test_the_guided_audit_offers_spine_roll_and_split_and_no_separate_ticks():
    offered = audit_guide()["offered"]
    assert {"spine_issue", "spine_roll", "spine_split", "detached_cover"} <= set(offered)
    assert "spine_stress" not in offered
    assert offered.index("spine_issue") < offered.index("spine_roll") < offered.index("spine_split")
