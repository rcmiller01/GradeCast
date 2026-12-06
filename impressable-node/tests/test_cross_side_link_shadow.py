"""Front/back link shadow at the grade lock (plan docs/PLAN_20261114_front_back_defect_linking.md).

Robert, 14 Nov 2026: a worn corner seen on the front and on the back is one defect, "shadow it". The lock records
what linking would do and changes nothing. The back photo mirrors the front: front top-right = back top-left.
"""

from types import SimpleNamespace

from app.core.level_grading import LevelItem, grade_levels
from app.models.db_models import AuditProposal, PremiumGradeRecord
from app.models.premium import CoverFootprintEvidence
from app.services.cross_side_link_shadow import POLICY, cover_frames, cross_side_link_shadow

from tests.test_audit_grade_lock import _seed_source, audit_grade_lock_client  # noqa: F401 (fixture)


def _entry(view, pid, family, bbox, band=2, count=None):
    proposal = SimpleNamespace(proposal_id=pid, family=family, bbox=list(bbox), severity_band=band, defect_count=count)
    item = LevelItem(id=pid, kind="spine_stress" if family == "spine_issue" else family, band=band,
                     count=1 if family == "spine_issue" else int(count or 1))
    return (view, proposal, item)


# Boxes in audit canvas units (0-1000), cover filling the whole photo unless a frame says otherwise.
TOP_LEFT = (20, 20, 90, 70)
TOP_RIGHT = (910, 20, 980, 70)
BOTTOM_LEFT = (20, 930, 90, 980)
BOTTOM_RIGHT = (910, 930, 980, 980)


def _shadow(entries, frames=None):
    return cross_side_link_shadow(entries, frames or {}, page_quality=None)


def test_front_top_right_links_to_back_top_left_and_keeps_the_worse_band():
    entries = [_entry("front_flat", "f-tr", "corner_wear", TOP_RIGHT, band=2),
               _entry("back_flat", "b-tl", "corner_wear", TOP_LEFT, band=3)]
    shadow = _shadow(entries)

    assert shadow["policy"] == POLICY and shadow["mode"] == "shadow"
    assert shadow["corner_pairs"] == [{"book_corner": "top_open", "front_id": "f-tr", "back_id": "b-tl",
                                       "front_band": 2, "back_band": 3, "kept_id": "b-tl"}]
    expected = grade_levels([LevelItem(id="b-tl", kind="corner_wear", band=3)])
    assert shadow["grade_with_corner_links"]["grade"] == expected.grade
    assert shadow["grade_with_corner_links"]["items"] == 1
    assert shadow["linked_item_count"] == 1


def test_a_tie_keeps_the_front_box():
    shadow = _shadow([_entry("front_flat", "f-tl", "corner_wear", TOP_LEFT, band=2),
                      _entry("back_flat", "b-tr", "corner_wear", TOP_RIGHT, band=2)])
    assert shadow["corner_pairs"][0]["book_corner"] == "top_spine"
    assert shadow["corner_pairs"][0]["kept_id"] == "f-tl"


def test_the_same_image_corner_is_not_the_same_book_corner():
    shadow = _shadow([_entry("front_flat", "f-tr", "corner_wear", TOP_RIGHT),
                      _entry("back_flat", "b-tr", "corner_wear", TOP_RIGHT)])
    assert shadow["corner_pairs"] == []
    assert shadow["grade_with_corner_links"]["items"] == 2


def test_two_kinds_never_link():
    shadow = _shadow([_entry("front_flat", "f-tr", "corner_wear", TOP_RIGHT),
                      _entry("back_flat", "b-tl", "crease_bend", TOP_LEFT)])
    assert shadow["corner_pairs"] == []


def test_a_box_along_an_edge_is_not_at_a_corner():
    shadow = _shadow([_entry("front_flat", "f-mid", "corner_wear", (910, 450, 980, 520)),
                      _entry("back_flat", "b-mid", "corner_wear", (20, 450, 90, 520))])
    assert shadow["corner_pairs"] == []


def test_only_the_box_nearest_the_corner_links_on_each_side():
    shadow = _shadow([_entry("front_flat", "f-near", "corner_wear", (930, 10, 995, 60)),
                      _entry("front_flat", "f-far", "corner_wear", (850, 60, 900, 120)),
                      _entry("back_flat", "b-tl", "corner_wear", TOP_LEFT)])
    assert [(p["front_id"], p["back_id"]) for p in shadow["corner_pairs"]] == [("f-near", "b-tl")]
    assert shadow["grade_with_corner_links"]["items"] == 2


def test_angled_photos_are_left_out():
    shadow = _shadow([_entry("front_angled", "fa-tr", "corner_wear", TOP_RIGHT),
                      _entry("back_flat", "b-tl", "corner_wear", TOP_LEFT)])
    assert shadow["corner_pairs"] == []
    assert shadow["grade_with_corner_links"]["items"] == 2


def test_the_cover_outline_sets_the_corners():
    # The cover fills only 200-800 of the photo: a box at 210-260 is at the cover's top-left corner.
    frames = {"front_flat": (200.0, 200.0, 800.0, 800.0), "back_flat": None}
    shadow = _shadow([_entry("front_flat", "f-tl", "corner_wear", (210, 210, 260, 260)),
                      _entry("back_flat", "b-tr", "corner_wear", TOP_RIGHT)], frames)
    assert shadow["frames"] == {"front_flat": "outline", "back_flat": "image"}
    assert [p["book_corner"] for p in shadow["corner_pairs"]] == ["top_spine"]


def test_spine_counted_once_keeps_the_side_with_more_ticks_and_only_in_its_own_reading():
    entries = [_entry("front_flat", "f-run", "spine_issue", (40, 30, 100, 970), band=3, count=5),
               _entry("back_flat", "b-tick1", "spine_issue", (900, 100, 960, 200), band=2, count=2),
               _entry("back_flat", "b-tick2", "spine_issue", (900, 600, 960, 700), band=1),
               _entry("back_flat", "b-open", "spine_issue", (20, 400, 80, 500), band=1)]  # the back's open edge
    shadow = _shadow(entries)

    assert shadow["spine"] == {"front_ids": ["f-run"], "back_ids": ["b-tick1", "b-tick2"],
                               "front_ticks": 5, "back_ticks": 3, "kept_side": "front"}
    assert shadow["grade_with_corner_links"]["items"] == 4
    assert shadow["grade_with_corner_and_spine_links"]["items"] == 2


def test_spine_on_one_side_only_links_nothing():
    shadow = _shadow([_entry("front_flat", "f-run", "spine_issue", (40, 30, 100, 970), band=3, count=5)])
    assert shadow["spine"] is None
    assert shadow["grade_with_corner_and_spine_links"]["items"] == 1


def test_cover_frames_read_resolved_outlines_in_canvas_units():
    view = lambda slot, state: SimpleNamespace(  # noqa: E731
        view=SimpleNamespace(value=slot), image_width=900, image_height=1200,
        cover_footprint=CoverFootprintEvidence(state=state, polygon_xy=[[90, 120], [810, 120], [810, 1080], [90, 1080]],
                                               image_width=900, image_height=1200))
    result = SimpleNamespace(views=[view("front_flat", "resolved"), view("back_flat", "ambiguous")])
    assert cover_frames(result) == {"front_flat": (100.0, 100.0, 900.0, 900.0), "back_flat": None}


def _lock(client, monkeypatch, SessionLocal, source_id):
    async def no_roi_enrichment(**_kwargs):
        return None

    monkeypatch.setattr("app.services.audit_grade_lock.harness_pipeline._enrich_pressing_with_roi", no_roi_enrichment)
    response = client.post("/audit/grade-lock", json={
        "source_grade_record_id": source_id,
        "audit_session_ids": ["raw-lock-test:front_flat", "raw-lock-test:back_flat"]})
    assert response.status_code == 200, response.text
    with SessionLocal() as db:
        return db.query(PremiumGradeRecord).filter_by(id=response.json()["grade_record_id"]).one()


def test_the_lock_records_the_shadow_and_changes_nothing(audit_grade_lock_client, monkeypatch):  # noqa: F811
    client, SessionLocal = audit_grade_lock_client
    with SessionLocal() as db:
        source_id = _seed_source(db, back_status="accepted").id
        front = db.query(AuditProposal).filter_by(proposal_id="front-corner").one()
        back = db.query(AuditProposal).filter_by(proposal_id="back-crease").one()
        front.bbox = [910.0, 20.0, 980.0, 70.0]
        back.family, back.bbox, back.severity_band = "corner_wear", [20.0, 20.0, 90.0, 70.0], 2
        db.commit()

    revision = _lock(client, monkeypatch, SessionLocal, source_id)

    shadow = revision.telemetry_snapshot["cross_side_link_shadow"]
    assert shadow["corner_pairs"] == [{"book_corner": "top_open", "front_id": "front-corner", "back_id": "back-crease",
                                       "front_band": 5, "back_band": 2, "kept_id": "front-corner"}]
    assert shadow["grade_with_corner_links"]["items"] == 1
    # Nothing linked for real: both boxes are locked and graded.
    assert sorted(revision.grade_result["audit_lock"]["locked_defect_ids"]) == ["back-crease", "front-corner"]
    assert revision.telemetry_snapshot["level_grade"]["items"] == 2


def test_a_shadow_that_fails_never_stops_the_lock(audit_grade_lock_client, monkeypatch):  # noqa: F811
    client, SessionLocal = audit_grade_lock_client

    def broken(*_args, **_kwargs):
        raise ValueError("boom")

    monkeypatch.setattr("app.services.audit_grade_lock.cross_side_link_shadow", broken)
    with SessionLocal() as db:
        source_id = _seed_source(db).id

    revision = _lock(client, monkeypatch, SessionLocal, source_id)

    assert revision.telemetry_snapshot["cross_side_link_shadow"] == {"policy": POLICY, "error": "ValueError: boom"}
    assert revision.grade_result["grading_status"] == "confirmed_after_audit"
