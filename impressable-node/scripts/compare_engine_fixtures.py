"""Side-by-side report: v1 baseline vs v2 score-space engine on fixed fixtures.

Reads tests/fixtures_v1_baseline.json (captured pre-change) and runs the same
profiles through the current engine. Report-only: exits 0 regardless; grade
shifts are EXPECTED and approved per wo20260821A.
"""
import json
import sys

sys.path.insert(0, ".")

from app.core.condition_grading import compute_grade_from_profile
from app.core.condition_profile import ConditionDimension, ConditionProfile


def build_profile(spec):
    p = ConditionProfile()
    for dim, score in spec.items():
        if dim.startswith("derived."):
            p.derived[dim[8:]] = ConditionDimension(score=score)
        else:
            getattr(p, dim).score = score
    return p


FIXTURES = {
    "clean": {},
    "minor_corner_edge": {"corner_integrity": 0.2, "edge_integrity": 0.1},
    "moderate_wear": {
        "corner_integrity": 0.35,
        "edge_integrity": 0.3,
        "surface_integrity": 0.25,
    },
    "spine_heavy": {"derived.spine_integrity": 0.55, "edge_integrity": 0.2},
    "structural_severe": {"structural_integrity": 0.8, "surface_integrity": 0.5},
    "structural_moderate": {"structural_integrity": 0.5},
    "restoration_case": {
        "manufacturing_anomalies": 0.6,
        "surface_integrity": 0.3,
    },
    "contamination_severe": {
        "surface_contamination": 0.85,
        "surface_integrity": 0.2,
    },
    "heavy_all_over": {
        "surface_integrity": 0.7,
        "edge_integrity": 0.6,
        "corner_integrity": 0.6,
        "structural_integrity": 0.45,
        "surface_contamination": 0.4,
        "derived.spine_integrity": 0.65,
        "derived.staple_condition": 0.5,
    },
}

with open("tests/fixtures_v1_baseline.json") as fh:
    baseline = json.load(fh)

rows = []
for name, spec in FIXTURES.items():
    old = baseline[name]
    res = compute_grade_from_profile(build_profile(spec))
    rows.append(
        {
            "fixture": name,
            "v1_grade": old["current_grade"],
            "v2_grade": res.current_grade,
            "v2_score": round(res.current_score, 2),
            "shift": round(res.current_grade - old["current_grade"], 2),
            "v1_caps": old["caps_applied"],
            "v2_caps": res.caps_applied,
            "attribution_lines": len(res.per_defect_attribution),
            "reconciles": abs(
                sum(l.points for l in res.per_defect_attribution)
                + sum(a.absorbed_points for a in res.cap_absorptions)
                + (
                    res.deduction_breakdown.get("count_penalties", 0.0)
                    if isinstance(res.deduction_breakdown, dict)
                    else 0.0
                )
                - res.total_deduction
            )
            < 0.05
            if res.per_defect_attribution or res.total_deduction == 0
            else None,
        }
    )

print(f"{'fixture':<24} {'v1':>5} {'v2':>5} {'shift':>6} {'score':>7} caps")
for r in rows:
    caps = ",".join(r["v2_caps"]) or "-"
    print(
        f"{r['fixture']:<24} {r['v1_grade']:>5} {r['v2_grade']:>5} "
        f"{r['shift']:>+6} {r['v2_score']:>7} {caps}"
    )

with open("tests/fixtures_v1_vs_v2_report.json", "w") as fh:
    json.dump(rows, fh, indent=2)
print("\nFull report: tests/fixtures_v1_vs_v2_report.json")
