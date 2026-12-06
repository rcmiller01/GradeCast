"""
Tests for Issue #31 — Create Family Rubric Config Area and Loader Contract.

Validates:
1. RubricLoader Protocol is runtime_checkable.
2. InMemoryRubricLoader satisfies RubricLoader.
3. FileSystemRubricLoader satisfies RubricLoader.
4. 4 required rubric YAML files exist.
5. FileSystemRubricLoader finds all 4 required families.
6. FileSystemRubricLoader returns correct current version.
7. load_rubric returns correct required fields.
8. InMemoryRubricLoader CRUD operations work.
9. KeyError raised for unknown family bucket.
10. Version convention: later version > earlier version.
"""

from __future__ import annotations

import os

import pytest

RUBRICS_DIR = os.path.join(
    os.path.dirname(__file__),
    "..",
    "app",
    "harness",
    "families",
    "rubrics",
)
RUBRICS_DIR = os.path.normpath(RUBRICS_DIR)

REQUIRED_FAMILIES = [
    "spine_defects",
    "corner_edge_wear",
    "crease_fold_defects",
    "stain_discoloration",
]


# ---------------------------------------------------------------------------
# 1. Protocol
# ---------------------------------------------------------------------------

def test_rubric_loader_protocol_is_runtime_checkable():
    from app.harness.families.rubric_loader import InMemoryRubricLoader, RubricLoader
    loader = InMemoryRubricLoader()
    assert isinstance(loader, RubricLoader)


def test_filesystem_loader_satisfies_protocol():
    from app.harness.families.rubric_loader import FileSystemRubricLoader, RubricLoader
    loader = FileSystemRubricLoader()
    assert isinstance(loader, RubricLoader)


# ---------------------------------------------------------------------------
# 2. Rubric directory and YAML files exist
# ---------------------------------------------------------------------------

def test_rubrics_directory_exists():
    assert os.path.isdir(RUBRICS_DIR), f"rubrics/ directory not found: {RUBRICS_DIR}"


@pytest.mark.parametrize("family_bucket", REQUIRED_FAMILIES)
def test_rubric_yaml_file_exists(family_bucket):
    # File should match pattern <bucket>_v1.yaml
    path = os.path.join(RUBRICS_DIR, f"{family_bucket}_v1.yaml")
    assert os.path.isfile(path), f"Rubric file missing: {path}"


# ---------------------------------------------------------------------------
# 3. FileSystemRubricLoader discovers all required families
# ---------------------------------------------------------------------------

def test_filesystem_loader_lists_all_4_required_families():
    from app.harness.families.rubric_loader import FileSystemRubricLoader
    loader = FileSystemRubricLoader()
    available = loader.list_available_rubrics()
    for family in REQUIRED_FAMILIES:
        assert family in available, f"{family!r} not listed in available rubrics"


def test_filesystem_loader_current_version_is_1():
    from app.harness.families.rubric_loader import FileSystemRubricLoader
    loader = FileSystemRubricLoader()
    for family in REQUIRED_FAMILIES:
        version = loader.get_current_rubric_version(family)
        assert version == "1", f"Expected version '1' for {family}, got {version!r}"


# ---------------------------------------------------------------------------
# 4. FileSystemRubricLoader loads YAML content (requires PyYAML)
# ---------------------------------------------------------------------------

yaml = pytest.importorskip("yaml", reason="PyYAML not installed — skipping YAML load tests")


def test_filesystem_loader_loads_spine_defects_rubric():
    from app.harness.families.rubric_loader import FileSystemRubricLoader
    loader = FileSystemRubricLoader()
    rubric = loader.load_rubric("spine_defects", version="1")
    assert rubric.get("family_bucket") == "spine_defects"
    assert "severity_guidance" in rubric
    assert "impostor_patterns" in rubric


@pytest.mark.parametrize("family_bucket", REQUIRED_FAMILIES)
def test_filesystem_loader_rubric_has_required_fields(family_bucket):
    from app.harness.families.rubric_loader import FileSystemRubricLoader
    loader = FileSystemRubricLoader()
    rubric = loader.load_rubric(family_bucket, version="1")
    required_fields = {"family_bucket", "version", "description", "severity_guidance"}
    for field in required_fields:
        assert field in rubric, f"Rubric {family_bucket!r} missing field: {field!r}"


def test_filesystem_loader_caches_on_second_load():
    from app.harness.families.rubric_loader import FileSystemRubricLoader
    loader = FileSystemRubricLoader()
    r1 = loader.load_rubric("spine_defects", version="1")
    r2 = loader.load_rubric("spine_defects", version="1")
    assert r1 is r2, "Second load should return cached object"


# ---------------------------------------------------------------------------
# 5. InMemoryRubricLoader CRUD
# ---------------------------------------------------------------------------

def test_in_memory_loader_register_and_load():
    from app.harness.families.rubric_loader import InMemoryRubricLoader
    loader = InMemoryRubricLoader()
    loader.register("spine_defects", "1.0", {"family_bucket": "spine_defects",
                                               "version": "1.0",
                                               "severity_guidance": {}})
    rubric = loader.load_rubric("spine_defects")
    assert rubric["family_bucket"] == "spine_defects"


def test_in_memory_loader_list_available():
    from app.harness.families.rubric_loader import InMemoryRubricLoader
    loader = InMemoryRubricLoader(rubrics={
        ("spine_defects", "1.0"): {},
        ("corner_edge_wear", "1.0"): {},
    })
    available = loader.list_available_rubrics()
    assert "spine_defects" in available
    assert "corner_edge_wear" in available
    assert len(available) == 2


def test_in_memory_loader_get_current_version():
    from app.harness.families.rubric_loader import InMemoryRubricLoader
    loader = InMemoryRubricLoader(rubrics={
        ("spine_defects", "1.0"): {},
        ("spine_defects", "2.0"): {},
    })
    assert loader.get_current_rubric_version("spine_defects") == "2.0"


def test_unknown_family_raises_key_error():
    from app.harness.families.rubric_loader import InMemoryRubricLoader
    loader = InMemoryRubricLoader()
    with pytest.raises(KeyError):
        loader.load_rubric("nonexistent_family")


# ---------------------------------------------------------------------------
# 6. Version ordering — later version beats earlier
# ---------------------------------------------------------------------------

def test_version_ordering_prefers_higher():
    from app.harness.families.rubric_loader import InMemoryRubricLoader
    loader = InMemoryRubricLoader(rubrics={
        ("spine_defects", "1"): {"v": 1},
        ("spine_defects", "2"): {"v": 2},
        ("spine_defects", "10"): {"v": 10},
    })
    assert loader.get_current_rubric_version("spine_defects") == "10"
