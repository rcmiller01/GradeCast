"""Pytest configuration helpers for path setup."""

from __future__ import annotations

import os
import sys

import pytest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT.parent))

import ci_test_support as _ci_test_support

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Existing pipeline fixtures use intentionally flat synthetic images. Keep
# legacy tests non-blocking while dedicated quality-gate tests exercise
# enforced behavior explicitly.
os.environ.setdefault("UPLOAD_QUALITY_GATE_DRY_RUN", "true")
# No test may start the PriceCharting daily refresh: its start-up catch-up would call the real API.
os.environ["ENABLE_MARKET_VALUE_REFRESH"] = "false"


def pytest_addoption(parser, pluginmanager):
    # Repository-level runs load ci_test_support from the root conftest. When
    # this tests directory is pytest's root, expose the same policy directly.
    # A nested pytest_plugins declaration is rejected during repository-wide
    # collection by current pytest releases.
    if not pluginmanager.hasplugin("ci_test_support"):
        _ci_test_support.pytest_addoption(parser)
    parser.addoption(
        "--update-golden",
        action="store_true",
        default=False,
        help="Regenerate golden fixture files instead of comparing against them.",
    )


def pytest_configure(config):
    if not config.pluginmanager.hasplugin("ci_test_support"):
        _ci_test_support.pytest_configure(config)


def pytest_collection_modifyitems(config, items):
    if not config.pluginmanager.hasplugin("ci_test_support"):
        _ci_test_support.pytest_collection_modifyitems(config, items)


@pytest.fixture(autouse=True, scope="session")
def _no_provider_calls():
    """The live check of an account's model key (services/own_key.probe) never leaves the test run.

    Called plainly it answers "valid" without a request. A test that passes its own transport gets the
    real function, which then talks only to that transport. Session-wide, because module-scoped
    fixtures (the two-account world) store keys before any per-test fixture has run.
    """
    from app.services import own_key

    real = own_key.probe
    patch = pytest.MonkeyPatch()
    patch.setattr(own_key, "probe",
                  lambda key, transport=None: real(key, transport=transport) if transport is not None else own_key.Check("valid"))
    yield
    patch.undo()


@pytest.fixture
def sqlite_db(monkeypatch):
    """Session factory for an in-memory SQLite database with every table (tests/sqlite_db.py),
    installed as app.core.database's engine for the test."""
    from tests.sqlite_db import sqlite_engine, use_sqlite

    engine = sqlite_engine()
    yield use_sqlite(monkeypatch, engine)
    engine.dispose()
