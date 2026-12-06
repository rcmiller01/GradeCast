"""
ROI Simulation Service.

Calculates the 'Expected Value' of a comic book based on its ConditionProfile.
Unlike static price guides, this models:
1. Probability of grade improvement via pressing/measurements (Pre-Screening).
2. Cost of restoration services.
3. Market risks (selling fees, shipping).

This transforms 'Grade' into 'Investment Thesis'.

Values come only from live pricing (via ``simulate_roi_with_pricing``). With no live
price the value is 0, shown as unknown. There is no price table by grade to fall back
on: it was unused and was removed (alpha plan M2.8).
"""

import logging
from dataclasses import dataclass
from typing import List, Optional, Tuple

from app.models.analysis import Defect

logger = logging.getLogger(__name__)


@dataclass
class PressingScenario:
    success_probability: float  # 0.0 - 1.0
    grade_delta: float
    cost: float
    description: str


@dataclass
class RoiSimulationResult:
    current_value: float
    potential_value_range: Tuple[float, float]
    recommendation: str  # "hold", "sell", "press", "grade"
    pressing_scenario: Optional[PressingScenario] = None
    confidence_score: float = 1.0
    pricing_source: str = "static"  # "static" | "live" | "mixed"


def _estimate_market_value(
    grade: float,
    comic_id: str = "unknown",
    live_fmv: Optional[float] = None,
) -> float:
    """
    Estimate value based on grade.

    If ``live_fmv`` is provided (from GoCollect/eBay/PriceCharting),
    it is used directly.  Otherwise returns 0 — we do not fabricate
    pricing from static curves in production.
    """
    if live_fmv is not None and live_fmv > 0:
        return live_fmv

    # No live data → return 0; frontend will show "Unknown"
    return 0.0


# ---------------------------------------------------------------------------
# Pressing potential assessment (canonical 16 YOLO classes)
# ---------------------------------------------------------------------------

# Defects that pressing can fix (mechanical / non-structural)
PRESSABLE_DEFECTS = {
    "spine_stress",   # Spine ticks/stress lines — pressing flattens
    "crease_bend",    # Non-color-breaking creases — pressing removes
    "corner_wear",    # Blunting without color break — pressing can reshape
    "water_damage",   # Warping/rippling/cockling — pressing can flatten
}

# Defects that KILL pressing potential (structural / permanent)
PRESSING_BREAKERS = {
    "tear_chip",          # Structural — cannot be pressed out
    "missing_piece",      # Material loss — irreversible
    "stain",              # Chemical — pressing doesn't remove
    "foxing",             # Oxidation spots — irreversible
    "writing_marking",    # Ink/stamps — permanent
    "tape",               # Adhesive damage — pressing worsens
    "spine_issue",        # Structural separation — pressing can't fix
    "staple_detached",    # Mechanical failure — pressing irrelevant
    "detached_cover",     # Structural — not a pressing issue
    "color_fading",       # Chemical degradation — irreversible
}

# Severity-dependent: surface_wear, staple_issue
# Minor surface_wear may benefit slightly; major does not.
# Staple issues are mechanical and pressing-irrelevant.


def assess_pressing_potential(defects: List[Defect]) -> PressingScenario:
    """
    Analyze defects to determine if pressing adds value.

    Uses the 16 canonical YOLO defect classes.
    """
    can_press = True
    risk_factors = []
    has_pressable = False

    for d in defects:
        # Guard: Defect may not have color_break attr (only DefectEvidence does)
        color_break = getattr(d, "color_break", False)

        if d.type in PRESSABLE_DEFECTS:
            if not color_break:
                has_pressable = True

        if d.type in PRESSING_BREAKERS or color_break:
            can_press = False
            risk_factors.append(d.type)

        # Severity-dependent classes
        if d.type == "surface_wear":
            severity = getattr(d, "severity", "minor")
            if severity in ("minor", "light", "negligible"):
                has_pressable = True
            else:
                risk_factors.append(d.type)

    if not can_press:
        return PressingScenario(
            success_probability=0.1,
            grade_delta=0.0,
            cost=0.0,
            description=f"Unlikely to improve due to: {', '.join(set(risk_factors))}",
        )

    if has_pressable:
        return PressingScenario(
            success_probability=0.85,
            grade_delta=0.6,  # e.g. 9.2 -> 9.8 jump is 0.6
            cost=15.0,  # Average CPR cost
            description="High probability of improvement. Non-color breaking defects detected.",
        )

    return PressingScenario(
        success_probability=0.3,
        grade_delta=0.1,
        cost=15.0,
        description="No obvious pressable defects, but minimal risk.",
    )


# ---------------------------------------------------------------------------
# Core ROI simulation (synchronous, testable)
# ---------------------------------------------------------------------------

def simulate_roi(
    current_grade: float,
    potential_grade: float,
    defects: List[Defect],
    comic_id: str = "unknown",
    current_fmv: Optional[float] = None,
    potential_fmv: Optional[float] = None,
) -> RoiSimulationResult:
    """
    Simulate ROI for pressing/grading a comic.

    Args:
        current_grade: Current CGC grade (numeric).
        potential_grade: Potential grade after pressing (numeric).
        defects: List of detected defects.
        comic_id: Comic identifier for logging.
        current_fmv: Live FMV at current grade (from pricing APIs). Optional.
        potential_fmv: Live FMV at projected grade (from pricing APIs). Optional.

    When ``current_fmv`` / ``potential_fmv`` are not provided the values are 0
    (unknown); nothing is estimated from the grade.
    """
    # Ensure grades are numeric (AnalysisResult stores them as strings)
    current_grade = float(current_grade)
    potential_grade = float(potential_grade)

    current_val = _estimate_market_value(current_grade, comic_id, live_fmv=current_fmv)

    # Pressing analysis
    pressing = assess_pressing_potential(defects)

    # Calculate Potential Value
    # Weighted average of (Success Case) and (Failure Case)
    # Success: Grade increases by delta
    # Failure: Grade stays same (minus cost)

    projected_grade = min(10.0, current_grade + pressing.grade_delta)
    success_val = _estimate_market_value(
        projected_grade, comic_id, live_fmv=potential_fmv
    )

    # Expected Value (EV) = (P(success) * Val_success) + (P(fail) * Val_fail) - Cost
    ev = (
        (pressing.success_probability * success_val)
        + ((1 - pressing.success_probability) * current_val)
        - pressing.cost
    )

    potential_min = current_val - pressing.cost
    potential_max = success_val - pressing.cost

    recommendation = "hold"

    grading_fees = 45.0  # Slab cost + shipping estimate

    # Simple Heuristic Strategy
    # If raw, we assume user might want to slab.
    # ROI = (EV - GradingFees) - CurrentRawValue(assumed 50% of slabbed?)
    # For now, let's just compare EV to Current

    roi_delta = ev - current_val

    if roi_delta > 50:
        recommendation = "press_and_grade"
    elif roi_delta > 10:
        recommendation = "press"
    elif current_val > 100:
        recommendation = "sell_raw"  # Cash out
    else:
        recommendation = "hold"  # Not worth the fees

    # Determine pricing source
    if current_fmv is not None or potential_fmv is not None:
        pricing_source = "live"
    elif current_val > 0 or success_val > 0:
        pricing_source = "live"  # Got values from somewhere
    else:
        pricing_source = "none"
        recommendation = "unknown"

    return RoiSimulationResult(
        current_value=current_val,
        potential_value_range=(potential_min, potential_max),
        recommendation=recommendation,
        pressing_scenario=pressing,
        confidence_score=0.95 if pricing_source == "live" else 0.0,
        pricing_source=pricing_source,
    )


# ---------------------------------------------------------------------------
# Async wrapper: fetches live pricing then delegates to simulate_roi()
# ---------------------------------------------------------------------------

async def simulate_roi_with_pricing(
    current_grade: float,
    potential_grade: float,
    defects: List[Defect],
    comic_id: str = "unknown",
    comic_name: Optional[str] = None,
    issue_number: Optional[str] = None,
    year: Optional[str] = None,
    publisher: Optional[str] = None,
) -> RoiSimulationResult:
    """
    Like ``simulate_roi()`` but attempts live pricing first.

    If ``comic_name`` and ``issue_number`` are available, fetches FMV from
    the composite pricing service (GoCollect + PriceCharting + eBay).
    On any failure there is no price: the values stay 0 (unknown).
    """
    current_fmv: Optional[float] = None
    potential_fmv: Optional[float] = None

    current_grade = float(current_grade)
    potential_grade = float(potential_grade)

    if comic_name and issue_number:
        try:
            from app.services.pricing_providers import get_composite_price

            issue_str = f"{comic_name} #{issue_number}"

            # Fetch FMV at current grade
            price_data = await get_composite_price(
                issue_str, str(current_grade), year=year, publisher=publisher
            )
            if price_data and price_data.value_status == "ok" and price_data.current_price > 0:
                current_fmv = price_data.current_price

            # Fetch FMV at projected post-press grade (if different)
            projected_grade = min(10.0, current_grade + 0.6)  # Use typical pressing delta
            if projected_grade != current_grade:
                price_pot = await get_composite_price(
                    issue_str, str(projected_grade), year=year, publisher=publisher
                )
                if price_pot and price_pot.value_status == "ok" and price_pot.current_price > 0:
                    potential_fmv = price_pot.current_price

        except Exception as e:
            logger.warning(f"Live pricing lookup failed for ROI: {e}")
            # Fall back to hardcoded curve (current_fmv/potential_fmv stay None)

    return simulate_roi(
        current_grade=current_grade,
        potential_grade=potential_grade,
        defects=defects,
        comic_id=comic_id,
        current_fmv=current_fmv,
        potential_fmv=potential_fmv,
    )
