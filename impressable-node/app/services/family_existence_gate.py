"""Per-family existence gate for the premium grading pipeline.

The existence gate decides whether a detection should be:
  - Accepted at HIGH tier (Tier A): Strong evidence, stable localization,
    no impostor pattern detected, confidence above family minimum.
  - Accepted at CONFIRMED tier (Tier B): Good evidence but some uncertainty
    (e.g. unstable localization or borderline confidence).
  - Routed to REVIEW: Ambiguous evidence, blocking impostor, or severity
    disagreement too wide.
  - REJECTED: VLM explicitly rejected + confidence too low + impostor matched.

Why per-family gates?
  Spine ticks and water stains are fundamentally different detection problems.
  A binding shadow looks exactly like spine stress in a tight crop; a printing
  artifact looks nothing like a water stain. Generic thresholds blur these
  distinctions. Per-family policies encode the distinct impostor vocabulary,
  IoU expectations, and severity rubrics for each class family.

Policy loading:
  Policies are loaded from app/config/family_gate_policies.yaml on first
  use and cached for the lifetime of the process.

Lane execution:
  Each defect class belongs to exactly one lane.  Lanes route detections
  to the correct gate policy automatically:

    gate = FamilyExistenceGate()
    result = gate.evaluate(ExistenceGateInput(class_name="spine_stress", ...))

  Or via the lane API:

    lane = get_lane_for_class("stain")
    result = lane.evaluate(ExistenceGateInput(class_name="stain", ...))
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Config path
# ---------------------------------------------------------------------------

_POLICY_YAML_PATH = (
    Path(__file__).resolve().parents[1] / "config" / "family_gate_policies.yaml"
)

# Severity labels → integer for disagreement computation (both casing forms)
_SEVERITY_SCALE: Dict[str, int] = {
    "negligible": 0, "NEGLIGIBLE": 0,
    "minor":      1, "MINOR":      1,
    "moderate":   2, "MODERATE":   2,
    "major":      3, "MAJOR":      3,
    "severe":     4, "SEVERE":     4,
}

# ---------------------------------------------------------------------------
# Tier enum
# ---------------------------------------------------------------------------


class ExistenceTier(str, Enum):
    """Trust tier assigned by the existence gate."""
    HIGH      = "HIGH"       # Tier A — high confidence, stable, no impostor
    CONFIRMED = "CONFIRMED"  # Tier B — good evidence, some uncertainty
    REVIEW    = "REVIEW"     # Human / VLM review needed
    REJECTED  = "REJECTED"   # Clear impostor + VLM rejected + low confidence


# ---------------------------------------------------------------------------
# Gate I/O dataclasses
# ---------------------------------------------------------------------------


@dataclass
class ExistenceGateInput:
    """Stage outputs fed into the family existence gate for one detection.

    Attributes:
        class_name: YOLO/M2F defect class label.
        yolo_confidence: Raw YOLO detection confidence (0–1).
        iou_with_reference: IoU between the YOLO proposal and any reference
            bbox (M2F refined box, VLM-suggested box, or clean_diff region).
            Pass 1.0 when no reference is available (YOLO-only) to indicate
            self-agreement — the gate will not penalise for instability.
        challenger_label: The alternative explanation (impostor type) that
            the VLM or heuristics engine proposes for this detection.
            Examples: "binding_shadow", "printing_artifact", "fold_line".
            None means "no impostor identified".
        vlm_confirmed: True if VLM confirmed it is a real defect, False if
            VLM rejected it, None if VLM was not run.
        vlm_severity: Severity string from the VLM (e.g. "moderate").
        heuristic_severity: Severity string from the HeuristicsEngine.
        source: Detection source for diagnostics ("yolo", "vlm", "clean_diff").
    """
    class_name: str
    yolo_confidence: float

    iou_with_reference: float = 1.0
    challenger_label: Optional[str] = None
    vlm_confirmed: Optional[bool] = None
    vlm_severity: Optional[str] = None
    heuristic_severity: Optional[str] = None
    source: str = "yolo"


@dataclass
class ExistenceGateResult:
    """Decision returned by FamilyExistenceGate.

    Attributes:
        passes: True if tier is HIGH or CONFIRMED (detection survives).
        tier: Trust tier assigned (HIGH/CONFIRMED/REVIEW/REJECTED).
        policy_name: Family policy that was applied.
        block_reason: Why the gate downgraded the tier (None on clean pass).
        impostor_match: The specific impostor label that matched, if any.
        severity_disagreement: Severity levels apart between VLM and heuristic.
            Zero when either/both are absent.
        iou_stable: Whether localization met the family's IoU stability floor.
        details: Raw per-check values for debugging and telemetry.
    """
    passes: bool
    tier: ExistenceTier
    policy_name: str
    block_reason: Optional[str]
    impostor_match: Optional[str]
    severity_disagreement: int
    iou_stable: bool
    details: Dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:
        status = "PASS" if self.passes else "BLOCK"
        return (
            f"ExistenceGateResult({status} tier={self.tier.value} "
            f"policy={self.policy_name} reason={self.block_reason})"
        )


# ---------------------------------------------------------------------------
# FamilyGatePolicy dataclass
# ---------------------------------------------------------------------------


@dataclass
class FamilyGatePolicy:
    """Per-family thresholds and impostor catalogs for the existence gate.

    Instances are normally loaded from family_gate_policies.yaml via
    ``_load_policies()``.  Create them directly only in tests.

    Attributes:
        family_name: Human-readable family name (matches YAML key).
        classes: Defect class names this policy governs.
        iou_stability_min: IoU floor for stable localization.  Below this
            the tier is capped at CONFIRMED.
        trust_blocking_impostors: Challenger labels that BLOCK Tier A.
            Any match forces tier ≤ REVIEW.
        severity_disagreement_max: Maximum |vlm_severity_int − heuristic_int|
            before routing to REVIEW.
        escalation_impostors: Challenger labels that trigger escalation.
            Weaker than trust_blocking — prevents CONFIRMED but allows HIGH
            when confidence is strong and localization is stable.
        high_tier_min_confidence: Confidence floor for HIGH tier.
        confirmed_tier_min_confidence: Confidence floor for CONFIRMED tier.
    """
    family_name: str
    classes: List[str]
    iou_stability_min: float
    trust_blocking_impostors: List[str]
    severity_disagreement_max: int
    escalation_impostors: List[str]
    high_tier_min_confidence: float
    confirmed_tier_min_confidence: float


# ---------------------------------------------------------------------------
# Policy cache and loader
# ---------------------------------------------------------------------------

_policy_cache: Optional[Dict[str, FamilyGatePolicy]] = None
_class_to_family_cache: Optional[Dict[str, str]] = None


def _reset_policy_cache() -> None:
    """Clear the module-level policy cache.  For testing only."""
    global _policy_cache, _class_to_family_cache
    _policy_cache = None
    _class_to_family_cache = None


def _load_policies(yaml_path: Path = _POLICY_YAML_PATH) -> Dict[str, FamilyGatePolicy]:
    """Load family gate policies from YAML; results cached for the process."""
    global _policy_cache, _class_to_family_cache
    if _policy_cache is not None:
        return _policy_cache

    try:
        with open(yaml_path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except FileNotFoundError:
        logger.warning(
            "family_gate_policies.yaml not found at %s — using built-in defaults",
            yaml_path,
        )
        _policy_cache = _default_policies()
        _class_to_family_cache = _build_class_map(_policy_cache)
        return _policy_cache

    policies: Dict[str, FamilyGatePolicy] = {}
    for family_key, cfg in (data or {}).get("families", {}).items():
        policies[family_key] = FamilyGatePolicy(
            family_name=cfg["family_name"],
            classes=list(cfg.get("classes", [])),
            iou_stability_min=float(cfg["iou_stability_min"]),
            trust_blocking_impostors=list(cfg.get("trust_blocking_impostors", [])),
            severity_disagreement_max=int(cfg["severity_disagreement_max"]),
            escalation_impostors=list(cfg.get("escalation_impostors", [])),
            high_tier_min_confidence=float(cfg["high_tier_min_confidence"]),
            confirmed_tier_min_confidence=float(cfg["confirmed_tier_min_confidence"]),
        )

    _policy_cache = policies
    _class_to_family_cache = _build_class_map(policies)
    logger.info("Loaded %d family gate policies from %s", len(policies), yaml_path)
    return _policy_cache


def _build_class_map(policies: Dict[str, FamilyGatePolicy]) -> Dict[str, str]:
    """Build class_name → family_key reverse index."""
    cls_map: Dict[str, str] = {}
    for family_key, policy in policies.items():
        for cls in policy.classes:
            if cls in cls_map:
                logger.warning(
                    "Class %r is claimed by both %r and %r — using %r",
                    cls, cls_map[cls], family_key, cls_map[cls],
                )
            else:
                cls_map[cls] = family_key
    return cls_map


def _default_policies() -> Dict[str, FamilyGatePolicy]:
    """Built-in fallback policy covering all 16 classes.

    Used only when the YAML file cannot be found.  Intentionally permissive
    to avoid false rejections until the YAML is in place.
    """
    all_classes = [
        "spine_stress", "spine_issue",
        "corner_wear",
        "stain", "foxing", "water_damage", "color_fading",
        "tear_chip", "crease_bend", "missing_piece",
        "surface_wear", "writing_marking", "tape",
        "staple_detached", "staple_issue", "detached_cover",
    ]
    return {
        "generic": FamilyGatePolicy(
            family_name="generic",
            classes=all_classes,
            iou_stability_min=0.25,
            trust_blocking_impostors=["scan_artifact", "lighting_glare"],
            severity_disagreement_max=2,
            escalation_impostors=["scan_artifact", "lighting_glare", "artwork_element"],
            high_tier_min_confidence=0.55,
            confirmed_tier_min_confidence=0.32,
        )
    }


def get_policy_for_class(
    class_name: str,
    yaml_path: Path = _POLICY_YAML_PATH,
) -> FamilyGatePolicy:
    """Return the FamilyGatePolicy responsible for *class_name*.

    Falls back to the generic policy if the class is not claimed by any
    family.  As a last resort, synthesises a minimal permissive policy.
    """
    policies = _load_policies(yaml_path)
    cls_map = _class_to_family_cache or _build_class_map(policies)
    family_key = cls_map.get(class_name)
    if family_key and family_key in policies:
        return policies[family_key]
    if "generic" in policies:
        logger.debug("Class %r not in any family — using generic policy", class_name)
        return policies["generic"]
    # Absolute last resort (only reachable if YAML is malformed / empty)
    logger.warning("No policy found for class %r — synthesising fallback", class_name)
    return FamilyGatePolicy(
        family_name="fallback",
        classes=[class_name],
        iou_stability_min=0.25,
        trust_blocking_impostors=[],
        severity_disagreement_max=2,
        escalation_impostors=[],
        high_tier_min_confidence=0.55,
        confirmed_tier_min_confidence=0.32,
    )


# ---------------------------------------------------------------------------
# Core gate evaluator
# ---------------------------------------------------------------------------


class FamilyExistenceGate:
    """Evaluate a detection against its family-specific gate policy.

    The gate runs four independent checks in priority order:

    1. **Impostor block** — VLM/heuristic identified a trust-blocking impostor.
       → Tier drops to REVIEW regardless of confidence.

    2. **Localization stability** — IoU with reference bbox below family floor.
       → Tier capped at CONFIRMED (localization unreliable, not evidence of
       a false positive).

    3. **Severity disagreement** — VLM and heuristic severity diverge by more
       than the family's tolerance.
       → Tier drops to REVIEW.

    4. **Escalation impostor** — weaker impostor signal (not in trust_blocking
       but in escalation_impostors).
       → Prevents CONFIRMED; allows HIGH only if confidence is strong and
       localization is stable.  Otherwise routes to REVIEW.

    Final tier assignment after all checks:
      REJECTED  — VLM explicitly rejected AND confidence < confirmed_min
                  AND an impostor matched.
      REVIEW    — any blocking check triggered.
      HIGH      — no blocks, no instability, conf ≥ high_min, VLM not rejecting.
      CONFIRMED — no blocks, IoU stable (or escalation-only), conf ≥ confirmed_min.
      REVIEW    — confidence below confirmed_min.
    """

    def __init__(self, yaml_path: Path = _POLICY_YAML_PATH) -> None:
        self._yaml_path = yaml_path

    def evaluate(self, gate_input: ExistenceGateInput) -> ExistenceGateResult:
        """Evaluate *gate_input* using the policy for its class."""
        policy = get_policy_for_class(gate_input.class_name, self._yaml_path)
        return self._run(gate_input, policy)

    def evaluate_with_policy(
        self,
        gate_input: ExistenceGateInput,
        policy: FamilyGatePolicy,
    ) -> ExistenceGateResult:
        """Evaluate using an explicitly supplied policy (useful for tests)."""
        return self._run(gate_input, policy)

    # ------------------------------------------------------------------
    # Internal implementation
    # ------------------------------------------------------------------

    def _run(
        self, inp: ExistenceGateInput, policy: FamilyGatePolicy
    ) -> ExistenceGateResult:
        """Execute all four gate checks and assign a tier."""

        block_reason: Optional[str] = None
        impostor_match: Optional[str] = None
        severity_disagreement: int = 0

        # Normalise challenger label for case-insensitive matching
        challenger = (inp.challenger_label or "").lower().strip()
        blocking_lower = {x.lower() for x in policy.trust_blocking_impostors}
        escalation_lower = {x.lower() for x in policy.escalation_impostors}

        details: Dict[str, Any] = {
            "policy": policy.family_name,
            "class": inp.class_name,
            "yolo_conf": inp.yolo_confidence,
            "iou": inp.iou_with_reference,
            "challenger": inp.challenger_label,
            "vlm_confirmed": inp.vlm_confirmed,
            "vlm_severity": inp.vlm_severity,
            "heuristic_severity": inp.heuristic_severity,
        }

        # ── Check 1: Trust-blocking impostor ──────────────────────────────
        is_trust_blocked = bool(challenger and challenger in blocking_lower)
        if is_trust_blocked:
            impostor_match = inp.challenger_label
            block_reason = f"trust_blocking_impostor:{inp.challenger_label}"
        details["check1_trust_block"] = is_trust_blocked

        # ── Check 2: Localization stability ───────────────────────────────
        iou_stable = inp.iou_with_reference >= policy.iou_stability_min
        if not iou_stable and not block_reason:
            block_reason = (
                f"iou_unstable:{inp.iou_with_reference:.3f}"
                f"<{policy.iou_stability_min}"
            )
        details["check2_iou_stable"] = iou_stable

        # ── Check 3: Severity disagreement ────────────────────────────────
        if inp.vlm_severity is not None and inp.heuristic_severity is not None:
            vlm_int = _SEVERITY_SCALE.get(inp.vlm_severity, -1)
            heur_int = _SEVERITY_SCALE.get(inp.heuristic_severity, -1)
            if vlm_int >= 0 and heur_int >= 0:
                severity_disagreement = abs(vlm_int - heur_int)
        is_severity_blocked = severity_disagreement > policy.severity_disagreement_max
        if is_severity_blocked and not block_reason:
            block_reason = (
                f"severity_disagreement:{severity_disagreement}"
                f">{policy.severity_disagreement_max}"
                f" (vlm={inp.vlm_severity} heur={inp.heuristic_severity})"
            )
        details["check3_severity_gap"] = severity_disagreement

        # ── Check 4: Escalation impostor (weaker signal) ──────────────────
        # Only fires if not already trust-blocked (would be redundant)
        is_escalation_triggered = bool(
            challenger and challenger in escalation_lower and not is_trust_blocked
        )
        if is_escalation_triggered:
            if impostor_match is None:
                impostor_match = inp.challenger_label
            if not block_reason:
                block_reason = f"escalation_impostor:{inp.challenger_label}"
        details["check4_escalation"] = is_escalation_triggered

        # ── Tier assignment ───────────────────────────────────────────────
        conf = inp.yolo_confidence
        is_vlm_rejected = (inp.vlm_confirmed is False)

        tier, passes = self._assign_tier(
            conf=conf,
            is_vlm_rejected=is_vlm_rejected,
            is_trust_blocked=is_trust_blocked,
            is_severity_blocked=is_severity_blocked,
            is_escalation_triggered=is_escalation_triggered,
            iou_stable=iou_stable,
            impostor_match=impostor_match,
            policy=policy,
        )

        # If tier is REVIEW because of low confidence, set block_reason
        if not passes and not block_reason:
            block_reason = (
                f"low_confidence:{conf:.3f}<{policy.confirmed_tier_min_confidence}"
            )

        details["tier"] = tier.value
        details["passes"] = passes

        return ExistenceGateResult(
            passes=passes,
            tier=tier,
            policy_name=policy.family_name,
            block_reason=block_reason,
            impostor_match=impostor_match,
            severity_disagreement=severity_disagreement,
            iou_stable=iou_stable,
            details=details,
        )

    @staticmethod
    def _assign_tier(
        conf: float,
        is_vlm_rejected: bool,
        is_trust_blocked: bool,
        is_severity_blocked: bool,
        is_escalation_triggered: bool,
        iou_stable: bool,
        impostor_match: Optional[str],
        policy: FamilyGatePolicy,
    ) -> tuple[ExistenceTier, bool]:
        """Map check outcomes to a (tier, passes) pair."""

        # REJECTED: VLM hard-rejected + confidence too low + impostor present
        if (
            is_vlm_rejected
            and conf < policy.confirmed_tier_min_confidence
            and impostor_match is not None
        ):
            return ExistenceTier.REJECTED, False

        # Any strong blocking check → REVIEW
        if is_trust_blocked or is_severity_blocked:
            return ExistenceTier.REVIEW, False

        # Escalation impostor: HIGH allowed if strong + stable + not vlm-rejected
        if is_escalation_triggered:
            if (
                iou_stable
                and conf >= policy.high_tier_min_confidence
                and not is_vlm_rejected
            ):
                return ExistenceTier.HIGH, True
            return ExistenceTier.REVIEW, False

        # Unstable localization: cap at CONFIRMED
        if not iou_stable:
            if conf >= policy.confirmed_tier_min_confidence and not is_vlm_rejected:
                return ExistenceTier.CONFIRMED, True
            return ExistenceTier.REVIEW, False

        # Clean path — assign by confidence
        if conf >= policy.high_tier_min_confidence and not is_vlm_rejected:
            return ExistenceTier.HIGH, True
        if conf >= policy.confirmed_tier_min_confidence and not is_vlm_rejected:
            return ExistenceTier.CONFIRMED, True
        return ExistenceTier.REVIEW, False


# ---------------------------------------------------------------------------
# Lane classes
# ---------------------------------------------------------------------------


class DefectLane:
    """Base class for per-family detection lanes.

    A lane owns a set of defect classes and applies the family-specific
    gate policy to any detection it receives.  Subclasses declare their
    ``family_key`` class attribute to bind to the correct YAML entry.

    Usage::

        lane = SpineLane()
        result = lane.evaluate(
            ExistenceGateInput(class_name="spine_stress", yolo_confidence=0.7)
        )
    """

    family_key: str = "generic"

    def __init__(self, yaml_path: Path = _POLICY_YAML_PATH) -> None:
        self._gate = FamilyExistenceGate(yaml_path)
        policies = _load_policies(yaml_path)
        self.policy: FamilyGatePolicy = policies.get(
            self.family_key
        ) or get_policy_for_class(self.family_key, yaml_path)

    @property
    def member_classes(self) -> List[str]:
        """Defect class names served by this lane."""
        return list(self.policy.classes)

    def owns(self, class_name: str) -> bool:
        """Return True if this lane is responsible for *class_name*."""
        return class_name in self.policy.classes

    def evaluate(self, gate_input: ExistenceGateInput) -> ExistenceGateResult:
        """Apply this lane's family gate policy to a detection."""
        return self._gate.evaluate_with_policy(gate_input, self.policy)


class SpineLane(DefectLane):
    """Lane for spine_stress and spine_issue."""
    family_key = "spine"


class CornerLane(DefectLane):
    """Lane for corner_wear."""
    family_key = "corner"


class StainFoxingLane(DefectLane):
    """Lane for stain, foxing, water_damage."""
    family_key = "stain_foxing"


class TearCreaseLane(DefectLane):
    """Lane for tear_chip, crease_bend, missing_piece."""
    family_key = "tear_crease"


class SurfaceWearLane(DefectLane):
    """Lane for surface_wear (scuffing, abrasion, rub wear)."""
    family_key = "surface_wear"


class WritingMarkingsLane(DefectLane):
    """Lane for writing_marking (pen, pencil, stamp, price sticker residue)."""
    family_key = "writing_markings"


class TapeRestorationLane(DefectLane):
    """Lane for tape, staple_detached, staple_issue."""
    family_key = "tape_restoration"


class ColorPrintingLane(DefectLane):
    """Lane for color_fading and color breaks."""
    family_key = "color_printing"


class GenericLane(DefectLane):
    """Fallback lane for detached_cover and unknown classes."""
    family_key = "generic"


# ---------------------------------------------------------------------------
# Lane registry and routing
# ---------------------------------------------------------------------------

_LANE_INSTANCES: Optional[List[DefectLane]] = None


def get_all_lanes(yaml_path: Path = _POLICY_YAML_PATH) -> List[DefectLane]:
    """Return the singleton list of all instantiated lanes.

    Order matters: more-specific lanes appear before GenericLane so that
    ``get_lane_for_class`` finds the right lane first.
    """
    global _LANE_INSTANCES
    if _LANE_INSTANCES is None:
        _LANE_INSTANCES = [
            SpineLane(yaml_path),
            CornerLane(yaml_path),
            StainFoxingLane(yaml_path),
            TearCreaseLane(yaml_path),
            SurfaceWearLane(yaml_path),
            WritingMarkingsLane(yaml_path),
            TapeRestorationLane(yaml_path),
            ColorPrintingLane(yaml_path),
            GenericLane(yaml_path),
        ]
    return _LANE_INSTANCES


def get_lane_for_class(
    class_name: str,
    yaml_path: Path = _POLICY_YAML_PATH,
) -> DefectLane:
    """Return the lane responsible for *class_name*.

    Falls back to GenericLane for unknown classes.
    """
    for lane in get_all_lanes(yaml_path):
        if lane.owns(class_name):
            return lane
    # Should not happen with a complete YAML, but be safe
    logger.warning("No lane claims class %r — routing to GenericLane", class_name)
    return get_all_lanes(yaml_path)[-1]
