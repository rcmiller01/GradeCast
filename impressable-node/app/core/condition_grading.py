"""
Condition-based Grading - Computes grades from ConditionProfile.

v2 (cg_points_v1): the single canonical grading engine. All math is in
0-100 POINTS sourced from grading_rules.json; grades come exclusively from
the score_bands table via exactly one band lookup at result construction.
Per-defect attribution sums to total_deduction by construction, with cap
absorption emitted as explicit line items so displayed arithmetic always
reconciles.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .condition_profile import ConditionProfile
from app.core.type_guards import is_strict_number

# ---------------------------------------------------------------------------
# Rules access. All grading constants live in grading_rules.json. No grading
# numbers are defined in this module.
# ---------------------------------------------------------------------------

_RULES_PATH = os.path.join(
    os.path.dirname(__file__), "..", "config", "grading_rules.json"
)
_rules_cache: Optional[Dict[str, Any]] = None


def _load_rules() -> Dict[str, Any]:
    global _rules_cache
    if _rules_cache is None:
        with open(_RULES_PATH, "r", encoding="utf-8") as fh:
            rules = json.load(fh)
        validate_grading_rules(rules)
        _rules_cache = dict(rules)
    return _rules_cache


def reload_rules() -> None:
    """Drop the cached rules (tests and tooling use this after edits)."""
    global _rules_cache
    _rules_cache = None


@dataclass(frozen=True)
class ScoreBand:
    min_score: float
    grade: str
    label: str


def score_bands() -> List[ScoreBand]:
    rules = _load_rules()
    return _bands_from_rules(rules)


def _bands_from_rules(rules: Dict[str, Any]) -> List[ScoreBand]:
    bands = [
        ScoreBand(float(b["min_score"]), str(b["grade"]), str(b["label"]))
        for b in rules["score_bands"]
    ]
    return sorted(bands, key=lambda b: -b.min_score)


def _grade_for_score_from_bands(
    bands: List[ScoreBand], score: float
) -> Tuple[str, str]:
    for band in bands:
        if score >= band.min_score:
            return band.grade, band.label
    lowest = bands[-1]
    return lowest.grade, lowest.label


def score_to_grade(score: float) -> Tuple[str, str]:
    """Map a 0-100 score to (grade_str, label). Exactly one lookup."""
    return _grade_for_score_from_bands(score_bands(), score)


# Backward-compatibility shim. premium_pipeline.py imports round_to_valid_grade;
# the ladder now comes from score_bands, so the shim routes through it. The
# rung set is DERIVED from the config table — no second hardcoded ladder.
def _legacy_rungs() -> List[float]:
    return sorted({float(b.grade) for b in score_bands()}, reverse=True)


def round_to_valid_grade(grade: float) -> float:
    """Legacy shim: snap a grade value to the nearest configured rung.

    Kept only because premium_pipeline imports it. New code must use
    score_to_grade / score_bands instead.
    """
    grade = max(0.5, min(10.0, grade))
    return min(_legacy_rungs(), key=lambda x: abs(x - grade))


# ---------------------------------------------------------------------------
# Validation (WO step 18)
# ---------------------------------------------------------------------------

def validate_grading_rules(rules: Dict[str, Any]) -> None:
    bands = rules.get("score_bands") or []
    if not bands:
        raise ValueError("grading_rules: score_bands must be non-empty")
    scores = [float(b["min_score"]) for b in bands]
    # Coverage + monotonicity: sorted ascending must start at 0 and strictly increase.
    ordered = sorted(scores)
    if ordered[0] != 0.0:
        raise ValueError("grading_rules: score_bands must include min_score 0.0")
    for prev, curr in zip(ordered, ordered[1:]):
        if curr <= prev:
            raise ValueError("grading_rules: score_bands min_score values must be unique")
    grades_in_order = []
    for b in sorted(bands, key=lambda x: float(x["min_score"])):
        g = float(b["grade"])
        if not (0.5 <= g <= 10.0):
            raise ValueError(f"grading_rules: grade {b['grade']} outside 0.5-10.0")
        grades_in_order.append(g)
    # Higher score must never map to a lower grade (monotonic ladder).
    for lo, hi in zip(grades_in_order, grades_in_order[1:]):
        if hi < lo:
            raise ValueError(
                "grading_rules: score_bands grades must be non-decreasing "
                "as min_score rises"
            )
    if max(ordered) > 100.0:
        raise ValueError("grading_rules: min_score values must be <= 100")
    if max(ordered) < 100.0:
        raise ValueError(
            "grading_rules: score_bands must include a top band at "
            "min_score=100 (scores of 100 must resolve)"
        )

    agg = rules.get("aggregation") or {}
    base = float(agg.get("base_score", 100.0))
    if not (0.0 < base <= 100.0):
        raise ValueError("grading_rules: base_score must be in (0, 100]")
    for defect_id, entry in (rules.get("defects") or {}).items():
        for band in entry.get("severity_bands") or []:
            d = float(band.get("base_deduction", 0.0))
            if not (0.0 <= d <= 100.0):
                raise ValueError(
                    f"grading_rules: {defect_id} band '{band.get('id')}' "
                    f"base_deduction {d} outside [0, 100]"
                )
        for sev, cap in (entry.get("score_caps") or {}).items():
            if not (0.0 <= float(cap) <= 100.0):
                raise ValueError(
                    f"grading_rules: {defect_id} score_caps.{sev} = {cap} "
                    f"outside [0, 100]"
                )
    # Page-quality caps must be scores in [0, 100] mapping into the table.
    bands_sorted = _bands_from_rules(rules)
    table_grades = {str(b.grade) for b in bands_sorted}
    for pq, details in (rules.get("page_quality") or {}).items():
        cap = float(details.get("score_cap", 100.0))
        if not (0.0 <= cap <= 100.0):
            raise ValueError(
                f"grading_rules: page_quality.{pq} score_cap {cap} outside [0, 100]"
            )
        grade_str, _ = _grade_for_score_from_bands(bands_sorted, cap)
        if grade_str not in table_grades:
            raise ValueError(
                f"grading_rules: page_quality.{pq} score_cap maps to grade "
                f"{grade_str} absent from score_bands"
            )
    # Condition caps: dimension thresholds and score caps in [0, 100].
    for cond in agg.get("condition_caps") or []:
        cap = float(cond.get("score_cap", 100.0))
        if not (0.0 <= cap <= 100.0):
            raise ValueError(
                f"grading_rules: condition_caps '{cond.get('tag')}' score_cap "
                f"{cap} outside [0, 100]"
            )


def attach_merge_notes(profile, evidences) -> None:
    """Stamp each combined box's merge count and policy onto its contribution details
    (map_detections drops custom attributes), so the per-defect grade lines say which
    priced boxes are merged. ``evidences`` are DefectEvidence-like objects carrying
    ``id``, ``merged_member_ids`` and ``merge_policy``."""
    notes = {
        str(ev.id): (len(ev.merged_member_ids), getattr(ev, "merge_policy", None))
        for ev in evidences or []
        if getattr(ev, "merged_member_ids", None)
    }
    if not notes:
        return
    dims = [
        profile.surface_integrity,
        profile.edge_integrity,
        profile.corner_integrity,
        profile.structural_integrity,
        profile.surface_contamination,
        profile.manufacturing_anomalies,
    ] + list(profile.derived.values())
    for dim in dims:
        for detail in dim.contribution_details:
            note = notes.get(str(detail.get("detection_id", "")))
            if note:
                detail["merged_members"], detail["merge_policy"] = note


# ---------------------------------------------------------------------------
# Result model
# ---------------------------------------------------------------------------

@dataclass
class DefectAttributionLine:
    detection_id: str
    defect_type: str  # rules key used for pricing
    severity_band: Optional[str]
    points: float
    source_class: Optional[str] = None  # original taxonomy class, for audit
    # Combined box (owner ask 2026-10-19): how many same-family members it absorbed, and
    # under which merge policy, so grading can tell a merged box from a single one.
    merged_members: int = 0
    merge_policy: Optional[str] = None


@dataclass
class CapAbsorptionLine:
    category: str
    absorbed_points: float


@dataclass
class GradeResult:
    """Result of condition-based grading (score-space, attributed)."""

    current_grade: float  # 0.5 - 10.0
    current_grade_str: str  # "9.4"
    current_grade_label: str  # "Near Mint"
    current_score: float  # 0-100 continuous

    potential_grade: float
    potential_grade_str: str
    potential_grade_label: str
    potential_score: float

    # Breakdown
    deduction_breakdown: Dict[str, float]  # By dimension/category
    total_deduction: float  # in points (net of cap absorption; drives score)
    gross_deduction: float = 0.0  # pre-cap sum of full-price lines + penalties

    # Per-defect attribution (mobile Audit contract): lines + cap absorption
    per_defect_attribution: List[DefectAttributionLine] = field(default_factory=list)
    cap_absorptions: List[CapAbsorptionLine] = field(default_factory=list)

    # Dimension scores (0.0-1.0, lower is better)
    dimension_scores: Dict[str, float] = field(default_factory=dict)

    # Caps applied (tags)
    caps_applied: List[str] = field(default_factory=list)

    # Explanation
    notes: List[str] = field(default_factory=list)

    # Count-penalty risk tags (e.g. high_defect_count)
    risk_tags: List[str] = field(default_factory=list)

    # Confidence
    confidence_score: float = 1.0  # 0.0 - 1.0
    grade_range: Tuple[float, float] = field(
        default_factory=lambda: (0.0, 10.0)
    )  # (min, max) as grade floats

    # Metadata
    grading_method: str = "condition_profile_cg_points_v1"
    profile_version: str = "1.0.0"

    def to_dict(self) -> Dict[str, Any]:
        min_g, max_g = self.grade_range
        confidence_pct = int(self.confidence_score * 100)
        confidence_display = f"{min_g:.1f}-{max_g:.1f} ({confidence_pct}% confidence)"

        return {
            "current_grade": self.current_grade,
            "current_grade_str": self.current_grade_str,
            "current_grade_label": self.current_grade_label,
            "current_score": round(self.current_score, 2),
            "potential_grade": self.potential_grade,
            "potential_grade_str": self.potential_grade_str,
            "potential_grade_label": self.potential_grade_label,
            "potential_score": round(self.potential_score, 2),
            "confidence_score": round(self.confidence_score, 2),
            "confidence_display": confidence_display,
            "grade_range": self.grade_range,
            "dimension_scores": self.dimension_scores,
            "deduction_breakdown": self.deduction_breakdown,
            "total_deduction": round(self.total_deduction, 2),
            "gross_deduction": round(self.gross_deduction, 2),
            "per_defect_attribution": [
                {
                    "detection_id": line.detection_id,
                    "defect_type": line.defect_type,
                    "source_class": line.source_class,
                    "severity_band": line.severity_band,
                    "points": line.points,
                    **(
                        {"merged_members": line.merged_members, "merge_policy": line.merge_policy}
                        if line.merged_members else {}
                    ),
                }
                for line in self.per_defect_attribution
            ],
            "cap_absorptions": [
                {
                    "category": line.category,
                    "absorbed_points": line.absorbed_points,
                }
                for line in self.cap_absorptions
            ],
            "caps_applied": self.caps_applied,
            "risk_tags": self.risk_tags,
            "notes": self.notes,
            "grading_method": self.grading_method,
            "profile_version": self.profile_version,
        }


# ---------------------------------------------------------------------------
# Core computation
# ---------------------------------------------------------------------------

def compute_grade_from_profile(
    profile: ConditionProfile,
    base_score: Optional[float] = None,
    dimension_weights: Optional[Dict[str, float]] = None,
    apply_caps: bool = True,
) -> GradeResult:
    """
    Compute a graded result from a ConditionProfile in 0-100 point space.

    Args:
        profile: The condition profile to grade
        base_score: Starting score override (default: aggregation.base_score)
        dimension_weights: Optional custom weights per dimension (points).
            Default: aggregation.dimension_weights from config.
        apply_caps: Whether to apply hard score caps for severe conditions

    Returns:
        GradeResult with score, grade, and reconciling attribution.
    """
    rules = _load_rules()
    agg = rules["aggregation"]
    if base_score is None:
        base_score = float(agg["base_score"])
    if dimension_weights is None:
        dimension_weights = dict(agg.get("dimension_weights", {}))

    deductions: Dict[str, float] = {}
    notes: List[str] = []
    risk_tags: List[str] = []
    caps_applied: List[str] = []
    attributions: List[DefectAttributionLine] = []
    absorptions: List[CapAbsorptionLine] = []
    charged_detections: set = set()  # band-priced detection ids, charged once

    core_dimensions = [
        ("surface_integrity", profile.surface_integrity),
        ("edge_integrity", profile.edge_integrity),
        ("corner_integrity", profile.corner_integrity),
        ("structural_integrity", profile.structural_integrity),
        ("surface_contamination", profile.surface_contamination),
        ("manufacturing_anomalies", profile.manufacturing_anomalies),
    ]

    all_dimensions = core_dimensions + [
        (f"derived.{name}", dim) for name, dim in profile.derived.items()
    ]

    # 1. Point contributions per dimension, with per-defect attribution lines.
    # A dimension's contribution_details carry weight*severity products; each
    # detail becomes one attribution line scaled into points by the dimension
    # weight. Details lacking a resolved band fall back to the mildest band of
    # their defect type WITH an explicit note (silent fallback prohibited).
    for dim_name, dimension in all_dimensions:
        weight = float(dimension_weights.get(dim_name, 0.0))
        if weight == 0.0 and not dimension.contribution_details:
            continue

        dim_points = 0.0
        if dimension.score > 0 and not dimension.contribution_details:
            # Hand-set dimension score with no per-detection evidence:
            # synthesize ONE attribution line so the breakdown is non-empty
            # and reconciliation still holds.
            synth_points = min(dimension.score * weight, base_score * 0.5)
            attributions.append(
                DefectAttributionLine(
                    detection_id="dimension",
                    defect_type=f"dimension:{dim_name}",
                    severity_band=None,
                    points=round(synth_points, 4),
                )
            )
            dim_points += synth_points
        for detail in dimension.contribution_details:
            class_type = str(detail.get("defect_type", "unknown"))
            # Resolve taxonomy class -> rules key ONCE; all lookups below
            # (band price, category cap, pressability) use the rules entry.
            band_id, defect_type = resolve_band_for_class(
                rules,
                class_type,
                detail.get("severity_band"),
                notes,
                str(detail.get("detection_id", "?")),
            )
            view_mult = float(detail.get("view_multiplier", 1.0))
            if band_id is not None:
                # Priced severity: a resolved band costs its configured
                # base_deduction (x view multiplier), NOT a severity product.
                band_price = _band_base_deduction(rules, defect_type, band_id)
                points = min(band_price * view_mult, base_score * 0.5)
            elif defect_type in rules.get("defects", {}):
                # Type known but carries no severity_bands: contribution-based
                # pricing, LOUDLY noted (silent fallback prohibited).
                raw_points = float(detail.get("contribution", 0.0)) * weight
                points = min(raw_points, base_score * 0.5)
                notes.append(
                    f"'{defect_type}' has no severity_bands in rules "
                    f"(detection {detail.get('detection_id', '?')}); "
                    f"priced from evidence contribution ({points:.2f} pts)."
                )
            else:
                # Detection class absent from rules entirely: contribution-
                # based pricing, LOUDLY noted.
                raw_points = float(detail.get("contribution", 0.0)) * weight
                points = min(raw_points, base_score * 0.5)
                notes.append(
                    f"'{class_type}' is not a rules defect key "
                    f"(detection {detail.get('detection_id', '?')}); "
                    f"priced from evidence contribution ({points:.2f} pts)."
                )
            # ONE physical defect maps to MULTIPLE dimensions: charge it once
            # on the FIRST dimension only (band-priced AND contribution-priced
            # alike); later dimensions record zero-point cross-reference lines.
            det_key = str(detail.get("detection_id") or "")
            if det_key and det_key in charged_detections:
                points = 0.0
            elif det_key:
                charged_detections.add(det_key)
            attributions.append(
                DefectAttributionLine(
                    detection_id=str(detail.get("detection_id", "unknown")),
                    defect_type=defect_type,
                    severity_band=band_id,
                    points=round(points, 4),
                    source_class=class_type if class_type != defect_type else None,
                    merged_members=int(detail.get("merged_members") or 0),
                    merge_policy=detail.get("merge_policy"),
                )
            )
            dim_points += points

        if dim_points <= 0:
            continue

        deductions[dim_name] = dim_points
        if dim_points > 5.0:
            notes.append(
                f"{dim_name.replace('derived.', '').replace('_', ' ').title()}: "
                f"{len(dimension.evidence_ids)} issue(s) detected "
                f"(-{dim_points:.1f} pts)"
            )

    # 2. Category capping on attribution lines (absorption made visible).
    # Absorption is DISCLOSURE, not deduction: lines scale down to the cap and
    # the absorbed remainder is reported separately. total_deduction uses the
    # CAPPED line sum only.
    # Category lookup goes through rules_defect_key so taxonomy classes
    # (spine_stress etc.) cap under their mapped family's category.
    category_of = {
        defect_id: str(entry.get("category", "surface"))
        for defect_id, entry in (rules.get("defects") or {}).items()
    }

    def _category_for(defect_type: str) -> str:
        mapped = category_of.get(
            rules_defect_key(defect_type) or defect_type, "uncategorized"
        )
        return mapped

    category_caps = agg.get("category_caps", {})
    cat_totals: Dict[str, float] = {}
    for line in attributions:
        cat = _category_for(line.defect_type)
        cat_totals[cat] = cat_totals.get(cat, 0.0) + line.points
    for cat, total in cat_totals.items():
        cap = category_caps.get(cat)
        if cap is None:
            continue
        if total > float(cap):
            absorbed = total - float(cap)
            scale = float(cap) / total
            for line in attributions:
                if _category_for(line.defect_type) == cat:
                    line.points = round(line.points * scale, 4)
            # Rounding each line to 4dp can nudge the scaled total a hair
            # above the cap; absorb the residue into the largest line.
            drift = sum(
                line.points
                for line in attributions
                if _category_for(line.defect_type) == cat
            ) - float(cap)
            if abs(drift) > 0:
                biggest = max(
                    (
                        line
                        for line in attributions
                        if _category_for(line.defect_type) == cat
                    ),
                    key=lambda l: l.points,
                )
                biggest.points = round(biggest.points - drift, 4)
            absorptions.append(
                CapAbsorptionLine(category=cat, absorbed_points=round(absorbed, 4))
            )
            notes.append(f"Capped {cat} deduction at {cap} pts")

    # 2b. Deduction identities (both audit contracts hold simultaneously):
    #   net  = sum(capped attribution lines) + penalties   -> drives the score
    #   gross = net + sum(cap_absorptions)                 -> full-price story
    # Displayed arithmetic reconciles EITHER way: lines + penalties == net,
    # and lines + penalties + absorptions == gross. The score always uses net.
    total_deduction = sum(line.points for line in attributions)
    gross_deduction = total_deduction + sum(
        a.absorbed_points for a in absorptions
    )

    # 3. Count penalties (config-driven, in points).
    penalty_total, penalty_notes, penalty_tags = _apply_count_penalties(
        profile, rules
    )
    if penalty_total > 0:
        total_deduction += penalty_total
        gross_deduction += penalty_total
        deductions["count_penalties"] = penalty_total
        notes.extend(penalty_notes)
        risk_tags.extend(penalty_tags)

    # 4. Score + condition score-caps.
    raw_score = max(float(agg.get("min_score", 0.0)), base_score - total_deduction)
    binding_cap_floor = None
    if apply_caps:
        for cond in agg.get("condition_caps", []):
            dim = profile.get_dimension(cond["dimension"])
            if dim.score > float(cond["threshold"]):
                cap_score = float(cond["score_cap"])
                raw_score = min(raw_score, cap_score)
                # The same irreversible condition bounds recovery even when
                # other deductions already put current score below its cap.
                binding_cap_floor = min(
                    binding_cap_floor if binding_cap_floor is not None
                    else cap_score,
                    cap_score,
                )
                tag = cond["tag"]
                if tag not in caps_applied:
                    caps_applied.append(tag)

    # 4b. binding_cap_floor (set in step 4) bounds pressing recovery below:
    # every applicable condition cap also bounds potential, because
    # structural damage / restoration / contamination cannot be pressed away.

    # 5. Potential score: pressable defects restore their contributed points.
    # A book with NO defects is already at its potential; only apply the
    # pressable ceiling when there is something to recover from.
    recovery_cfg = agg.get("pressable_recovery", {})
    damping = float(recovery_cfg.get("damping", 1.0))
    pressable_max = float(recovery_cfg.get("max_score", 97.9))
    if total_deduction <= 0:
        potential_score = raw_score
    else:
        pressable_points = sum(
            line.points
            for line in attributions
            if _is_pressable(
                rules, rules_defect_key(line.defect_type) or line.defect_type
            )
        ) * damping
        # The recovery ceiling limits improvement; it must not lower an
        # already higher current score.
        potential_score = max(
            raw_score, min(raw_score + pressable_points, pressable_max)
        )
        # Every applicable condition cap bounds potential too: the
        # capped condition (structural damage, restoration, contamination)
        # cannot be pressed away.
        if binding_cap_floor is not None:
            potential_score = min(potential_score, binding_cap_floor)

    # 6. THE single band lookup for display/storage.
    current_grade_str, current_label = score_to_grade(raw_score)
    current_grade = float(current_grade_str)
    potential_grade_str, potential_label = score_to_grade(potential_score)
    potential_grade = float(potential_grade_str)

    if caps_applied:
        notes.append(f"Grade capped due to: {', '.join(caps_applied)}")

    # 7. Confidence from evidence detail confidences (unchanged semantics).
    confidence_score = _compute_confidence(all_dimensions)

    # 8. Grade range: same uncertainty window, mapped through the same table.
    uncertainty_delta = (1.0 - confidence_score) * 20.0  # in points now
    min_raw = max(0.0, raw_score - uncertainty_delta)
    max_raw = min(base_score, raw_score + uncertainty_delta)
    min_grade_str, _ = score_to_grade(min_raw)
    max_grade_str, _ = score_to_grade(max_raw)
    min_grade, max_grade = float(min_grade_str), float(max_grade_str)
    if min_grade > current_grade:
        min_grade = current_grade
    if max_grade < current_grade:
        max_grade = current_grade

    dimension_scores = {}
    for dim_name, dim in all_dimensions:
        dimension_scores[dim_name] = dim.score

    return GradeResult(
        current_grade=current_grade,
        current_grade_str=current_grade_str,
        current_grade_label=current_label,
        current_score=raw_score,
        potential_grade=potential_grade,
        potential_grade_str=potential_grade_str,
        potential_grade_label=potential_label,
        potential_score=potential_score,
        deduction_breakdown=deductions,
        total_deduction=total_deduction,
        gross_deduction=gross_deduction,
        per_defect_attribution=attributions,
        cap_absorptions=absorptions,
        dimension_scores=dimension_scores,
        caps_applied=caps_applied,
        notes=notes,
        risk_tags=risk_tags,
        confidence_score=confidence_score,
        grade_range=(min_grade, max_grade),
        grading_method="condition_profile_cg_points_v1",
        profile_version=profile.profile_version,
    )


def _band_base_deduction(
    rules: Dict[str, Any], defect_type: str, band_id: str
) -> float:
    """Configured base_deduction for a defect's severity band (points)."""
    entry = (rules.get("defects") or {}).get(defect_type)
    for band in (entry or {}).get("severity_bands") or []:
        if str(band.get("id")) == band_id:
            return float(band.get("base_deduction", 0.0))
    return 0.0


def rules_defect_key(defect_type: str) -> Optional[str]:
    """Map a detection class name (taxonomy or rules key) to its rules key.

    Taxonomy classes (spine_stress, tear_chip, ...) differ from the rules
    defect keys they price through (spine_tick, cover_tear, ...). The mapping
    lives in extent_severity.RULES_DEFECT_FOR_CLASS; identity when already a
    rules key. Returns None only for classes unknown to both.
    """
    from .extent_severity import RULES_DEFECT_FOR_CLASS

    if defect_type in _rules_defect_keys_cache():
        return defect_type
    return RULES_DEFECT_FOR_CLASS.get(defect_type)


_rules_keys_cache: Optional[set] = None


def _rules_defect_keys_cache() -> set:
    global _rules_keys_cache
    if _rules_keys_cache is None:
        _rules_keys_cache = set((_load_rules().get("defects") or {}).keys())
    return _rules_keys_cache


def resolve_band_for_class(
    rules: Dict[str, Any],
    class_name: str,
    stated_band: Optional[str],
    notes: List[str],
    detection_id: str = "?",
) -> tuple[Optional[str], str]:
    """Resolve (band_id, rules_defect_type) for a detection class.

    Handles the taxonomy-class/rules-key disconnect: validates a stated band
    against the MAPPED rules entry, falling back to its mildest band loudly.
    """
    rules_type = rules_defect_key(class_name)
    if rules_type is None:
        return None, class_name
    bands = (
        (rules.get("defects") or {}).get(rules_type) or {}
    ).get("severity_bands") or []
    if not bands:
        return None, rules_type
    if stated_band and any(b.get("id") == stated_band for b in bands):
        # Band was resolved against the mapped family's bands; accept it.
        return str(stated_band), rules_type
    mildest = str(bands[0].get("id"))
    notes.append(
        f"No resolved severity for '{class_name}' "
        f"(detection {detection_id}); "
        f"fell back to mildest band '{mildest}' of '{rules_type}'."
    )
    return mildest, rules_type


def _resolve_severity_band(
    rules: Dict[str, Any],
    defect_type: str,
    detail: Dict[str, Any],
    notes: List[str],
) -> Optional[str]:
    """Resolve a severity band id from evidence detail, loudly on failure."""
    band_id, _rules_type = resolve_band_for_class(
        rules,
        defect_type,
        detail.get("severity_band"),
        notes,
        str(detail.get("detection_id", "?")),
    )
    return band_id


def _is_pressable(rules: Dict[str, Any], defect_type: str) -> bool:
    entry = (rules.get("defects") or {}).get(defect_type, {})
    return entry.get("pressable") in (True, "always")


def apply_score_cap(
    result: "GradeResult", cap_score: float, tag: str, caps_applied: List[str]
) -> None:
    """Cap current and recoverable scores independently using the same ladder.

    Other deductions can already lower current below a cap while pressing
    recovery would cross it. The cap still applies to that potential score.
    """
    changed = False
    for prefix in ("current", "potential"):
        if getattr(result, f"{prefix}_score") > cap_score:
            grade_str, label = score_to_grade(cap_score)
            setattr(result, f"{prefix}_score", cap_score)
            setattr(result, f"{prefix}_grade_str", grade_str)
            setattr(result, f"{prefix}_grade_label", label)
            setattr(result, f"{prefix}_grade", float(grade_str))
            changed = True
    if changed and tag not in caps_applied:
        caps_applied.append(tag)


def apply_staple_rust_cap(
    result: "GradeResult",
    rust_severities: List[str],
    rules: Dict[str, Any],
    caps_applied: List[str],
) -> None:
    """Staple-rust score caps, shared by workspace and premium paths.

    rust_severities: one of light/moderate/heavy per staple_rust defect.
    Mutates result in place; appends 'staple_rust' to caps_applied if binding.
    """
    caps_cfg = (rules.get("defects", {}).get("staple_rust") or {}).get(
        "score_caps"
    ) or {}
    if not caps_cfg or not rust_severities:
        return
    min_cap = min(float(caps_cfg.get(s, 100.0)) for s in rust_severities)
    apply_score_cap(result, min_cap, "staple_rust", caps_applied)


def severity_to_rust_band(severity_value) -> str:
    """Map a severity source to a staple_rust cap band.

    Accepts: a DefectEvidence (uses gemma_severity, else its .severity enum),
    a SeverityLevel enum (str-mixin; str() gives 'SeverityLevel.SEVERE'),
    a plain string ('severe'), or a gemma float.
    """
    # Whole-evidence object
    gemma = getattr(severity_value, "gemma_severity", None)
    inner_sev = getattr(severity_value, "severity", None)
    if gemma is not None or inner_sev is not None and not isinstance(
        severity_value, str
    ):
        if gemma is not None:
            return "heavy" if gemma > 6.5 else (
                "moderate" if gemma > 3.5 else "light"
            )
        severity_value = inner_sev
    # Bare float (gemma scale)
    if is_strict_number(severity_value):
        return "heavy" if severity_value > 6.5 else (
            "moderate" if severity_value > 3.5 else "light"
        )
    # Enum (str-mixin like 'SeverityLevel.SEVERE') or plain string
    text = str(severity_value).lower()
    if "." in text:
        text = text.rsplit(".", 1)[-1]
    return {
        "negligible": "light",
        "minor": "light",
        "moderate": "moderate",
        "major": "heavy",
        "severe": "heavy",
    }.get(text, "moderate")


# Taxonomy class names that price through staple_rust's score_caps.
STAPLE_RUST_CLASSES = {"staple_rust", "staple_issue"}


def _compute_confidence(all_dimensions) -> float:
    total_detection_weight = 0.0
    weighted_confidence_sum = 0.0
    for _, dimension in all_dimensions:
        for detail in dimension.contribution_details:
            det_weight = float(detail.get("weight", 1.0)) * float(
                detail.get("severity", 0.5)
            )
            det_conf = float(detail.get("confidence", 1.0))
            weighted_confidence_sum += det_conf * det_weight
            total_detection_weight += det_weight
    if total_detection_weight > 0:
        return weighted_confidence_sum / total_detection_weight
    return 1.0


def _apply_count_penalties(profile: ConditionProfile, rules: Dict[str, Any]):
    config = (rules.get("aggregation") or {}).get("count_penalties")
    if not config:
        return 0.0, [], []

    penalties = 0.0
    notes: list[str] = []
    tags: list[str] = []

    # One physical defect maps to MULTIPLE dimensions; count UNIQUE detection
    # ids so a corner_crease mapped to two dimensions counts once.
    all_dims = [
        profile.surface_integrity,
        profile.edge_integrity,
        profile.corner_integrity,
        profile.structural_integrity,
        profile.surface_contamination,
        profile.manufacturing_anomalies,
    ] + list(profile.derived.values())

    unique_detections: dict[str, str] = {}  # detection_id -> defect_type
    for dim in all_dims:
        for detail in dim.contribution_details:
            det_id = str(detail.get("detection_id") or "")
            if not det_id or det_id == "unknown":
                # Synthetic per-dimension lines and id-less details get a
                # UNIQUE synthetic id so they never collide in the count.
                det_id = f"__synthetic_{len(unique_detections)}_{id(detail)}"
            if det_id not in unique_detections:
                unique_detections[det_id] = str(
                    detail.get("defect_type", "unknown")
                )
    total_count = len(unique_detections)
    pressable_count = sum(
        1
        for dtype in unique_detections.values()
        if _is_pressable(rules, dtype)
    )
    non_pressable_count = total_count - pressable_count
    ratio = (
        non_pressable_count / (pressable_count + non_pressable_count)
        if (pressable_count + non_pressable_count)
        else 0.0
    )

    for rule in sorted(
        config.get("total", []), key=lambda item: item.get("threshold", 0), reverse=True
    ):
        threshold = rule.get("threshold")
        if threshold is None:
            continue
        if total_count >= int(threshold):
            deduction = float(rule.get("deduction", 0.0))
            if deduction:
                penalties += deduction
                tag = rule.get("tag") or f"total_gte_{threshold}"
                tags.append(tag)
                notes.append(f"Count penalty ({tag}): -{deduction:.1f} pts")
            break

    for rule in sorted(
        config.get("non_pressable_ratio", []),
        key=lambda item: item.get("threshold", 0.0),
        reverse=True,
    ):
        threshold = float(rule.get("threshold", 0.0))
        min_count = int(rule.get("min_count", 0))
        if total_count < max(1, min_count):
            # Ratio is statistically meaningless below min_count samples.
            continue
        if ratio >= threshold:
            deduction = float(rule.get("deduction", 0.0))
            if deduction:
                penalties += deduction
                tag = rule.get("tag") or f"non_pressable_ratio_{threshold}"
                tags.append(tag)
                notes.append(f"Pressability penalty ({tag}): -{deduction:.1f} pts")
            break

    return penalties, notes, tags


def explain_grade(
    profile: ConditionProfile, result: GradeResult, top_n: int = 5
) -> Dict[str, Any]:
    """
    Generate a human-readable grade explanation.
    Returns a dict suitable for API responses.
    """
    explanation = {
        "score": round(result.current_score, 1),
        "grade": result.current_grade_str,
        "label": result.current_grade_label,
        "potential_grade": (
            result.potential_grade_str
            if result.potential_grade > result.current_grade
            else None
        ),
        "summary": [],
        "dimension_breakdown": [],
        "top_issues": [],
    }

    if result.current_grade >= 9.0:
        explanation["summary"].append("Excellent condition with minimal wear")
    elif result.current_grade >= 7.0:
        explanation["summary"].append("Good condition with noticeable wear")
    elif result.current_grade >= 5.0:
        explanation["summary"].append("Fair condition with significant wear")
    else:
        explanation["summary"].append("Poor condition with major issues")

    if result.caps_applied:
        explanation["summary"].append(
            f"Grade limited by: {', '.join(result.caps_applied)}"
        )

    for dim_name, deduction in sorted(
        result.deduction_breakdown.items(), key=lambda x: -x[1]
    ):
        if deduction > 1.0:
            display_name = dim_name.replace("derived.", "").replace("_", " ").title()
            explanation["dimension_breakdown"].append(
                {
                    "dimension": display_name,
                    "points": round(deduction, 2),
                    "severity": (
                        "high"
                        if deduction > 15
                        else "moderate" if deduction > 5 else "low"
                    ),
                }
            )

    explanation["top_issues"] = result.notes[:top_n]

    return explanation
