"""The guided audit, server side (alpha plan M2.2, part 1).

What the audit must hand the grade: a band the tester can choose with its description in front of them,
whether a crease breaks the colour, how many defects a box holds, and whether a detached cover is off one
staple or off altogether. And the level grade, kept beside the locked grade as a shadow reading that no
tester is shown. Synthetic data only.
"""
import importlib.util
import json
import re
from datetime import datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.core.audit_guide import audit_guide
from app.core.audit_levels import grade_levels, load_table
from app.core.level_grading import LevelItem
from app.models.audit import AuditEventCreate, AuditProposalUpsert
from app.models.db_models import AuditProposal, CaptureAuditReview, PremiumGradeRecord
from app.services import capture_audit_queue as queue
from app.services import capture_result
from tests.test_capture_result import audit, book, db, lock, store  # noqa: F401  (fixtures and helpers)
from tests.private_files import needs_private

ROOT = Path(__file__).resolve().parents[1]
DRAFT = ROOT.parent / "docs" / "PLAN_20261111_grade_level_table_draft.md"


def added(front, proposal_id, family, **fields):
    """Draw one more box on the front cover, with the event the review rules ask for."""
    front.proposals.append(AuditProposalUpsert(id=proposal_id, family=family, originalFamily=family, bbox=[100, 100, 300, 200],
                                               status="accepted", source="manual", **fields))
    front.audit_log.append(AuditEventCreate(
        event_id=f"add-{proposal_id}-{front.audit_session_id}", client_event_id=f"add-{proposal_id}-{front.audit_session_id}",
        reviewer_id="owner", online_state="online", display={"action": "Draw box", "details": "Synthetic"},
        audit_session_id=front.audit_session_id, proposal_id=proposal_id, view=front.view, event_type="box_added",
        created_at_client=datetime.now(), source_models=front.source_models, before={"proposal_exists": False},
        after={"bbox": [100, 100, 300, 200], "family": family, "status": "accepted"}))


def shadow(db, submission):
    record = db.query(PremiumGradeRecord).filter_by(submission_id=submission.id, status="confirmed").one()
    return record.telemetry_snapshot["level_grade"]      # the locked grade's own reading since Track G wiring (12 Nov)


# --- the guide the audit shows ---------------------------------------------------------------------

@needs_private("docs/PLAN_20261111_grade_level_table_draft.md")
def test_the_band_descriptions_in_code_are_the_ones_in_the_document():
    section = DRAFT.read_text(encoding="utf-8").split("## 3. What each band looks like")[1].split("Fixed points outside the bands")[0]
    rows = [line for line in section.splitlines() if line.startswith("| ") and not line.startswith(("| Kind", "|---"))]
    named = {"spine roll": ["spine_roll"], "spine split": ["spine_split"]}
    # Keep checking the printed November guide against its own archived version.
    guide, seen = json.loads((ROOT / "app/config/audit_guide_v1.json").read_text()), set()
    for line in rows:
        cells = [cell.strip() for cell in line.split("|")[1:-1]]
        kinds = re.findall(r"`([a-z_]+)`", cells[0]) or named[cells[0].split(":")[0]]
        for kind in kinds:
            assert guide["kinds"][kind]["descriptions"] == cells[1:], kind
            seen.add(kind)
    assert seen == set(guide["kinds"]) - {"detached_cover"}
    assert set(guide["kinds"]) == set(load_table()["kinds"])


def test_the_guide_says_what_to_ask_for_each_kind():
    guide = audit_guide()
    assert guide["bands"] == ["Trace", "Minor", "Moderate", "Major", "Severe"]
    assert guide["kinds"]["tear_chip"]["descriptions"] == ["tear or chip up to 1/8 in", "tear or chip over 1/8 in to 1/4 in", "tear over 1/4 in to 1/2 in", "tear over 1/2 in to 1 in", "tear over 1 in"]
    assert guide["kinds"]["tear_chip"]["measured_by"] == "length"
    asks = {kind for kind, entry in guide["kinds"].items() if entry["asks_colour_break"]}
    assert asks == {"crease_bend", "spine_stress", "spine_issue"}      # spine damage is graded as ticks (round 3)
    assert [state["id"] for state in guide["kinds"]["detached_cover"]["states"]] == ["one_staple", "detached", "detached_split"]
    assert all(state["label"] for state in guide["kinds"]["detached_cover"]["states"])
    assert "descriptions" not in guide["kinds"]["detached_cover"]
    assert not any(key in str(guide) for key in ("levels", "lowest", "9.8", "exponent"))      # what to look for, never what it costs


def test_spine_damage_is_counted_ticks_with_the_band_from_the_count():
    """Robert, 13 Nov 2026: "Spine damage" is ticks, so the tester counts them and says if the colour is broken; the
    band comes from the count (1-2 Trace, 3-5 Minor, 6-10 Moderate, 11-20 Major, over 20 Severe)."""
    entry = audit_guide()["kinds"]["spine_issue"]
    assert entry["label"] == "Spine damage" and entry["measured_by"] == "count"
    assert entry["count_bands"] == [2, 5, 10, 20]
    assert entry["descriptions"] == ["1 or 2 ticks", "3 to 5 ticks", "6 to 10 ticks", "11 to 20 ticks", "more than 20 ticks"]
    assert entry["asks_colour_break"] is True


def test_edge_wear_is_its_own_kind_lighter_than_surface_wear():
    """Robert, 13 Nov 2026: wear along an edge was too harsh as a tear (sized like a tear) or as surface wear (sized by
    area). Its own kind, one step lighter than surface wear, each band a length and a look."""
    guide = audit_guide()
    entry = guide["kinds"]["edge_wear"]
    assert entry["label"] == "Edge wear" and entry["measured_by"] == "length" and entry["asks_colour_break"] is False
    assert entry["descriptions"] == ["up to 1 in, slight rubbing", "up to 3 in, light wear, colour intact",
                                     "up to one edge, or small colour breaks", "more than one edge, or frayed",
                                     "most edges, or worn through to paper"]
    assert guide["offered"].index("edge_wear") == guide["offered"].index("surface_wear") + 1
    assert load_table()["kinds"]["edge_wear"] == {"levels": [9.6, 9.2, 9.0, 8.0, 7.0], "lowest": 6.5}


def test_a_book_with_edge_wear_locks_with_edge_wear_graded(db, store):
    worn, _ = book(db)
    audit(db, store, worn, extra=lambda _body, front, _back: added(front, "edges", "edge_wear", severityBand=3))
    lock(db, store, worn)
    expected = grade_levels([LevelItem("corner", "corner_wear", 4), LevelItem("crease", "crease_bend", 2),
                             LevelItem("missed-stain", "stain", 3), LevelItem("edges", "edge_wear", 3)])
    assert shadow(db, worn)["grade"] == expected.grade
    assert "edge_wear" in {line["kind"] for line in shadow(db, worn)["kinds"]}
    assert capture_result.TYPE_LABELS["edge_wear"] == "edge wear"


def test_every_kind_the_audit_offers_can_be_locked_and_graded():
    from app.services.audit_grade_lock import _CLASS_IDS

    guide = audit_guide()
    assert len(guide["offered"]) == 17 and len(set(guide["offered"])) == 17
    for kind in guide["offered"]:
        assert kind in _CLASS_IDS and kind in guide["kinds"] and kind in load_table()["kinds"], kind
    assert "spine_stress" not in guide["offered"]          # Robert, 12 Nov: roll and split offered, no separate ticks


def test_the_review_carries_the_guide_before_and_after_a_save(db, store):
    submission, _job = book(db)
    fresh = queue.read_review(db, store, "owner", submission.id)
    assert fresh["guide"] == audit_guide() and fresh["guide"]["check_by_eye"] == capture_result.CHECK_BY_EYE
    audit(db, store, submission, complete=False)
    assert queue.read_review(db, store, "owner", submission.id)["guide"] == audit_guide()


# --- what a box can now say ------------------------------------------------------------------------

def test_a_box_says_how_many_defects_it_holds_and_whether_the_colour_is_broken(db, store):
    submission, _job = book(db)

    def three_bends(_body, _front, back):
        crease = next(p for p in back.proposals if p.proposal_id == "crease")
        crease.defect_count, crease.color_break = 3, False

    saved = audit(db, store, submission, extra=three_bends)
    crease = next(p for case in saved["cases"] for p in case["proposals"] if p["id"] == "crease")
    assert (crease["defectCount"], crease["colorBreak"]) == (3, False)
    row = db.query(AuditProposal).filter_by(proposal_id="crease", user_id="owner").one()
    assert (row.defect_count, row.color_break) == (3, False)


def test_a_colour_break_nobody_read_is_not_recorded_as_not_broken(db, store):
    """The pipeline's record defaults to False. Imported as False it would read as "a person said the colour holds"."""
    from types import SimpleNamespace

    from tests.test_capture_result import ai_result

    submission, _job = book(db)
    unread = queue.read_review(db, store, "owner", submission.id)
    assert all(p.get("colorBreak") is None for case in unread["cases"] for p in case["proposals"])

    said = ai_result()
    said.defects[2].color_break = True
    said.defects[0].severity_assessment.color_break = False
    read = queue.read_review(db, SimpleNamespace(read=lambda _key: said.model_dump_json().encode()), "owner", submission.id)
    by_id = {p["id"]: p for case in read["cases"] for p in case["proposals"]}
    assert (by_id["crease"]["colorBreak"], by_id["corner"]["colorBreak"], by_id["tear"].get("colorBreak")) == (True, False, None)


@pytest.mark.parametrize("count", [0, -1, 51])
def test_a_count_must_be_a_sensible_number(count):
    with pytest.raises(ValueError):
        AuditProposalUpsert(id="p", family="crease_bend", bbox=[1, 1, 2, 2], defectCount=count)


def test_a_detached_cover_says_how_far_off_it_is():
    assert AuditProposalUpsert(id="p", family="detached_cover", bbox=[1, 1, 2, 2], attachmentState="one_staple").attachment_state == "one_staple"
    with pytest.raises(ValueError):
        AuditProposalUpsert(id="p", family="detached_cover", bbox=[1, 1, 2, 2], attachmentState="hanging by a thread")


# --- the lock ---------------------------------------------------------------------------------------

def test_locking_keeps_the_level_grade_as_a_shadow_reading_nobody_is_shown(db, store):
    submission, _job = book(db)
    audit(db, store, submission)
    shown = lock(db, store, submission)
    reading = shadow(db, submission)
    expected = grade_levels([LevelItem("corner", "corner_wear", 4), LevelItem("crease", "crease_bend", 2),
                             LevelItem("missed-stain", "stain", 3)])
    assert (reading["grade"], reading["score"]) == (expected.grade, expected.score)
    assert reading["table_version"] == load_table()["version"] and reading["items"] == 3
    assert {line["kind"] for line in reading["kinds"]} == {"corner_wear", "crease_bend", "stain"}
    assert reading["after_pressing"]["grade"] == expected.after_pressing.grade
    for payload in (shown, capture_result.read_result(db, "owner", submission.id)):
        assert shown["state"] == "ready"
        assert not any(word in str(payload).lower() for word in ("shadow", "score", "level_grade", "points"))


def test_the_shadow_reading_uses_the_count_and_the_colour_break(db, store):
    plain, _ = book(db)
    audit(db, store, plain)
    lock(db, store, plain)
    counted, _ = book(db)

    def three_creases(_body, _front, back):
        crease = next(p for p in back.proposals if p.proposal_id == "crease")
        crease.defect_count, crease.severity_band, crease.color_break = 3, 4, True

    audit(db, store, counted, extra=three_creases)
    lock(db, store, counted)
    expected = grade_levels([LevelItem("corner", "corner_wear", 4), LevelItem("crease", "crease_bend", 4, count=3, colour_broken=True),
                             LevelItem("missed-stain", "stain", 3)])
    assert shadow(db, counted)["grade"] == expected.grade
    assert float(shadow(db, counted)["grade"]) < float(shadow(db, plain)["grade"])


def test_a_spine_damage_box_is_graded_once_at_the_band_its_tick_count_gives(db, store):
    """The band already says how many ticks there are, so the count is not added again: 8 ticks (Moderate) grade as
    one Moderate run of ticks, not eight of them."""
    counted, _ = book(db)
    audit(db, store, counted, extra=lambda _body, front, _back: added(front, "ticks", "spine_issue", severityBand=3,
                                                                       defectCount=8, colorBreak=True))
    lock(db, store, counted)
    expected = grade_levels([LevelItem("corner", "corner_wear", 4), LevelItem("crease", "crease_bend", 2),
                             LevelItem("missed-stain", "stain", 3), LevelItem("ticks", "spine_stress", 3, count=1, colour_broken=True)])
    assert shadow(db, counted)["grade"] == expected.grade


@pytest.mark.parametrize("state, alone", [("one_staple", "7.0"), ("detached", "4.0"), ("detached_split", "1.8")])
def test_an_accepted_detached_cover_locks_without_a_severity(db, store, state, alone):
    submission, _job = book(db)
    fields = {"attachmentState": state} if state else {}
    audit(db, store, submission, extra=lambda _body, front, _back: added(front, "cover-off", "detached_cover", **fields))
    result = lock(db, store, submission)                                   # used to answer 409: no severity on the box
    assert result["state"] == "ready" and any(d["id"] == "cover-off" and d["status"] == "added" for d in result["defects"])
    kinds = {line["kind"]: line["level"] for line in shadow(db, submission)["kinds"]}
    assert kinds["detached_cover"] == alone


def test_the_result_says_how_many_a_box_holds_and_how_far_off_a_cover_is(db, store):
    submission, _job = book(db)

    def answers(_body, front, back):
        crease = next(p for p in back.proposals if p.proposal_id == "crease")
        crease.defect_count = 3
        added(front, "cover-off", "detached_cover", attachmentState="one_staple")

    audit(db, store, submission, extra=answers)
    rows = {d["id"]: d for d in lock(db, store, submission)["defects"]}
    assert (rows["crease"]["count"], rows["crease"]["state"]) == (3, None)
    assert (rows["cover-off"]["count"], rows["cover-off"]["state"], rows["cover-off"]["severity"]) == (None, "Off one staple", None)
    assert (rows["corner"]["count"], rows["corner"]["state"]) == (None, None)             # one defect is not worth saying
    assert (rows["tear"]["status"], rows["tear"]["count"], rows["tear"]["state"]) == ("rejected", None, None)


# A level reading that cannot be worked out used to be recorded and the lock went ahead on today's
# engine. Since the level grade is the locked grade (12 Nov) the lock stops instead:
# tests/test_level_grade_wired.py::test_when_the_level_grade_cannot_be_worked_out_the_audit_is_not_locked


# --- the database ------------------------------------------------------------------------------------

def test_the_migration_adds_the_two_columns_and_nothing_else():
    spec = importlib.util.spec_from_file_location("m034", ROOT / "migrations" / "versions" / "034_guided_audit.py")
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert (migration.revision, migration.down_revision) == ("034_guided_audit", "033_service_switches")
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(sa.text("create table audit_proposals (id varchar(36) primary key, family varchar(100))"))
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        columns = {column["name"]: column for column in sa.inspect(connection).get_columns("audit_proposals")}
        assert set(columns) == {"id", "family", "defect_count", "attachment_state"}
        assert columns["defect_count"]["nullable"] and columns["attachment_state"]["nullable"]
    assert {"defect_count", "attachment_state"} <= set(AuditProposal.__table__.c.keys())


# --- how long an audit takes (the plan's "median time is recorded") -------------------------------

def timed(db, store, submission, seconds, editor="guided", complete=True):
    def clock(body, _front, _back):
        body.active_seconds, body.editor = seconds, editor
    return audit(db, store, submission, extra=clock, complete=complete)


def test_a_save_keeps_the_time_spent_and_which_editor_was_used(db, store):
    submission, _job = book(db)
    saved = timed(db, store, submission, 95, complete=False)
    assert (saved["active_seconds"], saved["editor"]) == (95, "guided")
    reread = queue.read_review(db, store, "owner", submission.id)
    assert (reread["active_seconds"], reread["editor"]) == (95, "guided")


def test_the_time_spent_never_goes_backwards_and_a_save_without_one_keeps_it(db, store):
    submission, _job = book(db)
    first = timed(db, store, submission, 200, complete=False)

    def again(seconds):
        review = queue.read_review(db, store, "owner", submission.id)
        from uuid import uuid4

        from app.models.capture_audit import CaptureAuditSave
        body = CaptureAuditSave.model_validate({"version": review["version"], "job_id": review["job_id"], "mutation_id": str(uuid4()),
                                                "cases": review["cases"], "selected_case_id": review["selected_case_id"], "state": "in_review"})
        body.active_seconds = seconds
        return queue.save_review(db, store, "owner", submission.id, body)

    assert first["active_seconds"] == 200
    assert again(40)["active_seconds"] == 200           # another browser that started its count from nothing
    assert again(None)["active_seconds"] == 200         # an older client that sends no time
    assert again(260)["active_seconds"] == 260


@pytest.mark.parametrize("seconds", [-1, 7 * 86400 + 1])
def test_a_time_that_makes_no_sense_is_refused(seconds):
    from uuid import uuid4

    from app.models.capture_audit import CaptureAuditSave
    def save(value):
        return CaptureAuditSave.model_validate({"version": 0, "job_id": "j", "mutation_id": str(uuid4()), "active_seconds": value,
                                                "cases": [{"id": "c", "title": "t", "view": "front_flat", "proposals": []}]})

    assert save(10).active_seconds == 10               # the same save with a sensible time is taken
    with pytest.raises(ValueError):
        save(seconds)


def test_the_operator_can_read_the_median_time_of_completed_audits(db, store):
    assert queue.audit_time_summary(db) == {"completed": 0, "timed": 0, "median_seconds": None, "p90_seconds": None, "by_editor": {}}
    for seconds, editor in ((300, "guided"), (600, "guided"), (900, "full")):
        submission, _job = book(db)
        timed(db, store, submission, seconds, editor)
    unfinished, _job = book(db)
    timed(db, store, unfinished, 5000, complete=False)             # not completed: not counted
    untimed, _job = book(db)
    audit(db, store, untimed)                                      # completed with no time: counted as completed only
    summary = queue.audit_time_summary(db)
    assert (summary["completed"], summary["timed"], summary["median_seconds"], summary["p90_seconds"]) == (4, 3, 600, 900)
    assert summary["by_editor"] == {"guided": {"timed": 2, "median_seconds": 450}, "full": {"timed": 1, "median_seconds": 900}}
    assert queue.audit_time_summary(db, user_id="someone-else")["completed"] == 0


def test_a_stored_time_of_true_is_not_one_second(db, store):
    submission, _job = book(db)
    timed(db, store, submission, 300)
    review = db.query(CaptureAuditReview).filter(CaptureAuditReview.state == "completed").one()
    review.snapshot = {**review.snapshot, "active_seconds": True}
    db.commit()
    summary = queue.audit_time_summary(db)
    assert (summary["completed"], summary["timed"], summary["median_seconds"]) == (1, 0, None)


def test_the_audit_times_command_prints_the_summary_in_plain_words():
    spec = importlib.util.spec_from_file_location("audit_times", ROOT / "scripts" / "audit_times.py")
    command = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(command)
    text = command.render({"completed": 4, "timed": 3, "median_seconds": 600, "p90_seconds": 905,
                           "by_editor": {"guided": {"timed": 2, "median_seconds": 450}, "full": {"timed": 1, "median_seconds": 900}}})
    assert text.splitlines() == [
        "Completed audits: 4, of which 3 carry a time.",
        "Median time: 10 min 0 s. Nine in ten took 15 min 5 s or less.",
        "  guided audit: 2 timed, median 7 min 30 s",
        "  full editor: 1 timed, median 15 min 0 s",
    ]
    assert command.render({"completed": 2, "timed": 0, "median_seconds": None, "p90_seconds": None, "by_editor": {}}).splitlines() == [
        "Completed audits: 2, of which 0 carry a time.", "No completed audit carries a time yet."]
