"""Tests for the unified data registry (WO-2026-07-26-C).

The registry exists because lookup failures across scattered folders
produced a day of wrong conclusions on 2026-07-26. These pin the
properties that prevent a repeat.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
REG = ROOT / "data/registry"
BUILDER = ROOT / "scripts/data/build_data_registry.py"

pytestmark = pytest.mark.local_evidence


def load(name):
    return [json.loads(l) for l in (REG / f"{name}.jsonl").read_text().splitlines() if l.strip()]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


# ── Rule: the registry is an index, never a mutation ──────────────────────

def test_gold_annotations_match_their_recorded_freeze():
    """v3 and v4 must be byte-identical after any registry build."""
    for base, key in (("data/gold_detection_set", "annotations_test.json"),
                      ("data/gold_detection_set_v4", "annotations_test.json")):
        freeze = json.loads((ROOT / base / "BENCHMARK_FREEZE.json").read_text())
        recorded = freeze["files"][key]
        assert sha256(ROOT / base / key) == recorded, f"{base}/{key} changed"


def test_builder_verifies_gold_unchanged_and_writes_only_registry():
    src = BUILDER.read_text()
    assert "changed during build" in src, "build must abort if gold moves"
    assert "gold_unchanged" in src


# ── Variant linking: the failure that cost a day ──────────────────────────

def test_variant_members_are_within_the_phash_radius():
    meta = json.loads((REG / "REGISTRY.json").read_text())
    radius = meta["phash_radius"]
    for v in load("variants"):
        for m in v["members"]:
            assert m["phash_distance"] <= radius


def test_variant_best_member_is_actually_the_largest():
    for v in load("variants"):
        assert v["best_megapixels"] == max(m["megapixels"] for m in v["members"])
        best = [m for m in v["members"] if m["path"] == v["best_path"]]
        assert len(best) == 1


def test_every_image_belongs_to_exactly_one_variant_group():
    images = {i["path"] for i in load("images")}
    seen = set()
    for v in load("variants"):
        for m in v["members"]:
            assert m["path"] not in seen, f"{m['path']} in two groups"
            seen.add(m["path"])
    assert seen == images


def test_high_res_originals_link_to_gold_copies():
    """The concrete regression: filename matching found 83 of these,
    perceptual hashing finds them all."""
    cross = [v for v in load("variants")
             if v["member_count"] > 1
             and "gold_v3" in v["pools"]
             and {"highres_manual", "yolo_vlm_3k"} & set(v["pools"])]
    assert len(cross) > 200, f"expected hundreds of cross-pool links, got {len(cross)}"


# ── Provenance: no label may be untraceable ───────────────────────────────

def test_every_label_carries_a_known_provenance_tier():
    tiers = set(json.loads((REG / "REGISTRY.json").read_text())["provenance_tiers"])
    for l in load("labels"):
        assert l["provenance_tier"] in tiers


def test_owner_audited_labels_are_distinguishable_from_qa():
    labels = load("labels")
    owner = [l for l in labels if l["provenance_tier"] == "human_audit_owner"]
    assert owner, "v4 completeness-pass additions must be tier-separated"
    assert all(l["benchmark_version"] == "v4" for l in owner)


def test_v4_labels_resolve_to_real_images():
    """v4 is a label-only revision reusing v3 images; its rows pointed at
    a non-existent images/ directory and silently indexed nothing."""
    v4 = [l for l in load("labels") if l["benchmark_version"] == "v4"]
    assert v4
    unresolved = [l for l in v4 if not l.get("image_sha256")]
    assert not unresolved, f"{len(unresolved)} v4 labels resolve to no image"


def test_normalised_boxes_are_within_the_frame():
    for l in load("labels"):
        nb = l.get("bbox_norm")
        if not nb:
            continue
        x, y, w, h = nb
        assert -0.01 <= x <= 1.01 and -0.01 <= y <= 1.01
        assert 0 <= w <= 1.01 and 0 <= h <= 1.01


# ── The acceptance query ──────────────────────────────────────────────────

def test_acceptance_query_returns_audited_regions_on_high_res_images():
    """'every audited stain region on an image above 2 MP' — the question
    that took a day of archaeology this week."""
    variants = load("variants")
    best = {m["path"]: v["best_megapixels"] for v in variants for m in v["members"]}
    hits = [l for l in load("labels")
            if l["family"] == "stain" and l["benchmark_version"] == "v4"
            and not l.get("excluded") and best.get(l["image_path"], 0) >= 2.0]
    assert len(hits) > 100, f"expected 100+ high-res stain regions, got {len(hits)}"


# --- WO-2026-07-26-C phase 2: multi-version ingestion + dedup ---

def _unique():
    p = REG / "unique_labels.jsonl"
    if not p.exists():
        pytest.skip("unique_labels.jsonl not built")
    return [json.loads(l) for l in p.open() if l.strip()]


def test_schema_mapped_by_name_not_index():
    """Index 4 is 'stain' in most pools and 'foxing' in gold; index 8 is
    'tape', 'spine_issue', or 'missing_piece' depending on version. Every
    label must record an original_class consistent with its family."""
    import sys
    sys.path.insert(0, str(ROOT / "scripts" / "data"))
    from build_data_registry import CANONICAL_FOLD, CANONICAL_FAMILIES

    rows = [json.loads(l) for l in (REG / "labels.jsonl").open() if l.strip()]
    checked = 0
    for r in rows:
        oc = r.get("original_class")
        if not oc:
            continue
        assert CANONICAL_FOLD.get(oc, oc) == r["family"], (
            f"{oc} mapped to {r['family']} in {r['benchmark_version']}")
        assert r["family"] in CANONICAL_FAMILIES
        checked += 1
    assert checked > 400_000, f"only {checked} labels carried a source class"


def test_identical_pool_exports_fully_collapse():
    """yolo_vlm_3k and premium_dataset are the same labelling pass exported
    twice. If dedup is sound they merge with no leftovers."""
    u = _unique()
    for a, b in (("data/yolo_vlm_3k_dataset", "data/premium_dataset"),
                 ("data/yolo_vlm_v3_dataset", "data/premium_dataset_v6")):
        orphans = [r for r in u if a in r["versions"] and b not in r["versions"]]
        assert not orphans, f"{len(orphans)} {a} labels failed to merge with {b}"


def test_dedup_is_idempotent_under_family():
    """No two unique rows on the same cover+family may overlap at IoU>=0.5."""
    import sys
    sys.path.insert(0, str(ROOT / "scripts" / "data"))
    from dedup_labels import iou, IOU_SAME

    by_key = {}
    for r in _unique():
        by_key.setdefault((r["cover_entity"], r["family"]), []).append(r)
    for (ent, fam), rows in list(by_key.items())[:4000]:
        for i, a in enumerate(rows):
            for b in rows[i + 1:]:
                assert iou(a["bbox_norm"], b["bbox_norm"]) < IOU_SAME, (
                    f"duplicate survived on {ent}/{fam}")


def test_unique_labels_keep_provenance_and_sources():
    u = _unique()
    tiers = {"human_audit_owner", "human_qa", "vlm_confirmed",
             "model_only", "app_user_correction"}
    for r in u:
        assert r["provenance_tier"] in tiers
        assert r["versions"], "a unique label lost its source versions"
        assert r["n_versions"] == len(r["versions"])


def test_small_diffuse_families_exceed_gold_alone():
    """The point of the merge: stain/foxing/surface_wear must have
    materially more unique labels than the gold set the bake-off used."""
    u = _unique()
    from collections import Counter
    fam = Counter(r["family"] for r in u)
    for f, gold_v4 in (("stain", 695), ("foxing", 635), ("surface_wear", 1382)):
        assert fam[f] > gold_v4 * 2, f"{f}: {fam[f]} vs gold {gold_v4}"


# --- corpus splits (retrain prerequisite) ---

def _splits():
    p = REG / "splits.json"
    if not p.exists():
        pytest.skip("splits.json not built")
    return json.loads(p.read_text())


def _group_of():
    g = {}
    for row in load("variants"):
        for m in row["members"]:
            g[m["path"]] = row["variant_group"]
    return g


def test_frozen_test_books_never_leak_into_train():
    """507 frozen-test images span 386 variant groups whose other members
    (915 images, 13,411 labels) live in premium_dataset, yolo_vlm_3k and
    elsewhere. Splitting per-image would put those in train and inflate
    every metric with no way to see it in the numbers."""
    s = _splits()
    go = _group_of()
    frozen = json.loads(
        (ROOT / "data/gold_detection_set/annotations_test.json").read_text())
    test_groups = {go[f"data/gold_detection_set/{i['file_name']}"]
                   for i in frozen["images"]
                   if f"data/gold_detection_set/{i['file_name']}" in go}
    leaked = [g for g in test_groups
              if g in s["splits"] and s["splits"][g] != "test"]
    assert not leaked, f"{len(leaked)} frozen-test groups leaked out of test"

    siblings = {p for p, g in go.items() if g in test_groups}
    outside = [p for p in siblings
               if s["splits"].get(go[p], "test") != "test"]
    assert not outside, f"{len(outside)} sibling images of test books in train"


def test_split_assignment_is_deterministic():
    """Rebuilds must agree; no RNG in the split."""
    import hashlib
    s = _splits()
    go = _group_of()
    frozen = json.loads(
        (ROOT / "data/gold_detection_set/annotations_test.json").read_text())
    test_groups = {go[f"data/gold_detection_set/{i['file_name']}"]
                   for i in frozen["images"]
                   if f"data/gold_detection_set/{i['file_name']}" in go}
    frac = s["val_fraction_of_remainder"]
    for gid, assigned in s["splits"].items():
        if gid in test_groups:
            continue
        h = int(hashlib.sha256(gid.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
        assert assigned == ("val" if h < frac else "train")


def test_every_family_has_all_three_splits():
    for fam, c in _splits()["per_family"].items():
        for sp in ("train", "val", "test"):
            assert c.get(sp, 0) > 0, f"{fam} has no {sp} labels"
