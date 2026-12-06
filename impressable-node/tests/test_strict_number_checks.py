"""A JSON ``true`` is not a number.

Python's ``bool`` is a subclass of ``int``, so ``isinstance(True, int)`` and
``isinstance(True, (int, float))`` both hold and ``True`` reads as 1. Twice on 2026-11-28 a JSON
boolean passed a number check (token counts in decisions_luna.py, score floors in
region_score_floors.py), each fixed by hand at one site. This file holds the shared checks
(app/core/type_guards.py) to one contract and fails on any ``isinstance(..., int)`` that does not
also rule out ``bool``.
"""

import ast
import hashlib
import json
import math
import subprocess
import warnings
from pathlib import Path

import pytest

NODE = Path(__file__).resolve().parents[1]
REPO = NODE.parent
# Where a number check must also rule out bool: the app and every script folder
# (scripts/data/relabel had one of the two past bugs). Tracked files only.
CHECKED_DIRS = ("impressable-node/app", "impressable-node/scripts", "scripts")
GUARDS = NODE / "app" / "core" / "type_guards.py"
# Scripts whose exact source a frozen package or receipt elsewhere in the repository pins by
# SHA-256: editing one would make that package unreproducible, so its checks stay as they are. The
# exemption lapses (and the test says so) once no tracked file holds the script's current hash.
PINNED = {
    "scripts/data/five_view_contract.py",
    "scripts/data/postblind_signature_adjudication.py",
    "scripts/data/review_materialized_exposure.py",
    "scripts/data/serve_blind_eval_labeling.py",
    "scripts/evals/build_frozen_multiarm_runtime.py",
    "scripts/evals/frozen_multiarm_arm_worker.py",
    "scripts/evals/oc6_wp3_3_final_freeze_contract.py",
    "scripts/evals/oc6_wp3_3_final_freeze_resampler.py",
    "scripts/evals/p5_proposal_threshold_sweep.py",
    "scripts/evals/rfdetr_development_protocol.py",
    "scripts/evals/run_frozen_multiarm_eval.py",
    "scripts/evals/score_family_points_grade_oracle.py",
    "scripts/evals/select_frozen_s1_fleet.py",
    "scripts/research/capture_pilot_worker.py",
    "scripts/research/corner_research_worker.py",
}
# Training scripts are not edited outside a training change (CLAUDE.md).
TRAINING = {"impressable-node/scripts/train_detection.py"}
# Checks where an int is not a number from JSON: os.open takes a file descriptor for its path and
# int flags, and these guards mirror it.
NOT_A_NUMBER = {
    ("scripts/runtime_startup_preflight.py", "isinstance(value, int)"): "os.open path given as a file descriptor",
    ("scripts/runtime_startup_preflight.py", "isinstance(path, int)"): "os.open path given as a file descriptor",
    ("scripts/evals/reaudit_held_pair_grade_engines.py", "isinstance(flags, int)"): "os.open flags",
}


# --- the shared checks ---------------------------------------------------------------------------

def test_strict_int_takes_ints_only():
    from app.core.type_guards import is_strict_int

    assert [is_strict_int(v) for v in (0, 7, -3, 10**20)] == [True] * 4
    assert [is_strict_int(v) for v in (True, False, 1.0, "1", None)] == [False] * 5


def test_strict_number_takes_finite_ints_and_floats_only():
    from app.core.type_guards import is_strict_number

    assert [is_strict_number(v) for v in (0, 7, -3, 0.5, 1e300)] == [True] * 5
    assert [is_strict_number(v) for v in (True, False, math.nan, math.inf, -math.inf, "1", None)] == [False] * 7


# --- no unguarded number check -------------------------------------------------------------------

def _type_names(node: ast.AST) -> set:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _isinstance_call(node: ast.AST):
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "isinstance"
            and len(node.args) == 2):
        return node
    return None


def _rules_out_bool(call: ast.Call, parents: dict) -> bool:
    """True when the boolean expression the check sits in also tests the same value against bool,
    as in ``isinstance(x, bool) or not isinstance(x, int)`` or ``isinstance(x, int) and not isinstance(x, bool)``."""
    target = ast.unparse(call.args[0])
    node = call
    while isinstance(parents.get(node), (ast.BoolOp, ast.UnaryOp)):
        node = parents[node]
        if isinstance(node, ast.BoolOp):
            for sub in ast.walk(node):
                other = _isinstance_call(sub)
                if other and "bool" in _type_names(other.args[1]) and ast.unparse(other.args[0]) == target:
                    return True
    return False


def _bool_returned_earlier(call: ast.Call, parents: dict) -> bool:
    """True when an earlier statement in an enclosing block is ``if isinstance(x, bool): return/raise/...``
    for the same value, so a bool never reaches the check."""
    target = ast.unparse(call.args[0])
    node = call
    while node in parents:
        parent = parents[node]
        if isinstance(node, ast.stmt):
            for block in (getattr(parent, name, None) for name in ("body", "orelse", "finalbody")):
                if isinstance(block, list) and node in block:
                    for earlier in block[:block.index(node)]:
                        test = _isinstance_call(earlier.test) if isinstance(earlier, ast.If) else None
                        if test and ast.unparse(test.args[0]) == target and _type_names(test.args[1]) == {"bool"} \
                                and isinstance(earlier.body[-1], (ast.Return, ast.Raise, ast.Continue, ast.Break)):
                            return True
        node = parent
    return False


def unguarded_number_checks(source: str, label: str) -> list:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)    # old scripts' invalid escapes in strings
        tree = ast.parse(source)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    found = []
    for node in ast.walk(tree):
        call = _isinstance_call(node)
        if call and "int" in _type_names(call.args[1]) and "bool" not in _type_names(call.args[1]) \
                and not _rules_out_bool(call, parents) and not _bool_returned_earlier(call, parents):
            found.append(f"{label}:{call.lineno}: {ast.unparse(call)}")
    return found


@pytest.mark.parametrize("source, flagged", [
    ("isinstance(x, int)", True),
    ("isinstance(x, (int, float))", True),
    ("y = isinstance(x, (float, int)) and x > 0", True),
    ("isinstance(y, bool) or not isinstance(x, int)", True),          # a different value
    ("isinstance(x, bool) or not isinstance(x, (int, float))", False),
    ("bool(isinstance(x, int) and not isinstance(x, bool) and x > 0)", False),
    ("a is None or (isinstance(x, bool) or not isinstance(x, int))", False),
    ("isinstance(x, float)", False),                                   # bool is not a float
    ("isinstance(x, (str, bool, int))", False),
    ("if isinstance(x, bool):\n    return None\nif isinstance(x, int):\n    pass", False),
    ("for x in y:\n    if isinstance(x, bool):\n        continue\n    z = 1 if isinstance(x, int) else 0", False),
    ("if isinstance(x, bool):\n    y = 1\nif isinstance(x, int):\n    pass", True),     # falls through
    ("if isinstance(w, bool):\n    return None\nif isinstance(x, int):\n    pass", True),  # a different value
    ("if isinstance(x, int):\n    pass\nif isinstance(x, bool):\n    return None", True),  # too late
])
def test_the_check_tells_guarded_from_unguarded(source, flagged):
    assert bool(unguarded_number_checks(source, "s")) is flagged


def _checked_files(root: Path = REPO) -> list:
    """Tracked .py files under CHECKED_DIRS; in a copy without .git (a clean public tree), every one."""
    try:
        listed = subprocess.run(["git", "ls-files", "-z", "--", *(f"{d}/*.py" for d in CHECKED_DIRS)], cwd=root,
                                check=True, capture_output=True, text=True).stdout
        return sorted(name for name in listed.split("\0") if name)
    except (OSError, subprocess.CalledProcessError):
        return sorted(path.relative_to(root).as_posix() for d in CHECKED_DIRS for path in (root / d).rglob("*.py"))


def test_no_number_check_lets_a_bool_through():
    found = []
    for name in _checked_files():
        path = REPO / name
        if path == GUARDS or name in PINNED or name in TRAINING:
            continue
        found += [hit for hit in unguarded_number_checks(path.read_text(), name)
                  if (name, hit.split(": ", 1)[1]) not in NOT_A_NUMBER]
    assert not found, (
        "isinstance(..., int) is also true for True and False. Use is_strict_int / is_strict_number from "
        "app/core/type_guards.py (scripts: add `not isinstance(value, bool)` to the same expression):\n"
        + "\n".join(found))


def test_the_checks_run_in_a_copy_without_git_or_the_private_scripts(tmp_path):
    """GradeCast's suites also run in a clean copy of the public tree: no .git, and none of the scripts
    that stay private (scripts/runtime_startup_preflight.py among them)."""
    (tmp_path / "impressable-node" / "app").mkdir(parents=True)
    (tmp_path / "impressable-node" / "app" / "a.py").write_text("x = 1\n")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "b.py").write_text("y = 2\n")
    assert _checked_files(tmp_path) == ["impressable-node/app/a.py", "scripts/b.py"]
    assert _stale_allowances(tmp_path) == []


def _stale_allowances(root: Path = REPO) -> list:
    """NOT_A_NUMBER entries that match no check; a script absent from this tree (the public one) is skipped."""
    return [f"{name}: {expression}" for name, expression in NOT_A_NUMBER
            if (root / name).exists()
            and not any(hit.endswith(": " + expression)
                        for hit in unguarded_number_checks((root / name).read_text(), name))]


def test_every_not_a_number_allowance_still_matches_a_check():
    stale = _stale_allowances()
    assert not stale, "drop these from NOT_A_NUMBER:\n" + "\n".join(stale)


def test_a_pinned_script_is_exempt_only_while_its_pin_holds():
    present = sorted(name for name in PINNED if (REPO / name).exists())    # the public tree has none
    digests = {name: hashlib.sha256((REPO / name).read_bytes()).hexdigest() for name in present}
    if not digests:
        return
    patterns = [arg for digest in digests.values() for arg in ("-e", digest)]
    held = set(subprocess.run(["git", "grep", "-h", "-o", "-F", *patterns, "--", ".", ":!*.py", ":!*.jsonl"],
                              cwd=REPO, capture_output=True, text=True).stdout.split())
    lapsed = [f"{name}: no tracked file pins sha256 {digest[:12]}" for name, digest in digests.items()
              if digest not in held]
    lapsed += [f"{name}: has no unguarded check left" for name in present
               if not unguarded_number_checks((REPO / name).read_text(), name)]
    assert not lapsed, "drop these from PINNED (and fix their checks if the pin is gone):\n" + "\n".join(lapsed)


# --- the validators that let a JSON true through -------------------------------------------------

def test_a_slot_plan_order_of_true_is_refused():
    import copy

    from app.core import slot_plans

    plans = copy.deepcopy(slot_plans._load())
    slot_plans.validate_slot_plans(plans, check_catalog=False)
    first = next(slot for plan in plans["plans"].values() for slot in plan["slots"] if slot["order"] == 1)
    first["order"] = True                       # True == 1, so the orders still run 1, 2, 3...
    with pytest.raises(slot_plans.SlotPlanValidationError, match="order must be int"):
        slot_plans.validate_slot_plans(plans, check_catalog=False)


def test_a_page_quality_score_cap_of_true_is_refused():
    import copy

    from app.core import grading_rules_loader

    rules = copy.deepcopy(grading_rules_loader.load_grading_rules())
    grading_rules_loader._validate_rules(rules)
    first = next(iter(rules["page_quality"]))
    rules["page_quality"][first]["score_cap"] = True
    with pytest.raises(ValueError, match="score_cap must be a number"):
        grading_rules_loader._validate_rules(rules)


def test_a_band_shift_of_true_is_refused(tmp_path, monkeypatch):
    from app.core import severity_attributes

    def load(band_shift):
        path = tmp_path / f"schema_{band_shift}.json"
        path.write_text(json.dumps({"schema_version": 1, "families": {"crease_bend": [
            {"name": "color_break", "band_shift": band_shift, "question": "Does it break color?"}]}}))
        monkeypatch.setattr(severity_attributes, "_SCHEMA_PATH", str(path))
        severity_attributes.load_attribute_schema.cache_clear()
        return severity_attributes.load_attribute_schema()

    try:
        assert load(1)["crease_bend"][0]["band_shift"] == 1
        with pytest.raises(ValueError, match="band_shift must be an int"):
            load(True)
    finally:
        severity_attributes.load_attribute_schema.cache_clear()


@pytest.mark.parametrize("field, value, error", [
    ("year", True, "Invalid year"),
    ("raw_grade", True, "Invalid grade"),
    ("raw_grade", math.nan, "Invalid grade"),
])
def test_a_csv_row_with_a_boolean_year_or_grade_is_refused(field, value, error):
    from app.services.csv_import_service import CSVImportService

    service = CSVImportService.__new__(CSVImportService)   # the check needs no GCD or collection service
    assert service._validate_item({"title": "X-Men", "year": 1981, "raw_grade": 9.4}) == []
    errors = service._validate_item({"title": "X-Men", field: value})
    assert any(e.startswith(error) for e in errors), errors


def test_a_boolean_severity_is_read_as_unknown_not_as_one():
    from app.core.condition_deltas import normalize_severity_input
    from app.core.condition_grading import severity_to_rust_band

    assert normalize_severity_input(7) == 7.0
    assert normalize_severity_input(True) == normalize_severity_input("nonsense") == 5.0
    assert severity_to_rust_band(1) == "light"
    assert severity_to_rust_band(True) == severity_to_rust_band("nonsense") == "moderate"


def test_a_boolean_is_not_a_legacy_class_id():
    from app.core.taxonomy import Taxonomy, TaxonomyError

    Taxonomy.from_legacy(1)
    with pytest.raises(TaxonomyError):
        Taxonomy.from_legacy(True)
