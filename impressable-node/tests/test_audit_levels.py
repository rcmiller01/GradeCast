"""The locked reading and the corner comparison use the same versioned formula."""
from __future__ import annotations

import random

import pytest

from app.core.level_grading import LADDER, LevelItem, grade_levels as november
from app.services.audit_grade_lock import grade_levels as current

VERSION = "audit_levels_v2_20261213"


def test_several_kinds_of_heavy_wear_do_not_exhaust_the_scale():
    worn = [LevelItem(kind, kind, 5) for kind in
            ("foxing", "stain", "spine_roll", "surface_wear", "tear_chip", "crease_bend")]
    assert november(worn).grade == "0.5"
    result = current(worn)
    assert result.grade == "2.0"
    assert result.table_version == VERSION
    assert result.after_pressing.grade == current([i for i in worn if i.kind != "spine_roll"]).grade
    assert result.after_pressing.score >= result.score
    assert current(worn + [LevelItem("missing", "missing_piece", 5, state="third_of_cover")]).grade == "0.5"


@pytest.mark.parametrize("kind, grades", [
    ("tear_chip", [9.6, 9.2, 8.5, 7.5, 6.5]),
    ("missing_piece", [8.0, 6.5, 5.0, 3.5, 2.0]),
    ("spine_split", [9.0, 8.0, 7.0, 6.0, 4.0]),
    ("color_fading", [9.2, 8.5, 7.5, 6.5, 5.5]),
])
def test_one_defect_at_each_size(kind, grades):
    assert [float(current([LevelItem("a", kind, b)]).grade) for b in range(1, 6)] == grades


def test_two_trace_runs_can_cost_points_without_either_costing_points_alone():
    for extra in ([], [LevelItem("corner", "corner_wear", 2)]):
        ticks = [LevelItem(i, "spine_stress", 1) for i in ("a", "b")]
        result = current(ticks + extra)
        assert [i.points for i in result.items if i.kind == "spine_stress"] == ([23, 22] if extra else [25, 25])
        assert sum(i.points for i in result.items) == sum(k.points for k in result.kinds) == result.points_lost


def test_attachment_needs_a_reading_and_a_complete_split_counts_once():
    with pytest.raises(ValueError, match="detached_cover"):
        current([LevelItem("unread", "detached_cover", 5)])
    through = LevelItem("split", "spine_split", 5, state="through")
    detached = LevelItem("cover", "detached_cover", 0, state="detached")
    combined = LevelItem("both", "detached_cover", 0, state="detached_split")
    assert current([through]).grade == current([combined]).grade == "1.8"
    for book in ([through, detached], [through, combined], [combined, through, detached]):
        assert current(book).score == current([combined]).score
        assert sum(i.points for i in current(book).items) == current(book).points_lost
    assert current([detached, LevelItem("part", "spine_split", 4)]).score < current([detached]).score


def test_distinct_visible_trace_marks_keep_their_first_steps():
    marks = [LevelItem(k, k, 1) for k in ("corner_wear", "tear_chip", "edge_wear", "crease_bend")]
    assert november(marks).grade == "9.4"
    assert [current(marks[:n]).grade for n in range(1, 5)] == ["9.6", "9.4", "9.2", "9.0"]
    assert current(marks + [LevelItem("stress", "spine_stress", 1)]).grade == "9.0"
    assert current([LevelItem("many", "tear_chip", 1, count=4)]).grade == "9.4"


def test_single_kinds_and_middle_steps_are_preserved_and_worse_damage_never_helps():
    rng = random.Random(1213)
    kinds = ("spine_roll", "stain", "tear_chip", "edge_wear", "corner_wear", "foxing", "crease_bend")
    light = 0
    for _ in range(400):
        book = [LevelItem(str(i), rng.choice(kinds), rng.randint(1, 5), colour_broken=rng.choice([True, False]))
                for i in range(rng.randrange(12))]
        page = rng.choice([None, "tan", "brittle"])
        old, new = november(book, page), current(book, page)
        if len(old.kinds) <= 1 or (old.steps <= 15 and all(k.steps >= 4 for k in old.kinds)):
            light += 1
            assert (new.grade, new.score, new.paper_points) == (old.grade, old.score, old.paper_points)
        assert float(new.grade) == max(g for g in LADDER if 100 * g <= new.score)
        assert sum(i.points for i in new.items) + new.paper_points == new.points_lost
        assert sum(k.points for k in new.kinds) + new.paper_points == new.points_lost
        assert new.after_pressing.gain >= 0
        assert current(book + [LevelItem("one more", rng.choice(kinds), 4)], page).score <= new.score
        assert current(reversed(book), page).score == new.score
    assert light > 100


@pytest.mark.parametrize("other", [[], [LevelItem("stain", "stain", 5)]])
def test_completing_the_split_cannot_improve_a_detached_book(other):
    full = LevelItem("cover", "detached_cover", 0, state="detached_split")
    detached = LevelItem("cover", "detached_cover", 0, state="detached")
    through = LevelItem("split", "spine_split", 5, state="through")
    limit = current([*other, full]).score
    assert current([*other, detached, through]).score == limit
    previous = current([*other, detached]).score
    for count in range(1, 6):
        partial = LevelItem("parts", "spine_split", 5, count=count)
        result = current([*other, detached, partial])
        assert limit <= result.score <= previous
        assert sum(i.points for i in result.items) == result.points_lost
        assert current([*other, full, partial]).score == limit
        previous = result.score
