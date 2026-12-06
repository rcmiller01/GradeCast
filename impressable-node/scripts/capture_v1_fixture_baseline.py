"""Capture pre-change (v1 engine) grades on fixed fixture profiles.

Run BEFORE swapping engines; output frozen to fixtures_v1_baseline.json.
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
    "minor_corner_edge": {
        "corner_integrity": 0.2,
        "edge_integrity": 0.1,
    },
    "moderate_wear": {
        "corner_integrity": 0.35,
        "edge_integrity": 0.3,
        "surface_integrity": 0.25,
    },
    "spine_heavy": {
        "derived.spine_integrity": 0.55,
        "edge_integrity": 0.2,
    },
    "structural_severe": {
        "structural_integrity": 0.8,
        "surface_integrity": 0.5,
    },
    "structural_moderate": {
        "structural_integrity": 0.5,
    },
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

out = {}
for name, spec in FIXTURES.items():
    res = compute_grade_from_profile(build_profile(spec))
    out[name] = {
        "current_grade": res.current_grade,
        "potential_grade": res.potential_grade,
        "total_deduction": res.total_deduction,
        "caps_applied": res.caps_applied,
        "breakdown": res.deduction_breakdown,
    }

with open("tests/fixtures_v1_baseline.json", "w") as fh:
    json.dump(out, fh, indent=2)
print(json.dumps(out, indent=2))
