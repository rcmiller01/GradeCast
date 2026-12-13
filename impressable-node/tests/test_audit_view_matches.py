"""Flat and angled observations of a synthetic copy, through save, promotion and grade lock."""
import itertools

import pytest

from app.core.audit_levels import grade_levels
from app.core.level_grading import LevelItem
from app.models.audit import AuditStatus
from app.models.db_models import PremiumGradeRecord
from app.models.premium import DefectEvidence, GeometryMetrics
from app.services import audit_grade_lock as lock
from app.services.locked_regions import POLICY_VERSION
from tests.test_audit_integrity import draft, finish
from tests.test_capture_result import db  # noqa: F401
from tests.test_guided_audit import added

HERE = [80, 80, 140, 160]
THERE = [810, 790, 870, 870]


def mark(body, slot, name, bbox, family="tear_chip", band=3, **answers):
    case = next(c for c in body.cases if c.view.value == slot)
    added(case, name, family, severityBand=band, **answers)
    case.proposals[-1].bbox = bbox
    return case.proposals[-1]


def detector(slot, name, box):
    x1, y1, x2, y2 = box
    return DefectEvidence(
        id=name, defect_type="tear_chip", view=slot, class_id=3, confidence=.8, consensus_count=2,
        bbox=[x1 * .9, y1 * 1.2, (x2-x1) * .9, (y2-y1) * 1.2],
        normalized_center=[(x1+x2)/2000, (y1+y2)/2000], geometry=GeometryMetrics(area_pct=45),
    )


def quarter_turn(result):
    """An angle shot sideways. Its bottom edge is the flat's right edge."""
    registrations = {}
    for side in ("front", "back"):
        flat, angle = side+"_flat", side+"_angled"
        image = next(v for v in result.views if v.view.value == angle)
        image.image_width, image.image_height = 1200, 900
        registrations[flat] = {
            "status": "anchored", "policy": POLICY_VERSION, "angled_view": angle,
            "matches": 400, "inliers": 350, "angled_size": [1200, 900], "flat_size": [900, 1200],
            "angled_to_flat": [[0, 1, 0], [-1, 0, 1200], [0, 0, 1]],
        }
    result.telemetry_snapshot = {"audit_registrations": registrations}


@pytest.mark.parametrize("original,final", [(None, HERE), (None, THERE), (HERE, THERE), (THERE, HERE)])
def test_only_the_audited_position_drives_matching_and_measures(db, original, final):
    defects = [] if not original else [detector("front_flat", "f", HERE), detector("front_angled", "a", original)]
    sub, store, body = draft(db, defects=defects)
    for slot, name, box in [("front_flat", "f", HERE), ("front_angled", "a", final)]:
        if not original:
            mark(body, slot, name, box)
        else:
            p = next(c for c in body.cases if c.view.value == slot).proposals[0]
            p.bbox, p.status, p.severity_band = box, AuditStatus.ACCEPTED, 3
    shown, record = finish(db, sub, store, body)
    same = final == HERE
    assert shown["grade"] == ("8.5" if same else "8.0")
    assert record.grade_result["defect_count"] == record.telemetry_snapshot["level_grade"]["items"] == (1 if same else 2)
    rows = {r["id"]: r for r in record.grade_result["defects"]}
    assert rows["a"]["is_duplicate"] is same and not rows["f"]["is_duplicate"]
    assert rows["a"]["normalized_center"] == pytest.approx([.11, .12] if same else [.84, .83])
    assert rows["a"]["geometry"]["area_pct"] == pytest.approx(.48)
    if original:
        assert db.get(PremiumGradeRecord, record.previous_version_id).grade_result["defects"][1]["geometry"]["area_pct"] == 45


def test_severe_angle_wins_without_mutating_the_flat_answer(db):
    sub, store, body = draft(db)
    mark(body, "front_flat", "f", HERE, band=3)
    mark(body, "front_angled", "a", HERE, band=5)
    shown, record = finish(db, sub, store, body)
    assert shown["grade"] == "6.5"
    assert record.telemetry_snapshot["cross_side_link_shadow"]["grade_with_corner_links"]["grade"] == "6.5"
    pair, = record.telemetry_snapshot["audit_view_matches"]["pairs"]
    assert pair["flat"]["band"] == 3 and pair["angled"]["band"] == 5
    assert pair["resolved"]["band"] == 5 and pair["band_source"] == "front_angled"
    assert record.grade_result["audit_lock"]["locked_defect_ids"] == ["f"]
    assert body.cases[0].proposals[0].severity_band == 3


def test_rotated_angles_pair_corners_spines_and_both_missing_pieces(db):
    sub, store, body = draft(db, configure=quarter_turn)
    for side in ("front", "back"):
        flat, angle = side+"_flat", side+"_angled"
        mark(body, flat, side+"corner", [20, 30, 80, 90], "corner_wear", 2)
        mark(body, angle, side+"tip", [910, 20, 970, 80], "corner_wear", 4)
        x = 10 if side == "front" else 930
        mark(body, flat, side+"run", [x, 55, x+60, 970], "spine_issue", 2, defectCount=4, colorBreak=True)
        mark(body, angle, side+"ticks", [30, x, 945, x+60], "spine_issue", 4, defectCount=11, colorBreak=False)
    for x in (430, 720):
        mark(body, "front_flat", "piece"+str(x), [x, 30, x+100, 60], "missing_piece", 2, attachmentState="sized_piece")
        mark(body, "front_angled", "hole"+str(x), [940, x, 970, x+100], "missing_piece", 2, attachmentState="sized_piece")
    mark(body, "centerfold", "extra", [20, 30, 80, 90], "corner_wear", 2)
    _, record = finish(db, sub, store, body)
    matches = record.telemetry_snapshot["audit_view_matches"]
    assert len(matches["pairs"]) == 6 and len(record.grade_result["defects"]) == 13
    assert record.telemetry_snapshot["level_grade"]["items"] == 7
    assert all(p["method"] == "registration" for p in matches["pairs"])
    for p in matches["pairs"]:
        if p["family"] == "spine_issue":
            assert p["resolved"]["count"] == 11 and p["resolved"]["color_break"] is True
            assert p["color_source"].endswith("_flat")
            assert p["count_source"].endswith("_angled")
    expected = grade_levels([LevelItem("f", "spine_stress", 4, 1, True), LevelItem("b", "spine_stress", 4, 1, True),
                             LevelItem("1", "corner_wear", 4), LevelItem("2", "corner_wear", 4),
                             LevelItem("3", "corner_wear", 2), LevelItem("x", "missing_piece", 2),
                             LevelItem("y", "missing_piece", 2)])
    assert record.telemetry_snapshot["level_grade"]["score"] == expected.score


@pytest.mark.parametrize("field,value", [
    ("status", "registration_failed_independent_views"), ("angled_view", "back_angled"),
    ("inliers", 4), ("matches", 2000), ("angled_size", [900, 1200]),
    ("angled_to_flat", [[0, 0, 0]] * 3), ("angled_to_flat", [[1, 1]]),
])
def test_bad_weak_or_wrong_registration_does_not_authorize_a_match(db, field, value):
    def configure(result):
        quarter_turn(result)
        result.telemetry_snapshot["audit_registrations"]["front_flat"][field] = value
    sub, store, body = draft(db, configure=configure)
    mark(body, "front_flat", "f", HERE)
    mark(body, "front_angled", "a", HERE)
    _, record = finish(db, sub, store, body)
    assert record.telemetry_snapshot["level_grade"]["items"] == 2


def test_conflicting_candidates_do_not_chain_or_depend_on_row_order(db, monkeypatch):
    sub, store, body = draft(db)
    mark(body, "front_flat", "one", HERE)
    mark(body, "front_flat", "two", [85, 80, 145, 160])
    mark(body, "front_angled", "a", HERE)
    mark(body, "front_angled", "b", THERE)
    mark(body, "front_flat", "other", THERE)
    original = lock._load_proposals
    calls = []
    def exercise(db, **kwargs):
        rows = original(db, **kwargs)
        source = db.query(PremiumGradeRecord).filter_by(submission_id=sub.id).one()
        from app.models.premium import PremiumGradeResult
        result = PremiumGradeResult.model_validate(source.grade_result)
        for order in itertools.permutations(rows):
            defects, resolved, trace = lock._resolve_observations(result, kwargs["sessions"], order)
            calls.append(([(d.view, d.id, d.is_duplicate) for d in defects], trace, [p.proposal_id for p in resolved]))
        return rows
    monkeypatch.setattr(lock, "_load_proposals", exercise)
    _, record = finish(db, sub, store, body)
    assert len(calls) == 120 and all(x == calls[0] for x in calls)
    assert record.telemetry_snapshot["level_grade"]["items"] == 4
    pair, = record.telemetry_snapshot["audit_view_matches"]["pairs"]
    assert pair["flat"]["id"] == "other" and pair["angled"]["id"] == "b"


def test_tied_band_keeps_fixed_state_and_stronger_colour_evidence(db):
    sub, store, body = draft(db)
    mark(body, "back_flat", "a", HERE, "spine_split", 5, attachmentState="partial_split")
    mark(body, "back_angled", "b", HERE, "spine_split", 5, attachmentState="through")
    mark(body, "back_flat", "c", THERE, "crease_bend", 3, colorBreak=False, defectCount=1)
    mark(body, "back_angled", "d", THERE, "crease_bend", 3, colorBreak=True, defectCount=4)
    _, record = finish(db, sub, store, body)
    expected = grade_levels([LevelItem("one", "spine_split", 5, state="through"), LevelItem("two", "crease_bend", 3, 4, True)])
    assert record.telemetry_snapshot["level_grade"]["score"] == expected.score
    assert record.grade_result["potential_grade"] == expected.after_pressing.grade


def choose(p, mode, flat_id=None):
    fields = p.model_dump(mode="json", by_alias=True)
    fields["viewMatch"] = {"mode": mode, **({"flatId": flat_id} if flat_id else {})}
    return type(p).model_validate(fields)


def test_reviewer_can_keep_a_neighbour_separate_and_pair_a_distant_angle(db):
    from app.services import capture_audit_queue as queue

    sub, store, body = draft(db)
    mark(body, "front_flat", "f", HERE)
    neighbour = mark(body, "front_angled", "a", HERE)
    rotated = mark(body, "front_angled", "b", THERE, band=5)
    angle = next(c for c in body.cases if c.view.value == "front_angled")
    angle.proposals = [choose(neighbour, "distinct"), choose(rotated, "same", "f")]
    shown, record = finish(db, sub, store, body)
    notes = {r["id"]: r.get("grade_note") for r in shown["defects"]}
    assert notes["f"].startswith("You linked this mark to the angled photo")
    assert notes["b"].startswith("You linked this mark to the flat photo")
    assert notes["a"] is None
    assert record.telemetry_snapshot["level_grade"]["items"] == 2
    trace = record.telemetry_snapshot["audit_view_matches"]
    pair, = trace["pairs"]
    assert pair["method"] == "reviewer" and pair["angled"]["id"] == "b"
    assert trace["distinct"] == [{"view": "front_angled", "id": "a"}]
    assert record.grade_result["audit_lock"]["locked_defect_ids"] == ["a", "f"]
    queue.reopen_review(db, "owner", sub.id)
    saved = queue.read_review(db, store, "owner", sub.id)
    rows = next(c for c in saved["cases"] if c["view"] == "front_angled")["proposals"]
    assert [p["viewMatch"]["mode"] for p in rows] == ["distinct", "same"]


@pytest.mark.parametrize("bad", ["wrong_side", "family", "stale", "reused", "centerfold"])
def test_explicit_pair_cannot_drop_an_unrelated_or_ambiguous_observation(db, bad):
    from fastapi import HTTPException
    from app.services import capture_audit_queue as queue

    sub, store, body = draft(db)
    mark(body, "back_flat" if bad == "wrong_side" else "front_flat", "f", HERE,
         "corner_wear" if bad == "family" else "tear_chip")
    view = "centerfold" if bad == "centerfold" else "front_angled"
    angle = next(c for c in body.cases if c.view.value == view)
    row = mark(body, view, "a", THERE)
    angle.proposals[0] = choose(row, "same", "missing" if bad == "stale" else "f")
    if bad == "reused":
        second = mark(body, view, "b", HERE)
        angle.proposals[1] = choose(second, "same", "f")
    with pytest.raises(HTTPException, match="flat") as blocked:
        queue.save_review(db, store, "owner", sub.id, body)
    assert blocked.value.status_code == 422
    assert not db.query(PremiumGradeRecord).filter_by(status="confirmed").count()
