"""
Smoke tests for Issue #19 — Harness Package Skeleton.

Verifies that all harness package boundaries exist and are importable
without breaking any existing app behavior.
"""

import importlib


HARNESS_PACKAGES = [
    "app.harness",
    "app.harness.core",
    "app.harness.schemas",
    "app.harness.runtime",
    "app.harness.families",
    "app.harness.review",
    "app.harness.persistence",
    "app.harness.reporting",
]


def test_all_harness_packages_importable():
    """All harness package boundaries must exist and import without errors."""
    for package_path in HARNESS_PACKAGES:
        mod = importlib.import_module(package_path)
        assert mod is not None, f"{package_path} failed to import"


def test_harness_package_has_all_attribute():
    """Top-level harness package declares its public compatibility exports."""
    import app.harness as harness

    assert hasattr(harness, "__all__")
    expected_exports = {
        "TrustTier",
        "DetectorOutput",
        "ChallengerOutput",
        "SeverityDetectorOutput",
        "SeverityOutput",
        "CropBundle",
        "DecisionRecord",
        "ExistenceGateResult",
        "FamilyResult",
        "BaseFamilyLane",
        "CropService",
    }
    assert expected_exports == set(harness.__all__)


def test_harness_packages_have_docstrings():
    """Each harness package must have a module docstring describing its boundary."""
    for package_path in HARNESS_PACKAGES:
        mod = importlib.import_module(package_path)
        assert mod.__doc__ is not None and len(mod.__doc__.strip()) > 0, (
            f"{package_path} is missing a module docstring"
        )


def test_schemas_does_not_import_runtime():
    """harness.schemas must not depend on harness.runtime (dependency direction rule)."""
    import ast
    import pathlib

    schemas_init = (
        pathlib.Path(__file__).parent.parent
        / "app"
        / "harness"
        / "schemas"
        / "__init__.py"
    )
    source = schemas_init.read_text()
    tree = ast.parse(source)

    forbidden_prefixes = ("app.harness.runtime", "app.harness.families", "app.harness.review")

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if isinstance(node, ast.ImportFrom) and node.module:
                for prefix in forbidden_prefixes:
                    assert not node.module.startswith(prefix), (
                        f"harness.schemas must not import from {prefix} "
                        f"(found: {node.module})"
                    )


def test_existing_app_still_importable():
    """Verify core existing app modules still import cleanly after harness skeleton addition.

    Skipped when project dependencies (e.g. pydantic) are not installed in the
    current Python environment — this happens when running outside the poetry venv.
    The harness skeleton itself (the 4 tests above) does not require project deps.
    """
    import pytest

    pydantic = pytest.importorskip(
        "pydantic",
        reason="pydantic not installed in this env — skipping existing-app import check",
    )
    existing_modules = [
        "app",
        "app.core.grading_logic",
        "app.models.grading_model",
    ]
    for mod_path in existing_modules:
        mod = importlib.import_module(mod_path)
        assert mod is not None, f"Existing module {mod_path} failed to import after harness addition"
