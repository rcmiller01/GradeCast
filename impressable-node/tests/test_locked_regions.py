"""Locked region rules: cover stages, cross-view registration/anchoring, defect merge."""

from __future__ import annotations

import itertools

import cv2
import numpy as np
import pytest
from PIL import Image

from app.harness.agents import RFDETRDetectorAgent
from app.models.premium import (
    DefectEvidence, GeometryMetrics, ProximityZone, SeverityLevel, ViewSlot,
)
from app.services import harness_pipeline as hp
from app.services.harness_pipeline import HarnessPipelineService
from app.services.locked_regions import (
    clip_box_to_cover,
    apply_cover_stages, order_cover_quad, project_xywh, register_views,
)
from app.services.premium_pipeline import (
    LOCKED_COMBINE_POLICY, _spine_shape, classify_proximity_zones, merge_locked_same_view,
)

QUAD = np.float32([[100, 100], [900, 100], [900, 1100], [100, 1100]])


def row(name, box, score, family="tear_chip"):
    return {"detection_id": name, "bbox": box, "confidence": score, "class_name": family}


def textured(width=900, height=700, seed=7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = (rng.random((height, width, 3)) * 255).astype(np.uint8)
    img = cv2.GaussianBlur(img, (3, 3), 0)
    for _ in range(60):
        x, y = int(rng.integers(0, width - 60)), int(rng.integers(0, height - 60))
        cv2.rectangle(img, (x, y), (x + int(rng.integers(10, 60)), y + int(rng.integers(10, 60))),
                      tuple(int(v) for v in rng.integers(0, 255, 3)), -1)
    return img


def test_order_cover_quad_orders_corners_and_rejects_small_quads():
    unordered = [[900, 1100], [100, 100], [100, 1100], [900, 100]]
    quad = order_cover_quad(unordered, (1000, 1200))
    assert quad.tolist() == QUAD.tolist()
    assert order_cover_quad([[0, 0], [50, 0], [50, 50], [0, 50]], (1000, 1200)) is None
    assert order_cover_quad(None, (1000, 1200)) is None


def test_cover_stages_route_off_book_corner_and_spine_rows():
    rows = [
        row("table", [960, 500, 20, 20], .9),                          # wholly off the cover (+32 px)
        row("edge", [880, 500, 40, 20], .9),                           # touches the cover edge
        row("tl_a", [100, 100, 60, 60], .30, "corner_wear"),
        row("tl_b", [110, 110, 50, 50], .05, "corner_wear"),
        row("tl_weak", [105, 105, 40, 40], .01, "corner_wear"),        # under the 0.04 floor
        row("mid_corner", [480, 580, 40, 40], .9, "corner_wear"),      # not near any corner
        row("spine_ok", [100, 500, 40, 80], .5, "spine_stress"),
        row("spine_far", [600, 500, 40, 80], .5, "spine_stress"),
    ]
    out = apply_cover_stages(rows, QUAD, "left")
    forward = {r["detection_id"] for r in out["forward"]}
    actions = {d["detection_id"]: d["action"] for d in out["dispositions"]}
    assert forward == {"edge", "spine_ok"}
    assert actions == {"table": "off_book", "tl_weak": "corner_review",
                       "mid_corner": "corner_review", "spine_far": "spatial_review"}
    (corner,) = out["fused_corners"]
    assert corner["comic_corner"] == "top_left"
    assert corner["bbox"] == [100, 100, 60, 60]
    assert corner["peak_score"] == .30


def test_cover_stages_pass_everything_through_without_a_quad():
    rows = [row("a", [1, 1, 5, 5], .1, "corner_wear")]
    out = apply_cover_stages(rows, None, "left")
    assert out["status"] == "no_cover_quad_pass_through"
    assert [r["detection_id"] for r in out["forward"]] == ["a"]


def test_registration_recovers_a_known_perspective_and_rejects_unrelated_images():
    flat = textured()
    truth = np.float64([[0.9, 0.08, 40], [-0.05, 0.85, 30], [0.00005, -0.00003, 1.0]])
    angled = cv2.warpPerspective(flat, np.linalg.inv(truth), (900, 700))
    registration = register_views(angled, flat)
    assert registration is not None and registration["inliers"] >= 150
    for point in ([300, 300], [600, 250], [450, 500]):
        pt = np.float32([[point]])
        expected = cv2.perspectiveTransform(pt, truth)[0, 0]
        got = cv2.perspectiveTransform(pt, registration["angled_to_flat"])[0, 0]
        assert np.linalg.norm(expected - got) < 3.0
    assert register_views(textured(seed=99), flat) is None
    again = register_views(angled, flat)
    assert np.array_equal(again["angled_to_flat"], registration["angled_to_flat"])
    box = project_xywh([10, 10, 20, 20], np.eye(3))
    assert box == [10.0, 10.0, 20.0, 20.0]


@pytest.mark.asyncio
async def test_flat_view_pools_its_registered_angled_view_and_anchors_it(monkeypatch, tmp_path):
    monkeypatch.setenv("PREMIUM_STAGED_TRIAGE_MODE", "active")
    monkeypatch.setenv("PREMIUM_STAGED_TRIAGE_LEDGER_DIR", str(tmp_path))
    monkeypatch.setenv("PREMIUM_STAGED_TRIAGE_REGION_POLICY", "seed")
    monkeypatch.setenv("PREMIUM_CROSS_VIEW_ANCHOR", "true")
    service = HarnessPipelineService()
    flat = textured()
    shift = np.float64([[1, 0, 25], [0, 1, 15], [0, 0, 1]])  # angled pixel + (25, 15) = flat pixel
    angled = cv2.warpPerspective(flat, np.linalg.inv(shift), (900, 700))
    detector = RFDETRDetectorAgent(model_path="unused.pth", target_class_name="tear_chip",
                                   target_class_id=3, model_id="tear_probe", confidence_threshold=.9)

    async def detect_raw(_image, view):
        if view == ViewSlot.FRONT_ANGLED:
            return [{**row("a1", [275, 285, 40, 40], .4), "view": "front_angled"}]
        return [{**row("f1", [300, 300, 40, 40], .6), "view": "front_flat"}]

    monkeypatch.setattr(detector, "detect_raw", detect_raw)
    service._proposal_detectors = {"rfdetr"}
    service._rfdetr_detectors = [detector]
    ctx = {"pending": {"front_flat": {
        "angled_slot": ViewSlot.FRONT_ANGLED,
        "angled_image": Image.fromarray(cv2.cvtColor(angled, cv2.COLOR_BGR2RGB)),
    }}, "anchored": set(), "registrations": {}}
    token = hp._CROSS_VIEW_CONTEXT.set(ctx)
    try:
        flat_img = Image.fromarray(cv2.cvtColor(flat, cv2.COLOR_BGR2RGB))
        selected, _ = await service._detect_view(flat_img, ViewSlot.FRONT_FLAT)
        assert len(selected) == 1
        region = selected[0]
        assert sorted(region["staged_member_ids"]) == sorted(region["staged_member_ids"])
        assert len(region["staged_member_ids"]) == 2        # flat box + projected angled box
        assert region["bbox"] == [300, 300, 40, 40]         # tight flat seed box
        assert region["judge_angled_crop_key"]
        assert region["cross_view_anchor"]["angled_view"] == "front_angled"
        assert ctx["anchored"] == {"front_angled"}
        assert ctx["registrations"]["front_flat"]["status"] == "anchored"
        saved = ctx["registrations"]["front_flat"]
        assert saved["angled_image_sha256"] == hp.source_image_sha256(
            "", Image.fromarray(cv2.cvtColor(angled, cv2.COLOR_BGR2RGB))
        )
        assert saved["angled_size"] == saved["flat_size"] == [900, 700]
        assert isinstance(saved["angled_to_flat"], list)
        assert project_xywh([275, 285, 40, 40], np.asarray(saved["angled_to_flat"])) == pytest.approx(
            [300, 300, 40, 40], abs=1)
        angled_selected, warnings = await service._detect_view(
            Image.fromarray(cv2.cvtColor(angled, cv2.COLOR_BGR2RGB)), ViewSlot.FRONT_ANGLED)
        assert angled_selected == [] and "cross-view anchor" in warnings[0]
    finally:
        hp._CROSS_VIEW_CONTEXT.reset(token)


def _defect(name, family, box, confidence=.8, view=ViewSlot.FRONT_FLAT, image=None,
            severity=SeverityLevel.MODERATE, consensus=0):
    x, y, w, h = box
    center = [.5, .5] if image is None else [(x + w / 2) / image[0], (y + h / 2) / image[1]]
    return DefectEvidence(
        id=name, defect_type=family, class_id=0, view=view, bbox=box, confidence=confidence,
        severity=severity, color_break=False, geometry=GeometryMetrics(area_pct=.5),
        proximity_zones=[ProximityZone.CENTER], normalized_center=center, consensus_count=consensus,
    )


def test_locked_merge_keeps_one_tight_defect_per_family_and_place():
    big = _defect("big", "tear_chip", [100, 100, 200, 200])
    tight = _defect("tight", "tear_chip", [150, 150, 40, 40])
    other_family = _defect("crease", "crease_bend", [150, 150, 40, 40])
    spine_a = _defect("spine_a", "spine_stress", [10, 400, 30, 80])
    spine_b = _defect("spine_b", "spine_issue", [12, 410, 30, 70])
    elsewhere = _defect("far", "tear_chip", [600, 600, 40, 40])
    other_view = _defect("angled", "tear_chip", [150, 150, 40, 40], view=ViewSlot.FRONT_ANGLED)
    merge_locked_same_view([big, tight, other_family, spine_a, spine_b, elsewhere, other_view])
    assert tight.is_duplicate is False and big.is_duplicate is True
    assert other_family.is_duplicate is False
    assert sum(d.is_duplicate for d in (spine_a, spine_b)) == 1
    assert elsewhere.is_duplicate is False and other_view.is_duplicate is False


IMAGE = (800, 1200)  # width, height of the flat view the boxes below sit on


def test_locked_combine_grows_the_kept_box_to_the_union_and_records_members():
    big = _defect("big", "tear_chip", [100, 100, 200, 200], image=IMAGE)
    tight = _defect("tight", "tear_chip", [220, 220, 100, 100], image=IMAGE)  # 64% of it inside big
    merge_locked_same_view([big, tight], combine=True, view_sizes={ViewSlot.FRONT_FLAT: IMAGE})
    assert tight.is_duplicate is False and big.is_duplicate is True
    assert tight.bbox == [100, 100, 220, 220]                      # union, not the tight box
    assert tight.proximity_zones == classify_proximity_zones([100, 100, 220, 220], 800, 1200,
                                                             ViewSlot.FRONT_FLAT)
    assert tight.merged_member_ids == ["big"]
    assert tight.merged_member_boxes == [[220, 220, 100, 100], [100, 100, 200, 200]]
    assert tight.merge_policy == LOCKED_COMBINE_POLICY
    assert tight.normalized_center == pytest.approx([210 / 800, 210 / 1200])
    assert tight.geometry.area_px == pytest.approx(220 * 220)
    assert tight.geometry.area_pct == pytest.approx(100 * 220 * 220 / (800 * 1200), abs=1e-4)


def test_locked_combine_keeps_the_worst_grade_eligible_severity_not_the_biggest_box():
    minor = _defect("minor", "tear_chip", [220, 220, 100, 100], image=IMAGE, consensus=2,
                    severity=SeverityLevel.MINOR)
    severe = _defect("severe", "tear_chip", [100, 100, 200, 200], image=IMAGE, consensus=2,
                     severity=SeverityLevel.SEVERE)
    merge_locked_same_view([minor, severe], combine=True)
    assert minor.is_duplicate is False and severe.is_duplicate is True
    assert minor.severity == SeverityLevel.SEVERE and minor.bbox == [100, 100, 220, 220]


def test_locked_tight_mode_is_unchanged_by_the_combine_option():
    big = _defect("big", "tear_chip", [100, 100, 200, 200], image=IMAGE)
    tight = _defect("tight", "tear_chip", [220, 220, 100, 100], image=IMAGE)
    merge_locked_same_view([big, tight])
    assert big.is_duplicate is True and tight.bbox == [220, 220, 100, 100]
    assert tight.merged_member_ids == [] and tight.merge_policy is None


def test_locked_combine_does_not_chain_through_grown_boxes():
    a = _defect("a", "tear_chip", [100, 100, 100, 100], image=IMAGE)
    b = _defect("b", "tear_chip", [170, 100, 100, 100], image=IMAGE)  # 30% of b inside a
    c = _defect("c", "tear_chip", [240, 100, 100, 100], image=IMAGE)  # 30% inside b, nothing inside a
    merge_locked_same_view([a, b, c], combine=True)
    assert a.is_duplicate is False and b.is_duplicate is True
    assert a.bbox == [100, 100, 170, 100]
    assert c.is_duplicate is False and c.bbox == [240, 100, 100, 100]   # the grown box is not a seed


def test_spine_shape_is_a_run_only_for_a_vertical_box_at_least_a_quarter_of_the_cover():
    assert _spine_shape(_defect("r", "spine_issue", [10, 100, 30, 900], image=IMAGE)) == "run"
    assert _spine_shape(_defect("h", "spine_issue", [12, 100, 28, 450], image=IMAGE)) == "run"
    assert _spine_shape(_defect("s", "spine_issue", [12, 400, 10, 60], image=IMAGE)) == "tick"  # long but short
    assert _spine_shape(_defect("t", "spine_issue", [8, 300, 40, 12], image=IMAGE)) == "tick"   # across the spine


def test_locked_combine_spine_ticks_join_ticks_and_runs_join_runs_but_never_each_other():
    run = _defect("run", "spine_issue", [10, 100, 30, 900], image=IMAGE)
    half = _defect("half", "spine_stress", [12, 100, 28, 450], image=IMAGE)    # inside the run
    t1 = _defect("t1", "spine_issue", [8, 300, 40, 12], image=IMAGE)
    t2 = _defect("t2", "spine_issue", [8, 312, 40, 12], image=IMAGE)           # touches t1
    t3 = _defect("t3", "spine_issue", [8, 500, 40, 12], image=IMAGE)           # far from both
    sliver = _defect("sliver", "spine_issue", [12, 400, 10, 60], image=IMAGE)  # tall but not a run
    merge_locked_same_view([run, half, t1, t2, t3, sliver], combine=True)
    runs = [d for d in (run, half) if not d.is_duplicate]
    assert len(runs) == 1 and runs[0].bbox == [10, 100, 30, 900]
    assert sorted(runs[0].merged_member_ids) == [d.id for d in (run, half) if d.is_duplicate]
    assert t1.is_duplicate is False and t2.is_duplicate is True
    assert t1.bbox == [8, 300, 40, 24] and t1.merged_member_ids == ["t2"]
    assert t3.is_duplicate is False and t3.bbox == [8, 500, 40, 12]
    assert sliver.is_duplicate is False and sliver.bbox == [12, 400, 10, 60]


def test_locked_combine_spine_runs_meet_end_to_end_but_parallel_runs_stay_separate():
    top = _defect("top", "spine_issue", [10, 100, 30, 450], image=IMAGE)
    bottom = _defect("bottom", "spine_issue", [10, 550, 30, 450], image=IMAGE)  # meets top
    inner = _defect("inner", "spine_issue", [60, 100, 30, 900], image=IMAGE)    # parallel, no shared column
    merge_locked_same_view([top, bottom, inner], combine=True)
    kept = [d for d in (top, bottom) if not d.is_duplicate]
    assert len(kept) == 1 and kept[0].bbox == [10, 100, 30, 900]
    assert inner.is_duplicate is False and inner.bbox == [60, 100, 30, 900]


def test_locked_combine_spine_boxes_that_do_not_touch_stay_separate():
    # Owner rule 2026-10-11: spine boxes combine only when they touch or overlap.
    t1 = _defect("t1", "spine_issue", [8, 300, 40, 12], image=IMAGE)
    t2 = _defect("t2", "spine_issue", [8, 330, 40, 12], image=IMAGE)   # 18 px gap, under one tick width
    top = _defect("top", "spine_issue", [10, 100, 30, 450], image=IMAGE)
    bottom = _defect("bottom", "spine_issue", [10, 560, 30, 440], image=IMAGE)  # 10 px gap
    merge_locked_same_view([t1, t2, top, bottom], combine=True)
    assert not any(d.is_duplicate for d in (t1, t2, top, bottom))


def test_locked_combine_limits_a_surface_wear_box_to_two_members():
    def layout(family):
        return [_defect(name, family, box, image=IMAGE) for name, box in (
            ("kept", [200, 200, 100, 100]),
            ("left", [150, 200, 100, 100]),    # half inside kept
            ("right", [250, 200, 100, 100]),   # half inside kept
        )]
    wear = layout("surface_wear")
    merge_locked_same_view(wear, combine=True)
    kept, left, right = wear
    assert kept.bbox == [150, 200, 150, 100] and kept.merged_member_ids == ["left"]
    assert left.is_duplicate is True and right.is_duplicate is False
    tears = layout("tear_chip")                                    # other families are not limited
    merge_locked_same_view(tears, combine=True)
    assert tears[0].bbox == [150, 200, 200, 100] and sorted(tears[0].merged_member_ids) == ["left", "right"]


@pytest.mark.parametrize("raw, expected", [
    (None, "off"), ("", "off"), ("false", "off"), ("off", "off"),
    ("true", "tight"), ("1", "tight"), ("combine", "combine"), ("COMBINE", "combine"),
])
def test_locked_defect_merge_mode_reads_the_env_switch(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv("PREMIUM_LOCKED_DEFECT_MERGE", raising=False)
    else:
        monkeypatch.setenv("PREMIUM_LOCKED_DEFECT_MERGE", raw)
    assert hp._locked_defect_merge_mode() == expected


@pytest.mark.parametrize("setting, expected", [("off", "off"), ("observe", "active")])
def test_active_staged_triage_packet_mode_honors_explicit_off(
    monkeypatch, tmp_path, setting, expected,
):
    monkeypatch.setenv("PREMIUM_STAGED_TRIAGE_MODE", "active")
    monkeypatch.setenv("PREMIUM_STAGED_TRIAGE_LEDGER_DIR", str(tmp_path))
    monkeypatch.setenv("PREMIUM_FAMILY_PACKET_PRUNING", setting)
    service = HarnessPipelineService()
    assert service._lane_runtime._family_packet_mode == expected


def test_cover_clip_trims_table_off_edge_boxes_and_keeps_everything_else():
    rows = [
        # Right-edge tear reaching 200 px across the table: trimmed to the edge + 20 px.
        {"detection_id": "edge", "bbox": [850, 500, 250, 80], "class_name": "tear_chip", "confidence": 0.5},
        # Interior crease: untouched.
        {"detection_id": "inner", "bbox": [400, 500, 100, 100], "class_name": "crease_bend", "confidence": 0.5},
    ]
    out = apply_cover_stages(rows, QUAD, "left", clip_margin=0.02)
    by_id = {row["detection_id"]: row for row in out["forward"]}

    assert out["clipped_count"] == 1
    x, y, w, h = by_id["edge"]["bbox"]
    assert (x, y, h) == pytest.approx((850, 500, 80)) and x + w == pytest.approx(920)
    assert by_id["edge"]["pre_clip_bbox"] == [850, 500, 250, 80]
    assert by_id["inner"]["bbox"] == [400, 500, 100, 100] and "pre_clip_bbox" not in by_id["inner"]


def test_cover_clip_is_off_by_default_and_never_drops_a_box():
    rows = [{"detection_id": "edge", "bbox": [850, 500, 250, 80], "class_name": "tear_chip", "confidence": 0.5}]
    assert apply_cover_stages(rows, QUAD, "left")["forward"][0]["bbox"] == [850, 500, 250, 80]
    assert clip_box_to_cover([2000, 2000, 50, 50], QUAD) is None


def test_mostly_off_cover_boxes_are_held_back_only_when_enabled():
    rows = [
        # 2% on the cover: a box lying on the table beside the right edge.
        {"detection_id": "table", "bbox": [896, 500, 200, 80], "class_name": "tear_chip", "confidence": 0.5},
        # 20% on the cover: an edge tear reaching over the table.
        {"detection_id": "edge", "bbox": [860, 500, 200, 80], "class_name": "tear_chip", "confidence": 0.5},
    ]
    kept_by_default = {r["detection_id"] for r in apply_cover_stages(rows, QUAD, "left")["forward"]}
    out = apply_cover_stages(rows, QUAD, "left", clip_margin=0.024, min_on_cover=0.05)

    assert kept_by_default == {"table", "edge"}
    assert {r["detection_id"] for r in out["forward"]} == {"edge"}
    held = next(d for d in out["dispositions"] if d["detection_id"] == "table")
    assert held["action"] == "off_book" and held["reason"] == "mostly_off_cover"
    assert held["on_cover_share"] == pytest.approx(0.02)


def test_region_score_floor_holds_only_regions_whose_best_member_is_below_it(monkeypatch):
    candidates = {"a": {"confidence": 0.0004}, "b": {"confidence": 0.0031}, "c": {"confidence": 0.0009}}
    weak = {"group_id": "g_weak", "member_ids": ["a", "c"]}
    mixed = {"group_id": "g_mixed", "member_ids": ["a", "b"]}

    held = hp._region_score_hold(weak, candidates, 0.002)
    assert held["action"] == "hold" and held["reason"] == "below_region_score_floor"
    assert held["region_score"] == pytest.approx(0.0009)
    assert hp._region_score_hold(mixed, candidates, 0.002) is None
    assert hp._region_score_hold(weak, candidates, None) is None


def test_region_score_floor_setting_and_receipt_variant(monkeypatch):
    for name in ("PREMIUM_COVER_EDGE_SNAP", "PREMIUM_COVER_SCAN_GUARD", "PREMIUM_COVER_CLIP_MARGIN", "PREMIUM_COVER_MIN_ON_COVER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("PREMIUM_MIN_REGION_SCORE", raising=False)
    assert hp._min_region_score() is None and hp._cover_geometry_variant() == ""
    monkeypatch.setenv("PREMIUM_MIN_REGION_SCORE", "0.002")
    assert hp._min_region_score() == pytest.approx(0.002)
    assert hp._cover_geometry_variant() == "minscore0020"


def test_cover_stages_scale_with_photo_resolution():
    rows = [{"detection_id": "edge", "bbox": [850, 500, 250, 80], "class_name": "tear_chip", "confidence": 0.5},
            {"detection_id": "table", "bbox": [896, 500, 200, 80], "class_name": "tear_chip", "confidence": 0.5}]
    small = [{**row, "bbox": [v / 4 for v in row["bbox"]]} for row in rows]
    full = apply_cover_stages(rows, QUAD, "left", clip_margin=0.02, min_on_cover=0.05)
    quarter = apply_cover_stages(small, QUAD / 4, "left", clip_margin=0.02, min_on_cover=0.05)

    assert [r["detection_id"] for r in full["forward"]] == [r["detection_id"] for r in quarter["forward"]]
    assert [v / 4 for v in full["forward"][0]["bbox"]] == pytest.approx(quarter["forward"][0]["bbox"])


def test_locked_combine_caps_growth_at_three_times_the_biggest_member():
    # Owner rule 2026-10-11: a combined box may not grow past 3x its biggest member.
    # Owner rule 2026-10-19 ("own box"): a member beyond the cap is released and stays its
    # own box instead of folding into the combined one.
    kept = _defect("kept", "crease_bend", [200, 200, 100, 100], image=IMAGE)
    left = _defect("left", "crease_bend", [140, 200, 100, 100], image=IMAGE)
    right = _defect("right", "crease_bend", [260, 200, 100, 100], image=IMAGE)
    up = _defect("up", "crease_bend", [200, 140, 100, 100], image=IMAGE)
    down = _defect("down", "crease_bend", [200, 260, 100, 100], image=IMAGE)
    merge_locked_same_view([kept, left, right, up, down], combine=True)
    assert [d.is_duplicate for d in (kept, left, right, up, down)] == [False, True, True, False, False]
    assert kept.bbox == [140, 200, 220, 100]                      # 2.2x: left and right fit
    assert sorted(kept.merged_member_ids) == ["left", "right"]
    assert kept.merge_capped_member_ids == []
    assert sorted(kept.merge_released_member_ids) == ["down", "up"]  # each would make it 3.5x
    assert up.merge_released_from == "kept" and down.merge_released_from == "kept"
    assert up.bbox == [200, 140, 100, 100] and up.merged_member_ids == []


def test_locked_combine_released_member_keeps_its_own_severity_out_of_the_kept_box():
    kept = _defect("kept", "crease_bend", [200, 200, 100, 100], image=IMAGE, consensus=2,
                   severity=SeverityLevel.MINOR)
    left = _defect("left", "crease_bend", [140, 200, 100, 100], image=IMAGE, consensus=2,
                   severity=SeverityLevel.MINOR)
    right = _defect("right", "crease_bend", [260, 200, 100, 100], image=IMAGE, consensus=2,
                    severity=SeverityLevel.MINOR)
    up = _defect("up", "crease_bend", [200, 140, 100, 100], image=IMAGE, consensus=2,
                 severity=SeverityLevel.SEVERE)
    merge_locked_same_view([kept, left, right, up], combine=True)
    assert up.is_duplicate is False and up.severity == SeverityLevel.SEVERE
    assert kept.severity == SeverityLevel.MINOR                   # the released member is not in it


def test_locked_combine_released_members_combine_among_themselves():
    kept = _defect("kept", "crease_bend", [200, 200, 100, 100], image=IMAGE)
    left = _defect("left", "crease_bend", [140, 200, 100, 100], image=IMAGE)
    right = _defect("right", "crease_bend", [260, 200, 100, 100], image=IMAGE)
    up = _defect("up", "crease_bend", [200, 140, 100, 100], image=IMAGE)
    up2 = _defect("up2", "crease_bend", [200, 130, 100, 100], image=IMAGE)  # overlaps kept and up
    merge_locked_same_view([kept, left, right, up, up2], combine=True)
    released = [d for d in (up, up2) if not d.is_duplicate]
    assert len(released) == 1
    assert released[0].bbox == [200, 130, 100, 110]
    assert released[0].merge_released_from == "kept"


def test_locked_combine_never_widens_a_box_with_a_member_over_a_quarter_of_the_view():
    # Owner rule 2026-10-11 after the 01493ec6 grade replay: judged boxes covering most of
    # the cover passed the 3x cap (it is relative to the biggest member) and priced corner,
    # crease and tear defects as cover-sized. Such a member stays absorbed but never widens.
    corner = _defect("corner", "corner_wear", [10, 10, 60, 60], image=IMAGE)
    whole = _defect("whole", "corner_wear", [0, 0, 800, 1200], image=IMAGE)        # the whole view
    near = _defect("near", "corner_wear", [30, 30, 70, 70], image=IMAGE)          # larger, 44% overlap
    merge_locked_same_view([corner, whole, near], combine=True, view_sizes={ViewSlot.FRONT_FLAT: IMAGE})
    assert corner.is_duplicate is False and whole.is_duplicate is True and near.is_duplicate is True
    assert corner.bbox == [10, 10, 90, 90]                       # grown by near only
    assert corner.merge_capped_member_ids == ["whole"]
    assert sorted(corner.merged_member_ids) == ["near", "whole"]
    quarter = _defect("quarter", "corner_wear", [0, 0, 400, 600], image=IMAGE)    # exactly 25%: allowed
    small = _defect("small", "corner_wear", [10, 10, 200, 300], image=IMAGE)
    merge_locked_same_view([small, quarter], combine=True, view_sizes={ViewSlot.FRONT_FLAT: IMAGE})
    assert small.bbox == [0, 0, 400, 600] and small.merge_capped_member_ids == []


def test_locked_combine_grows_only_with_judge_confirmed_members():
    # Owner rule 2026-10-11 after Spider-Man #144: 68 graded boxes were widened by members
    # the judge rejected or sent back. Such members stay absorbed but never widen the box.
    kept = _defect("kept", "tear_chip", [100, 100, 60, 60], image=IMAGE, consensus=2)
    confirmed = _defect("confirmed", "tear_chip", [130, 100, 60, 60], image=IMAGE, consensus=2)
    rejected = _defect("rejected", "tear_chip", [100, 130, 60, 60], image=IMAGE, consensus=1)
    merge_locked_same_view([kept, confirmed, rejected], combine=True, view_sizes={ViewSlot.FRONT_FLAT: IMAGE})
    assert kept.is_duplicate is False and confirmed.is_duplicate is True and rejected.is_duplicate is True
    assert kept.bbox == [100, 100, 90, 60]                       # widened by the confirmed member only
    assert kept.merge_capped_member_ids == ["rejected"] and kept.merge_refolded_member_ids == []
    assert sorted(kept.merged_member_ids) == ["confirmed", "rejected"]


F7_BOXES = {                                                   # issue #156, minimal case
    "d0": [0.0, 0.0, 1.0, 50.0],
    "d1": [0.0, 0.0, 50.0, 17.0],
    "d2": [0.0, 0.0, 50.0, 1.0],
}


def _box_inside(outer, inner, eps=1e-6):
    return (outer[0] <= inner[0] + eps and outer[1] <= inner[1] + eps
            and inner[0] + inner[2] <= outer[0] + outer[2] + eps
            and inner[1] + inner[3] <= outer[1] + outer[3] + eps)


@pytest.mark.parametrize("order", list(itertools.permutations(F7_BOXES)),
                         ids=["".join(o) for o in itertools.permutations(F7_BOXES)])
def test_released_member_not_inside_grown_box_any_order(order):
    # Issue #156 (finding F7): _plan_union visits members smallest first, so d2 is released
    # from d0 before d1 widens d0's box over it. A released member that is still priced must
    # never lie inside the grown box it was released from, whatever order the defects arrive in.
    view = ViewSlot.FRONT_FLAT
    defects = [
        DefectEvidence(
            id=name, defect_type="spine_stress", class_id=0, view=view, bbox=list(F7_BOXES[name]),
            confidence=1.0, consensus_sources=["vlm", "rfdetr"], consensus_count=2,
        )
        for name in order
    ]
    out = merge_locked_same_view(defects, combine=True, view_sizes={view: (1000.0, 1500.0)})
    by_id = {d.id: d for d in out}
    for d in out:
        if d.merge_released_from and not d.is_duplicate:
            source = by_id[d.merge_released_from]
            assert not _box_inside(source.bbox, F7_BOXES[d.id]), (
                f"{order}: {d.id} released from {source.id} but inside its grown box {source.bbox}"
            )
    # Nothing is lost: every input is priced on its own or folded into exactly one priced box.
    active = {d.id for d in out if not d.is_duplicate}
    for name in F7_BOXES:
        owners = [d.id for d in out if not d.is_duplicate and name in d.merged_member_ids]
        assert (name in active) != (len(owners) == 1), (order, name, active, owners)
    if order.index("d0") < order.index("d2"):
        # d0 is the primary: d1 widens it to [0, 0, 50, 50], which covers d2, so d2 folds in
        # without widening it and is listed with the held-back members.
        d0, d2 = by_id["d0"], by_id["d2"]
        assert d0.bbox == [0.0, 0.0, 50.0, 50.0]
        assert d2.is_duplicate is True and d2.merge_released_from is None
        assert sorted(d0.merged_member_ids) == ["d1", "d2"]
        assert d0.merge_released_member_ids == []
        assert d0.merge_refolded_member_ids == ["d2"] and d0.merge_capped_member_ids == []


@pytest.mark.parametrize("order", list(itertools.permutations(F7_BOXES)),
                         ids=["".join(o) for o in itertools.permutations(F7_BOXES)])
def test_refolded_member_listed_apart_from_capped_any_order(order):
    # Robert 2026-10-22, follow-up to issue #156: a member released past the growth cap and then
    # folded back in because the final grown box covers it is listed in merge_refolded_member_ids,
    # not in merge_capped_member_ids, so the audit can tell "held back by the cap" from
    # "released, then covered". It stays in merged_member_ids like every folded member.
    view = ViewSlot.FRONT_FLAT
    defects = [
        DefectEvidence(
            id=name, defect_type="spine_stress", class_id=0, view=view, bbox=list(F7_BOXES[name]),
            confidence=1.0, consensus_sources=["vlm", "rfdetr"], consensus_count=2,
        )
        for name in order
    ]
    out = merge_locked_same_view(defects, combine=True, view_sizes={view: (1000.0, 1500.0)})
    by_id = {d.id: d for d in out}
    for d in out:
        refolded, capped = list(d.merge_refolded_member_ids), list(d.merge_capped_member_ids)
        assert not set(refolded) & set(capped), (order, d.id, refolded, capped)
        assert set(refolded) <= set(d.merged_member_ids), (order, d.id, refolded, d.merged_member_ids)
        for member_id in refolded:
            member = by_id[member_id]
            assert member.is_duplicate is True and member.merge_released_from is None, (order, member_id)
            assert _box_inside(d.bbox, F7_BOXES[member_id]), (order, member_id, d.bbox)
        assert "d2" not in capped, f"{order}: d2 listed as held back by {d.id}: {capped}"
    expected = {"d0": ["d2"]} if order.index("d0") < order.index("d2") else {}
    assert {d.id: list(d.merge_refolded_member_ids) for d in out if d.merge_refolded_member_ids} == expected
