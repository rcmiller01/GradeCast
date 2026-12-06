"""Explicit opt-in for owner-only artifact and live-corpus validation."""
import pytest


def pytest_addoption(parser):
    parser.addoption("--run-local-evidence", action="store_true", default=False,
                     help="Run tests requiring owner-provided frozen evidence or live corpus data")


def pytest_configure(config):
    config.addinivalue_line("markers", "local_evidence: requires owner-provided local evidence; opt in with --run-local-evidence")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--run-local-evidence"):
        return
    skip = pytest.mark.skip(reason="Owner-only evidence test; use --run-local-evidence in the authorized local workspace")
    for item in items:
        if "local_evidence" in item.keywords:
            item.add_marker(skip)


def require_local_sources(*relative_paths):
    """Skip private-driver tests before import when their ignored source is absent.

    Public contracts must not use this helper. Local research drivers remain
    intentionally unversioned; their synthetic tests still run in the owner's
    checkout and report an explicit module skip in a clean public checkout.
    """
    from pathlib import Path
    root = Path(__file__).resolve().parent
    missing = [name for name in relative_paths if not (root / name).is_file()]
    if missing:
        pytest.skip("Private local research source is not distributed: " + ", ".join(missing),
                    allow_module_level=True)
