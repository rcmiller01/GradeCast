"""Tests that read a file kept only in the private repository (alpha plan M3, item 3.6).

The public GradeCast tree ships the product's tests, and every one of them must run there. A few
product tests also compare the code with a file that stays private: a plan draft, a model record, the
home deployment's Redis users, labelled training data. Here those files exist and the tests run; in the
public tree they are absent and the test is skipped, saying which file it needs.
"""
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


def needs_private(*paths: str):
    """Skip unless every path (relative to the repository's top folder) exists."""
    missing = [path for path in paths if not (REPO / path).exists()]
    return pytest.mark.skipif(bool(missing), reason=f"reads {', '.join(missing)}, kept in the private repository")
