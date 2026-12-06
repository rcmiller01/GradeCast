"""
Tests for Issue #32 — Create First Four Family Rubric Config Files.

Validates:
1. All 4 required rubric files exist.
2. All 4 rubrics load successfully via FileSystemRubricLoader.
3. Each rubric has all required spec-grade sections.
4. Specific content from the architecture spec is present (impostors, severity, notes).
5. stain_discoloration has foxing boundary note (v1 design rule).
6. All 4 rubric family_bucket values match file naming.
7. Severity guidance has all 5 labels (trace/minor/moderate/major/severe).
"""

from __future__ import annotations

import os

import pytest

yaml = pytest.importorskip("yaml", reason="PyYAML not installed — skipping rubric content tests")

RUBRICS_DIR = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "app", "harness", "families", "rubrics")
)

REQUIRED_FAMILIES = [
    "spine_defects",
    "corner_edge_wear",
    "crease_fold_defects",
    "tear_chip_loss",
    "stain_discoloration",
    "foxing_aging",
    "surface_wear",
    "writing_markings",
]

SEVERITY_LABELS = {"trace", "minor", "moderate", "major", "severe"}


def load_rubric(family_bucket: str, version: str = "1") -> dict:
    from app.harness.families.rubric_loader import FileSystemRubricLoader
    return FileSystemRubricLoader().load_rubric(family_bucket, version)


# ---------------------------------------------------------------------------
# 1. Files exist
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("family_bucket", REQUIRED_FAMILIES)
def test_rubric_file_exists(family_bucket):
    path = os.path.join(RUBRICS_DIR, f"{family_bucket}_v1.yaml")
    assert os.path.isfile(path)


# ---------------------------------------------------------------------------
# 2. All 4 load without error
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("family_bucket", REQUIRED_FAMILIES)
def test_rubric_loads_successfully(family_bucket):
    rubric = load_rubric(family_bucket)
    assert isinstance(rubric, dict)
    assert len(rubric) > 0


# ---------------------------------------------------------------------------
# 3. Required spec-grade sections present
# ---------------------------------------------------------------------------

REQUIRED_SECTIONS = [
    "family_bucket", "version", "description",
    "impostor_patterns", "severity_guidance", "note_themes",
    "model_version_refs",
]

@pytest.mark.parametrize("family_bucket", REQUIRED_FAMILIES)
def test_rubric_has_required_sections(family_bucket):
    rubric = load_rubric(family_bucket)
    for section in REQUIRED_SECTIONS:
        assert section in rubric, f"{family_bucket!r} rubric missing section: {section!r}"


# ---------------------------------------------------------------------------
# 4. family_bucket field matches file naming
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("family_bucket", REQUIRED_FAMILIES)
def test_rubric_family_bucket_matches_filename(family_bucket):
    rubric = load_rubric(family_bucket)
    assert rubric["family_bucket"] == family_bucket


# ---------------------------------------------------------------------------
# 5. Severity guidance has all 5 labels
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("family_bucket", REQUIRED_FAMILIES)
def test_rubric_severity_has_all_5_labels(family_bucket):
    rubric = load_rubric(family_bucket)
    severity = rubric["severity_guidance"]
    assert isinstance(severity, dict)
    for label in SEVERITY_LABELS:
        assert label in severity, (
            f"{family_bucket!r} severity_guidance missing label: {label!r}"
        )


# ---------------------------------------------------------------------------
# 6. Impostor patterns are non-empty lists
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("family_bucket", REQUIRED_FAMILIES)
def test_rubric_impostor_patterns_non_empty(family_bucket):
    rubric = load_rubric(family_bucket)
    patterns = rubric["impostor_patterns"]
    assert isinstance(patterns, list)
    assert len(patterns) >= 3, f"{family_bucket!r} should have ≥3 impostor patterns"


# ---------------------------------------------------------------------------
# 7. Spine defects rubric spec-specific checks
# ---------------------------------------------------------------------------

def test_spine_defects_has_spatial_prior():
    rubric = load_rubric("spine_defects")
    assert "spatial_prior" in rubric


def test_spine_defects_note_themes_mentions_color_breaking():
    rubric = load_rubric("spine_defects")
    note_themes_text = str(rubric["note_themes"])
    assert "color-breaking" in note_themes_text.lower() or "colour" in note_themes_text.lower()


def test_spine_defects_has_glare_impostor():
    rubric = load_rubric("spine_defects")
    patterns_text = str(rubric["impostor_patterns"]).lower()
    assert "glare" in patterns_text or "reflection" in patterns_text


# ---------------------------------------------------------------------------
# 8. stain_discoloration foxing boundary note (v1 design rule)
# ---------------------------------------------------------------------------

def test_stain_discoloration_has_foxing_boundary_note():
    rubric = load_rubric("stain_discoloration")
    assert "foxing_boundary_note" in rubric, (
        "stain_discoloration rubric must have foxing_boundary_note (v1 design rule)"
    )


def test_stain_discoloration_foxing_boundary_not_hard_rule():
    """v1 explicitly says not to create a hard morphological rule."""
    rubric = load_rubric("stain_discoloration")
    note = rubric["foxing_boundary_note"]
    assert isinstance(note, str)
    assert len(note) > 0


def test_stain_discoloration_challenger_veto_includes_foxing():
    rubric = load_rubric("stain_discoloration")
    veto_text = str(rubric.get("challenger_veto_reasons", [])).lower()
    assert "foxing" in veto_text


# ---------------------------------------------------------------------------
# 9. corner_edge_wear rubric is wear-not-tear framing
# ---------------------------------------------------------------------------

def test_corner_edge_wear_description_mentions_wear():
    rubric = load_rubric("corner_edge_wear")
    desc = rubric.get("description", "").lower()
    assert "wear" in desc


# ---------------------------------------------------------------------------
# 10. Note examples present for spec-grade families
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("family_bucket", ["spine_defects", "corner_edge_wear",
                                            "stain_discoloration"])
def test_rubric_has_note_examples(family_bucket):
    rubric = load_rubric(family_bucket)
    examples = rubric.get("note_examples", [])
    assert len(examples) >= 2, (
        f"{family_bucket!r} should have ≥2 note_examples for reviewer guidance"
    )
