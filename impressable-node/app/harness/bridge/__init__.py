"""Bridge package retained only for retirement assessment utilities."""

from .retirement import (
    LegacyRetirementAssessment,
    LegacyRetirementCriteria,
    LegacyRetirementSignals,
    assess_legacy_retirement,
)
from .retirement_report import (
    LegacyRetirementReport,
    build_legacy_retirement_report,
)

__all__ = [
    "LegacyRetirementCriteria",
    "LegacyRetirementSignals",
    "LegacyRetirementAssessment",
    "assess_legacy_retirement",
    "LegacyRetirementReport",
    "build_legacy_retirement_report",
]
