"""The shadow level engine grades as docs/PLAN_20261111_grade_level_table_draft.md (draft 2) says.

Every expected grade below is a figure printed in that document. Nothing here uses a real book.
"""
from __future__ import annotations

import random
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.level_grading import LADDER, LevelItem, grade_levels, items_from_defects, load_table
from tests.private_files import needs_private

DRAFT = Path(__file__).resolve().parents[2] / "docs" / "PLAN_20261111_grade_level_table_draft.md"
TRACE, MINOR, MODERATE, MAJOR, SEVERE = 1, 2, 3, 4, 5


def items(**kinds):
    """items(crease_bend=[4, 4]) -> two Major creases."""
    return [LevelItem(id=f"{kind}-{n}", kind=kind, band=band) for kind, bands in kinds.items() for n, band in enumerate(bands)]


def grade(**kinds):
    return grade_levels(items(**kinds)).grade


@needs_private("docs/PLAN_20261111_grade_level_table_draft.md")
def test_the_table_in_code_is_the_table_in_the_document():
    section = DRAFT.read_text(encoding="utf-8").split("## 2. The table")[1].split("## 3.")[0]
    rows = [line for line in section.splitlines() if line.startswith("| ") and not line.startswith(("| Kind", "|---"))]
    named = {"spine roll (new)": ["spine_roll"], "spine split (new)": ["spine_split"]}
    table, seen = load_table(), set()
    for line in rows:
        cells = [cell.strip() for cell in line.split("|")[1:-1]]
        kinds = re.findall(r"`([a-z_]+)`", cells[0]) or named[cells[0]]
        values = [float(cell.replace("*", "")) for cell in cells[1:]]
        for kind in kinds:
            assert table["kinds"][kind]["levels"] == values[:5], kind
            assert table["kinds"][kind]["lowest"] == values[5], kind
            seen.add(kind)
    assert seen == set(table["kinds"]) - {"detached_cover"}
    assert table["kinds"]["detached_cover"]["states"] == {"one_staple": 7.0, "detached": 4.0, "detached_split": 1.8}
    assert table["status"] == "shadow_only"


def test_no_defects_is_the_top_grade_from_photos():
    result = grade_levels([])
    assert (result.grade, result.score, result.points_lost, result.held_by) == ("9.8", 1000, 0, None)


@pytest.mark.parametrize("bands, expected", [
    ([MAJOR], "8.0"), ([MAJOR, MAJOR], "7.0"), ([SEVERE], "7.0"), ([MAJOR] * 3, "6.5"), ([6], "6.0"),
    ([MAJOR] * 4, "6.0"), ([MAJOR] * 8, "5.0"), ([7], "5.0"),
])
def test_one_long_crease_costs_more_than_several_short_ones(bands, expected):
    assert grade(crease_bend=bands) == expected     # 6 = up to 4 in, 7 = up to 8 in


def test_three_one_inch_creases_grade_above_one_three_inch_crease():
    assert float(grade(crease_bend=[MAJOR] * 3)) > float(grade(crease_bend=[6]))


@pytest.mark.parametrize("band, expected", [(TRACE, "9.4"), (MINOR, "9.2"), (MODERATE, "8.5"), (MAJOR, "7.0"), (SEVERE, "5.0")])
def test_four_corners_at_one_band(band, expected):
    assert grade(corner_wear=[band] * 4) == expected


@pytest.mark.parametrize("count, expected", [(1, "9.2"), (2, "9.0"), (4, "8.5"), (10, "8.0")])
def test_quarter_inch_tears(count, expected):
    assert grade(tear_chip=[MINOR] * count) == expected
    assert grade(tear_chip=[MAJOR]) == "7.5"


def test_a_box_holding_three_creases_is_three_defects():
    one_box = grade_levels([LevelItem(id="box", kind="crease_bend", band=MAJOR, count=3)])
    assert one_box.grade == grade(crease_bend=[MAJOR] * 3) == "6.5"


@pytest.mark.parametrize("book, expected", [
    (dict(spine_stress=[TRACE], corner_wear=[TRACE]), "9.6"),
    (dict(spine_stress=[MODERATE], crease_bend=[MINOR], corner_wear=[MINOR, MINOR]), "8.0"),
    (dict(spine_split=[MINOR], spine_stress=[MAJOR], corner_wear=[MAJOR], stain=[TRACE]), "5.5"),
    (dict(spine_split=[MAJOR], staple_issue=[MAJOR], stain=[MODERATE], color_fading=[MODERATE]), "4.0"),
    (dict(detached_cover=[0], crease_bend=[MAJOR, MAJOR], corner_wear=[MODERATE] * 4, color_fading=[MODERATE]), "2.5"),
    (dict(spine_stress=[MODERATE], corner_wear=[MINOR] * 4, tear_chip=[TRACE] * 4), "8.5"),
    (dict(tear_chip=[MINOR]), "9.2"),
    (dict(tear_chip=[MINOR, MINOR]), "9.0"),
    (dict(spine_roll=[MODERATE], spine_split=[MODERATE], spine_stress=[MAJOR]), "5.5"),
])
def test_the_example_books_of_section_5(book, expected):
    assert grade(**book) == expected


@pytest.mark.parametrize("level_kind, band, count, expected", [
    ("foxing", MODERATE, 1, "8.0"), ("foxing", MODERATE, 3, "6.0"), ("foxing", MODERATE, 5, "4.5"),
    ("foxing", MAJOR, 1, "7.0"), ("foxing", MAJOR, 3, "4.0"), ("foxing", MAJOR, 6, "1.5"),
])
def test_the_cgc_wording_check_of_section_6(level_kind, band, count, expected):
    """Several defects of DIFFERENT kinds, each landing a book at 8.0 (moderate) or 7.0 (major) alone."""
    same_level = {"foxing": {MODERATE: "8.0", MAJOR: "7.0"}}[level_kind][band]
    stand_ins = {"8.0": [("foxing", 3), ("spine_stress", 4), ("spine_roll", 3), ("crease_bend", 4), ("missing_piece", 3)],
                 "7.0": [("foxing", 4), ("spine_stress", 5), ("staple_issue", 4), ("crease_bend", 5), ("corner_wear", 5), ("tape", 3)]}[same_level]
    book = [LevelItem(id=kind, kind=kind, band=b) for kind, b in stand_ins[:count]]
    assert all(grade_levels([one]).grade == same_level for one in book)
    assert grade_levels(book).grade == expected


def test_a_major_defect_and_two_small_ones():
    assert grade(spine_split=[MAJOR], tear_chip=[MINOR], corner_wear=[MINOR]) == "6.5"


def test_a_kind_alone_never_goes_below_its_lowest():
    assert grade(writing_marking=[SEVERE] * 30) == "6.0"
    assert grade(spine_stress=[SEVERE, SEVERE, SEVERE]) == "6.0"
    assert grade(tear_chip=[9]) == "3.5"


def test_spine_ticks_are_one_defect_measured_by_length():
    assert grade(spine_stress=[MINOR, MINOR]) == grade(spine_stress=[MODERATE]) == "9.0"


def test_detached_cover_is_a_state():
    def detached(state):
        return grade_levels([LevelItem(id="c", kind="detached_cover", band=0, state=state)]).grade
    assert (detached("one_staple"), detached("detached"), detached(None), detached("detached_split")) == ("7.0", "4.0", "4.0", "1.8")
    seen_twice = [LevelItem(id="front", kind="detached_cover", band=0), LevelItem(id="back", kind="detached_cover", band=0)]
    assert grade_levels(seen_twice).grade == "4.0"            # one cover, seen in two photos


def test_the_fixed_points_from_cgc():
    assert grade(staple_issue=[SEVERE, SEVERE]) == "3.5"      # both staples missing
    assert grade_levels([LevelItem(id="s", kind="spine_split", band=SEVERE, state="through")]).grade == "1.8"
    assert grade_levels([LevelItem(id="m", kind="missing_piece", band=SEVERE, state="third_of_cover")]).grade == "0.5"


def test_a_bend_that_does_not_break_the_colour_counts_one_band_lighter():
    crease = grade_levels([LevelItem(id="c", kind="crease_bend", band=MAJOR, colour_broken=True)]).grade
    bend = grade_levels([LevelItem(id="b", kind="crease_bend", band=MAJOR, colour_broken=False)]).grade
    not_told = grade_levels([LevelItem(id="n", kind="crease_bend", band=MAJOR)]).grade
    assert (crease, bend, not_told) == ("8.0", "8.5", "8.0")


@pytest.mark.parametrize("paper, expected", [(None, "9.2"), ("white", "9.2"), ("light_tan", "8.5"), ("tan", "7.5"),
                                             ("slightly_brittle", "6.5"), ("brittle", "3.5")])
def test_paper_quality_holds_the_grade_at_cgcs_limits(paper, expected):
    result = grade_levels(items(tear_chip=[MINOR]), page_quality=paper)
    assert result.grade == expected
    assert sum(line.points for line in result.items) + result.paper_points == result.points_lost == 1000 - result.score


def test_a_kind_the_table_does_not_know_is_reported_and_not_graded():
    result = grade_levels([LevelItem(id="x", kind="mystery", band=MAJOR), LevelItem(id="t", kind="tear_chip", band=MINOR)])
    assert result.grade == "9.2" and result.ungraded == ["x"]
    assert any("mystery" in note for note in result.notes)


def test_a_defect_with_no_band_is_read_as_trace_and_says_so():
    result = grade_levels([LevelItem(id="t", kind="tear_chip", band=0)])
    assert result.grade == "9.6" and any("no band" in note for note in result.notes)
    assert grade_levels([LevelItem(id="c", kind="detached_cover", band=0)]).notes == []


def test_staple_detached_is_a_staple_with_something_off_it():
    assert grade_levels([LevelItem(id="s", kind="staple_detached", band=MINOR)]).grade == "7.0"


# ── the score out of 1000 ──────────────────────────────────────────────────────────────────────────────

def _random_book(rng):
    kinds = [k for k in load_table()["kinds"] if k != "detached_cover"]
    return [LevelItem(id=f"i{n}", kind=rng.choice(kinds), band=rng.randint(1, 6), count=rng.choice([1, 1, 1, 2]),
                      colour_broken=rng.choice([None, True, False])) for n in range(rng.randint(0, 12))]


def test_the_score_names_the_grade_and_the_points_add_up():
    """Grade = the highest grade whose hundredfold the score reaches; every lost point belongs to a defect."""
    rng = random.Random(20261111)
    for _ in range(400):
        result = grade_levels(_random_book(rng))
        assert 50 <= result.score <= 1000
        assert float(result.grade) == max(g for g in LADDER if 100 * g <= result.score), (result.grade, result.score)
        assert sum(line.points for line in result.items) == result.points_lost == 1000 - result.score
        assert sum(line.points for line in result.kinds) == result.points_lost
        assert all(line.points >= 0 for line in result.items)


def test_another_defect_never_raises_the_score():
    rng = random.Random(7)
    for _ in range(300):
        book = _random_book(rng)
        extra = LevelItem(id="extra", kind="tear_chip", band=rng.randint(1, 5))
        assert grade_levels(book + [extra]).score <= grade_levels(book).score


def test_the_score_places_a_book_inside_its_grade():
    one_tear = grade_levels(items(tear_chip=[MINOR]))                     # exactly 9.2 alone: the middle of 920 to 939
    assert (one_tear.grade, one_tear.score) == ("9.2", 930)
    fine = grade_levels(items(spine_split=[MINOR], spine_stress=[MAJOR], corner_wear=[MAJOR], stain=[TRACE]))
    assert fine.grade == "5.5" and 550 <= fine.score <= 599 and fine.held_by in ("spine_split", "spine_stress")


def test_the_worst_kind_carries_the_most_points():
    result = grade_levels(items(detached_cover=[0], corner_wear=[MINOR], tear_chip=[MINOR]))
    by_kind = {line.kind: line.points for line in result.kinds}
    assert result.held_by == "detached_cover" and by_kind["detached_cover"] > 10 * by_kind["tear_chip"] > 0


# ── pressing ───────────────────────────────────────────────────────────────────────────────────────────

def test_pressing_takes_out_bends_and_rolls_and_leaves_what_breaks_the_colour():
    book = [LevelItem(id="bend", kind="crease_bend", band=SEVERE, colour_broken=False),
            LevelItem(id="crease", kind="crease_bend", band=MODERATE, colour_broken=True),
            LevelItem(id="roll", kind="spine_roll", band=MODERATE),
            LevelItem(id="tear", kind="tear_chip", band=MINOR)]
    result = grade_levels(book)
    pressed = result.after_pressing
    assert sorted(pressed.pressed_ids) == ["bend", "roll"]
    assert pressed.grade == grade_levels(book[1:2] + book[3:]).grade
    assert pressed.score > result.score and pressed.gain == pressed.score - result.score
    gains = {line.id: line.press_gain for line in result.items}
    assert gains["bend"] > 0 and gains["roll"] > 0 and gains["crease"] == 0 and gains["tear"] == 0


def test_the_worked_book_of_section_9():
    book = [LevelItem("split", "spine_split", MAJOR), LevelItem("staple", "staple_issue", MAJOR),
            LevelItem("bend", "crease_bend", SEVERE, colour_broken=False), LevelItem("roll", "spine_roll", MODERATE),
            LevelItem("corner-1", "corner_wear", MINOR), LevelItem("corner-2", "corner_wear", MINOR)]
    result = grade_levels(book)
    assert (result.grade, result.score, result.points_lost) == ("4.0", 406, 594)
    assert {line.id: (line.alone, line.points, line.press_gain) for line in result.items} == {
        "split": ("7.0", 184, 0), "staple": ("7.0", 184, 0), "bend": ("8.0", 104, 66), "roll": ("8.0", 104, 66),
        "corner-1": ("9.4", 9, 0), "corner-2": ("9.4", 9, 0)}
    pressed = result.after_pressing
    assert (pressed.grade, pressed.score, pressed.gain, sorted(pressed.pressed_ids)) == ("5.0", 545, 139, ["bend", "roll"])


def test_a_crease_nobody_has_called_a_bend_is_not_pressed_out():
    result = grade_levels([LevelItem(id="c", kind="crease_bend", band=MAJOR)])
    assert result.after_pressing.pressed_ids == [] and result.after_pressing.gain == 0


# ── from the product's defect records ──────────────────────────────────────────────────────────────────

def test_defect_records_become_items():
    def record(id, kind, severity, **more):
        base = dict(id=id, defect_type=kind, severity=severity, is_duplicate=False, color_break=False,
                    severity_assessment=SimpleNamespace(color_break=None))
        return SimpleNamespace(**{**base, **more})
    made = items_from_defects([
        record("a", "tear_chip", "minor"),
        record("b", "crease_bend", SimpleNamespace(value="major"), color_break=True),
        record("c", "crease_bend", "moderate", severity_assessment=SimpleNamespace(color_break=False)),
        record("d", "corner_wear", "negligible"),
        record("dup", "tear_chip", "severe", is_duplicate=True),
    ])
    assert [(i.id, i.kind, i.band, i.colour_broken) for i in made] == [
        ("a", "tear_chip", 2, None), ("b", "crease_bend", 4, True), ("c", "crease_bend", 3, False), ("d", "corner_wear", 1, None)]
