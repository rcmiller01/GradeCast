"""Defect aggregation helpers shared across grading flows."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Dict

from app.models.grading_session import FullGradeRequest

PRESSABLE_VALUES = {"high", "medium"}


@dataclass(frozen=True)
class DefectAggregate:
    total: int
    by_view: Dict[str, int]
    by_type: Dict[str, int]
    by_severity: Dict[str, int]
    by_pressability: Dict[str, int]

    @property
    def pressable_count(self) -> int:
        return sum(self.by_pressability.get(level, 0) for level in PRESSABLE_VALUES)

    @property
    def non_pressable_count(self) -> int:
        return self.total - self.pressable_count

    @property
    def pressable_ratio(self) -> float:
        if self.total == 0:
            return 0.0
        return self.pressable_count / self.total

    @property
    def non_pressable_ratio(self) -> float:
        if self.total == 0:
            return 0.0
        return self.non_pressable_count / self.total


def aggregate_grading_request(request: FullGradeRequest) -> DefectAggregate:
    views = {
        "front": request.front,
        "back": request.back,
        "interior": request.interior,
        "staples": request.staples,
    }

    total_count = 0
    count_by_view: dict[str, int] = {}
    count_by_type: defaultdict[str, int] = defaultdict(int)
    count_by_severity: defaultdict[str, int] = defaultdict(int)
    count_by_pressability: defaultdict[str, int] = defaultdict(int)

    for view_name, result in views.items():
        view_count = 0
        if result:
            view_count = result.defect_count
            total_count += view_count
            for defect in result.defects or []:
                count_by_type[defect.type] += 1
                severity = getattr(defect, "severity", None) or "unspecified"
                count_by_severity[severity] += 1
                pressability = defect.pressability or "unknown"
                count_by_pressability[pressability] += 1
        count_by_view[view_name] = view_count

    return DefectAggregate(
        total=total_count,
        by_view=dict(count_by_view),
        by_type=dict(count_by_type),
        by_severity=dict(count_by_severity),
        by_pressability=dict(count_by_pressability),
    )
