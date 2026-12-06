"""Transparent family-and-severity point grading for the premium pipeline.

This module is deliberately shadow-only.  It does not replace
``condition_grading.compute_grade_from_profile`` until a frozen calibration and
fresh-slice promotion gate pass.  Detection confidence is intentionally absent
from the point formula: confidence controls review eligibility, not the size of
a verified grading deduction.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "family_grade_points_v1.json"
SEVERITY_ORDER = ("negligible", "minor", "moderate", "major", "severe")
SEVERITY_ALIASES = {"trace": "negligible"}


class FamilyPointsConfigError(ValueError):
    """The frozen family-points configuration is invalid."""


@dataclass(frozen=True)
class FamilyPointDefect:
    """Grade-eligible continuous-defect evidence consumed by the engine."""

    defect_id: str
    family: str
    severity: str
    view: str = "unknown"
    continuous_defect_id: str | None = None
    grade_eligible: bool = True
    confidence: float | None = None
    extent_fraction: float | None = None
    extent_source: str | None = None
    spine_tick: bool | None = None
    color_break: bool | None = None
    physical_grade_cap: float | None = None
    physical_grade_cap_reason: str | None = None


@dataclass(frozen=True)
class PointContribution:
    """Auditable point assignment for one final continuous defect."""

    defect_id: str
    member_ids: tuple[str, ...]
    continuous_defect_id: str
    family: str
    severity: str
    view: str
    base_points: float
    occurrence_index: int
    recurrence_multiplier: float
    extent_fraction: float | None
    extent_multiplier: float
    color_break: bool | None
    final_points: float


@dataclass(frozen=True)
class FamilyPointGradeResult:
    """Complete, reproducible output of the shadow point engine."""

    grade: float
    uncapped_grade: float
    condition_score: float
    condition_penalty: float
    raw_condition_penalty: float
    family_deductions: Mapping[str, float]
    contributions: tuple[PointContribution, ...]
    caps_applied: tuple[str, ...] = ()
    excluded_defect_ids: tuple[str, ...] = ()
    grading_method: str = "family_severity_points_shadow"
    config_schema_version: str = "family_grade_points.v1"

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["family_deductions"] = dict(self.family_deductions)
        return payload


def load_family_points_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    config = json.loads(path.read_text(encoding="utf-8"))
    validate_family_points_config(config)
    return config


def _number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FamilyPointsConfigError(f"{label} must be numeric")
    return float(value)


def validate_family_points_config(config: Mapping[str, Any]) -> None:
    if config.get("schema_version") != "family_grade_points.v1":
        raise FamilyPointsConfigError("unsupported family-points schema")
    if config.get("status") != "shadow_only":
        raise FamilyPointsConfigError("v1 family-points config must remain shadow_only")

    tables = config.get("family_severity_points")
    if not isinstance(tables, Mapping) or not tables:
        raise FamilyPointsConfigError("family_severity_points must be a non-empty object")
    for family, table in tables.items():
        if not isinstance(family, str) or not family or not isinstance(table, Mapping):
            raise FamilyPointsConfigError("each family point table must be an object")
        values = [_number(table.get(level), f"{family}.{level}") for level in SEVERITY_ORDER]
        if any(value < 0.0 for value in values):
            raise FamilyPointsConfigError(f"{family} contains negative points")
        if values != sorted(values):
            raise FamilyPointsConfigError(f"{family} severity points must be monotone")

    aliases = config.get("family_aliases") or {}
    if not isinstance(aliases, Mapping):
        raise FamilyPointsConfigError("family_aliases must be an object")
    for alias, canonical in aliases.items():
        if alias in tables or canonical not in tables:
            raise FamilyPointsConfigError(f"invalid family alias {alias!r} -> {canonical!r}")

    recurrence = config.get("recurrence_multipliers")
    if not isinstance(recurrence, Sequence) or isinstance(recurrence, (str, bytes)):
        raise FamilyPointsConfigError("recurrence_multipliers must be an array")
    recurrence_values = [_number(value, "recurrence multiplier") for value in recurrence]
    if not recurrence_values or recurrence_values[0] != 1.0:
        raise FamilyPointsConfigError("the first recurrence multiplier must be 1.0")
    if any(not 0.0 <= value <= 1.0 for value in recurrence_values):
        raise FamilyPointsConfigError("recurrence multipliers must be between 0 and 1")
    if recurrence_values != sorted(recurrence_values, reverse=True):
        raise FamilyPointsConfigError("recurrence multipliers must be non-increasing")
    tail = _number(config.get("recurrence_tail_multiplier"), "recurrence tail multiplier")
    if not 0.0 <= tail <= recurrence_values[-1]:
        raise FamilyPointsConfigError("recurrence tail cannot exceed the last explicit multiplier")

    profiles = config.get("recurrence_profiles") or {}
    family_profiles = config.get("family_recurrence_profiles") or {}
    if not isinstance(profiles, Mapping) or not isinstance(family_profiles, Mapping):
        raise FamilyPointsConfigError("recurrence profile sections must be objects")
    for name, profile in profiles.items():
        if not isinstance(name, str) or not name or not isinstance(profile, Mapping):
            raise FamilyPointsConfigError("each recurrence profile must be an object")
        values = profile.get("multipliers")
        if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
            raise FamilyPointsConfigError(f"recurrence profile {name!r} requires multipliers")
        parsed = [_number(value, f"recurrence profile {name}") for value in values]
        if not parsed or parsed[0] != 1.0:
            raise FamilyPointsConfigError(f"recurrence profile {name!r} must begin at 1.0")
        if parsed != sorted(parsed, reverse=True) or any(not 0.0 <= value <= 1.0 for value in parsed):
            raise FamilyPointsConfigError(f"recurrence profile {name!r} must be non-increasing in [0,1]")
        profile_tail = _number(profile.get("tail_multiplier"), f"recurrence profile {name} tail")
        if not 0.0 <= profile_tail <= parsed[-1]:
            raise FamilyPointsConfigError(f"recurrence profile {name!r} has invalid tail")
    for family, profile_name in family_profiles.items():
        canonical = str(aliases.get(family, family))
        if canonical not in tables or profile_name not in profiles:
            raise FamilyPointsConfigError(
                f"invalid family recurrence profile {family!r} -> {profile_name!r}"
            )

    extent_profiles = config.get("extent_profiles") or {}
    family_extent_profiles = config.get("family_extent_profiles") or {}
    if not isinstance(extent_profiles, Mapping) or not isinstance(family_extent_profiles, Mapping):
        raise FamilyPointsConfigError("extent profile sections must be objects")
    for name, profile in extent_profiles.items():
        if not isinstance(name, str) or not name or not isinstance(profile, Mapping):
            raise FamilyPointsConfigError("each extent profile must be an object")
        bands = profile.get("bands")
        if not isinstance(bands, Sequence) or isinstance(bands, (str, bytes)) or not bands:
            raise FamilyPointsConfigError(f"extent profile {name!r} requires bands")
        previous_fraction = 0.0
        previous_multiplier = 1.0
        for band in bands:
            if not isinstance(band, Mapping):
                raise FamilyPointsConfigError(f"extent profile {name!r} band must be an object")
            minimum = _number(band.get("min_fraction"), f"extent profile {name} minimum")
            multiplier = _number(band.get("multiplier"), f"extent profile {name} multiplier")
            if not 0.0 < minimum <= 1.0 or minimum <= previous_fraction:
                raise FamilyPointsConfigError(
                    f"extent profile {name!r} minimums must strictly increase in (0,1]"
                )
            if not 1.0 <= multiplier <= 4.0 or multiplier < previous_multiplier:
                raise FamilyPointsConfigError(
                    f"extent profile {name!r} multipliers must be non-decreasing in [1,4]"
                )
            previous_fraction = minimum
            previous_multiplier = multiplier
    for family, profile_name in family_extent_profiles.items():
        canonical = str(aliases.get(family, family))
        if canonical not in tables or profile_name not in extent_profiles:
            raise FamilyPointsConfigError(
                f"invalid family extent profile {family!r} -> {profile_name!r}"
            )

    thresholds = config.get("points_to_grade_thresholds")
    if not isinstance(thresholds, Sequence) or isinstance(thresholds, (str, bytes)):
        raise FamilyPointsConfigError("points_to_grade_thresholds must be an array")
    previous_points = -1.0
    previous_grade = 10.1
    terminal_seen = False
    for index, row in enumerate(thresholds):
        if not isinstance(row, Mapping):
            raise FamilyPointsConfigError("each grade threshold must be an object")
        grade = _number(row.get("grade"), f"grade threshold {index}")
        max_points = row.get("max_points")
        if grade > previous_grade:
            raise FamilyPointsConfigError("threshold grades must be non-increasing")
        previous_grade = grade
        if max_points is None:
            terminal_seen = index == len(thresholds) - 1
            continue
        points = _number(max_points, f"grade threshold {index} max_points")
        if points <= previous_points:
            raise FamilyPointsConfigError("grade threshold points must strictly increase")
        previous_points = points
    if not terminal_seen:
        raise FamilyPointsConfigError("grade thresholds require a terminal null max_points row")


def _canonical_family(family: str, config: Mapping[str, Any]) -> str:
    aliases = config.get("family_aliases") or {}
    canonical = str(aliases.get(family, family))
    if canonical not in config["family_severity_points"]:
        raise FamilyPointsConfigError(f"unknown grade family: {family!r}")
    return canonical


def _canonical_severity(severity: str) -> str:
    canonical = SEVERITY_ALIASES.get(str(severity), str(severity))
    if canonical not in SEVERITY_ORDER:
        raise FamilyPointsConfigError(f"unknown severity: {severity!r}")
    return canonical


def _effective_severity(defect: FamilyPointDefect, family: str, severity: str) -> str:
    """Apply the signed spine color-break rule when evidence is explicit.

    Unknown remains unknown in effect: it preserves the supplied severity.  A
    false value limits a spine tick to trace/negligible; a true value raises an
    otherwise trace spine defect to minor.  No text or confidence inference is
    performed here.
    """

    if family != "spine_issue" or defect.spine_tick is not True or defect.color_break is None:
        return severity
    if defect.color_break is False:
        return "negligible"
    if severity == "negligible":
        return "minor"
    return severity


def points_to_grade(points: float, config: Mapping[str, Any]) -> float:
    for row in config["points_to_grade_thresholds"]:
        maximum = row.get("max_points")
        if maximum is None or points <= float(maximum) + 1e-9:
            return float(row["grade"])
    raise FamilyPointsConfigError("grade threshold table has no terminal row")


def _recurrence_multiplier(index: int, family: str, config: Mapping[str, Any]) -> float:
    profile_name = (config.get("family_recurrence_profiles") or {}).get(family)
    profile = (config.get("recurrence_profiles") or {}).get(profile_name, {})
    explicit = profile.get("multipliers", config["recurrence_multipliers"])
    if index < len(explicit):
        return float(explicit[index])
    return float(profile.get("tail_multiplier", config["recurrence_tail_multiplier"]))


def _extent_multiplier(
    extent_fraction: float | None,
    family: str,
    config: Mapping[str, Any],
) -> float:
    if extent_fraction is None:
        return 1.0
    profile_name = (config.get("family_extent_profiles") or {}).get(family)
    if not profile_name:
        return 1.0
    profile = (config.get("extent_profiles") or {})[profile_name]
    multiplier = 1.0
    for band in profile["bands"]:
        if extent_fraction + 1e-12 >= float(band["min_fraction"]):
            multiplier = float(band["multiplier"])
    return multiplier


def compute_family_points_grade(
    defects: Iterable[FamilyPointDefect],
    config: Mapping[str, Any] | None = None,
) -> FamilyPointGradeResult:
    """Compute an auditable shadow grade from verified defect evidence.

    Members with the same ``(family, continuous_defect_id)`` are one grading
    defect and use the most severe member exactly once.  Different families
    never merge solely because they share a spatial group ID.
    """

    resolved = dict(config) if config is not None else load_family_points_config()
    validate_family_points_config(resolved)
    excluded_families = set(resolved.get("excluded_families") or [])
    included: list[tuple[FamilyPointDefect, str, str]] = []
    excluded_ids: list[str] = []
    seen_ids: set[str] = set()
    for defect in defects:
        if not defect.defect_id or defect.defect_id in seen_ids:
            raise FamilyPointsConfigError(f"missing or duplicate defect id: {defect.defect_id!r}")
        seen_ids.add(defect.defect_id)
        family = _canonical_family(defect.family, resolved)
        severity = _effective_severity(
            defect,
            family,
            _canonical_severity(defect.severity),
        )
        if defect.extent_fraction is not None and not 0.0 <= float(defect.extent_fraction) <= 1.0:
            raise FamilyPointsConfigError(
                f"extent fraction must be between 0 and 1: {defect.defect_id!r}"
            )
        if not defect.grade_eligible or family in excluded_families:
            excluded_ids.append(defect.defect_id)
            continue
        included.append((defect, family, severity))

    severity_index = {value: index for index, value in enumerate(SEVERITY_ORDER)}
    continuous: dict[tuple[str, str], list[tuple[FamilyPointDefect, str]]] = {}
    for defect, family, severity in included:
        continuous_id = defect.continuous_defect_id or defect.defect_id
        continuous.setdefault((family, continuous_id), []).append((defect, severity))

    collapsed: list[dict[str, Any]] = []
    for (family, continuous_id), members in continuous.items():
        representative, severity = max(
            members,
            key=lambda item: (severity_index[item[1]], item[0].defect_id),
        )
        base = float(resolved["family_severity_points"][family][severity])
        extents = [
            float(item[0].extent_fraction)
            for item in members
            if item[0].extent_fraction is not None
        ]
        extent_fraction = max(extents, default=None)
        extent_multiplier = _extent_multiplier(extent_fraction, family, resolved)
        color_break_values = {item[0].color_break for item in members}
        color_break = next(iter(color_break_values)) if len(color_break_values) == 1 else None
        collapsed.append(
            {
                "representative": representative,
                "member_ids": tuple(sorted(item[0].defect_id for item in members)),
                "continuous_id": continuous_id,
                "family": family,
                "severity": severity,
                "base": base,
                "extent_fraction": extent_fraction,
                "extent_multiplier": extent_multiplier,
                "color_break": color_break,
            }
        )

    by_family: dict[str, list[dict[str, Any]]] = {}
    for row in collapsed:
        by_family.setdefault(row["family"], []).append(row)

    contributions: list[PointContribution] = []
    family_deductions: dict[str, float] = {}
    for family in sorted(by_family):
        ordered = sorted(
            by_family[family],
            key=lambda row: (
                -(row["base"] * row["extent_multiplier"]),
                row["continuous_id"],
            ),
        )
        family_total = 0.0
        for index, row in enumerate(ordered):
            multiplier = _recurrence_multiplier(index, family, resolved)
            final_points = row["base"] * row["extent_multiplier"] * multiplier
            family_total += final_points
            representative = row["representative"]
            contributions.append(
                PointContribution(
                    defect_id=representative.defect_id,
                    member_ids=row["member_ids"],
                    continuous_defect_id=row["continuous_id"],
                    family=family,
                    severity=row["severity"],
                    view=representative.view,
                    base_points=round(row["base"], 6),
                    occurrence_index=index + 1,
                    recurrence_multiplier=round(multiplier, 6),
                    extent_fraction=(
                        round(row["extent_fraction"], 6)
                        if row["extent_fraction"] is not None
                        else None
                    ),
                    extent_multiplier=round(row["extent_multiplier"], 6),
                    color_break=row["color_break"],
                    final_points=round(final_points, 6),
                )
            )
        family_deductions[family] = round(family_total, 6)

    raw_penalty = sum(item.final_points for item in contributions)
    penalty = min(100.0, max(0.0, raw_penalty))
    uncapped_grade = points_to_grade(penalty, resolved)

    cap_rows: list[tuple[float, str]] = []
    for defect, _family, _severity in included:
        if defect.physical_grade_cap is None:
            continue
        cap = max(0.5, min(10.0, float(defect.physical_grade_cap)))
        reason = defect.physical_grade_cap_reason or f"physical_cap:{defect.defect_id}"
        cap_rows.append((cap, reason))
    cap_grade = min((row[0] for row in cap_rows), default=10.0)
    grade = min(uncapped_grade, cap_grade)
    caps_applied = tuple(sorted(reason for cap, reason in cap_rows if cap == cap_grade and cap < uncapped_grade))

    return FamilyPointGradeResult(
        grade=grade,
        uncapped_grade=uncapped_grade,
        condition_score=round(100.0 - penalty, 6),
        condition_penalty=round(penalty, 6),
        raw_condition_penalty=round(raw_penalty, 6),
        family_deductions=dict(sorted(family_deductions.items())),
        contributions=tuple(contributions),
        caps_applied=caps_applied,
        excluded_defect_ids=tuple(sorted(excluded_ids)),
        config_schema_version=str(resolved["schema_version"]),
    )
