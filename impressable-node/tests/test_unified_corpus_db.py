"""Database side of the unified corpus (WO-2026-07-26-C phase 3).

Skips cleanly when the live Postgres is not reachable, so CI without a
database still passes. The tests exist to catch the two failure modes
that actually bit us: writing to the wrong database, and file/DB drift.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.local_evidence

ROOT = Path(__file__).resolve().parents[2]
REG = ROOT / "data" / "registry"
sys.path.insert(0, str(ROOT / "scripts" / "data"))


def _conn():
    try:
        import psycopg2
    except ImportError:
        pytest.skip("psycopg2 not available")
    from sync_registry_to_db import database_url
    try:
        return psycopg2.connect(database_url(), connect_timeout=3)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"database unreachable: {exc}")


def _rows(path):
    p = REG / path
    if not p.is_file():
        pytest.skip(f"{path} not built")
    return [json.loads(l) for l in p.open() if l.strip()]


def test_targets_the_live_database_not_the_empty_one():
    """Three DATABASE_URLs disagree (5432 empty, 5433 dead, 5434 live).
    The resolver must land on the one with real audit history."""
    cur = _conn().cursor()
    cur.execute("SELECT count(*) FROM audit_events")
    assert cur.fetchone()[0] > 0, (
        "resolved to a database with no audit history — likely the empty "
        "5432 instance rather than the live one")


def test_label_counts_match_the_files():
    cur = _conn().cursor()
    cur.execute("SELECT count(*) FROM unified_labels")
    assert cur.fetchone()[0] == len(_rows("unique_labels.jsonl"))


def test_per_family_counts_match_the_files():
    from collections import Counter
    cur = _conn().cursor()
    cur.execute("SELECT family, count(*) FROM unified_labels GROUP BY 1")
    assert dict(cur.fetchall()) == dict(
        Counter(r["family"] for r in _rows("unique_labels.jsonl")))


def test_gold_v4_decisions_are_in_the_database():
    """524 covers of owner-tier review that previously lived in one file."""
    cur = _conn().cursor()
    cur.execute("SELECT count(DISTINCT cover_key) FROM gold_v4_decisions")
    assert cur.fetchone()[0] == 524


def test_gold_view_excludes_model_tiers_and_quarantine():
    cur = _conn().cursor()
    cur.execute("SELECT count(*) FROM gold_labels WHERE quarantined")
    assert cur.fetchone()[0] == 0
    cur.execute("""SELECT count(*) FROM gold_labels
                   WHERE provenance_tier NOT IN
                         ('human_audit_owner','human_qa')""")
    assert cur.fetchone()[0] == 0


def test_placeholder_image_is_quarantined():
    """The scraper's 'IMAGE NOT FOUND' starfield reached the corpus under
    28 comic titles and collected tear_chip labels."""
    cur = _conn().cursor()
    cur.execute("SELECT count(*) FROM unified_images WHERE quarantined")
    assert cur.fetchone()[0] >= 1
    cur.execute("""SELECT count(*) FROM unified_labels l
                    JOIN unified_images i ON i.sha256 = l.image_sha256
                   WHERE i.quarantined AND NOT l.quarantined""")
    assert cur.fetchone()[0] == 0, "quarantine did not propagate to labels"


def test_every_image_row_is_content_addressed():
    """The same bytes live at up to 56 paths; sha256 must be unique and
    every path retained."""
    cur = _conn().cursor()
    cur.execute("SELECT count(*), count(DISTINCT sha256) FROM unified_images")
    total, distinct = cur.fetchone()
    assert total == distinct
    cur.execute("SELECT count(*) FROM unified_images "
                "WHERE path_count <> jsonb_array_length(paths)")
    assert cur.fetchone()[0] == 0


def test_boxes_survive_the_frame_constraint():
    cur = _conn().cursor()
    cur.execute("""SELECT count(*) FROM unified_labels
                   WHERE bbox_x < 0 OR bbox_y < 0 OR bbox_w <= 0
                      OR bbox_h <= 0 OR bbox_x + bbox_w > 1.0001
                      OR bbox_y + bbox_h > 1.0001""")
    assert cur.fetchone()[0] == 0
