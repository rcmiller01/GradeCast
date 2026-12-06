"""
Condition Intelligence Layer (CIL) - Core Schema

Provides a universal condition abstraction that decouples grading logic
from specific defect detection labels. This enables:
- Domain-agnostic grading (comics, cards, coins, etc.)
- Explainable grades via evidence linkage
- New detection labels without schema changes
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class ItemType(str, Enum):
    """Supported collectible item types."""

    COMIC = "comic"
    CARD = "card"  # Future
    COIN = "coin"  # Future
    OTHER = "other"


@dataclass
class ConditionDimension:
    """
    A single dimension of condition assessment.

    Score ranges from 0.0 (perfect) to 1.0 (destroyed).
    Evidence IDs link back to raw SAHI detections for explainability.
    """

    score: float = 0.0  # 0.0 = perfect, 1.0 = destroyed
    evidence_ids: List[str] = field(default_factory=list)
    severity_breakdown: Dict[str, int] = field(
        default_factory=dict
    )  # e.g., {"minor": 2, "major": 1}
    contribution_details: List[Dict[str, Any]] = field(
        default_factory=list
    )  # Detailed per-detection contributions

    def add_contribution(
        self,
        detection_id: str,
        defect_type: str,
        weight: float,
        severity_normalized: float,
        severity_label: str = "moderate",
        confidence: Optional[float] = None,  # Model confidence (0.0-1.0)
    ) -> None:
        """Add a detection's contribution to this dimension."""
        contribution = weight * severity_normalized
        self.score = min(1.0, self.score + contribution)

        if detection_id not in self.evidence_ids:
            self.evidence_ids.append(detection_id)

        self.severity_breakdown[severity_label] = (
            self.severity_breakdown.get(severity_label, 0) + 1
        )

        self.contribution_details.append(
            {
                "detection_id": detection_id,
                "defect_type": defect_type,
                "weight": weight,
                "severity": severity_normalized,
                "contribution": contribution,
                "confidence": confidence if confidence is not None else 1.0,
            }
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "score": round(self.score, 4),
            "evidence_ids": self.evidence_ids,
            "severity_breakdown": self.severity_breakdown,
            "contribution_count": len(self.contribution_details),
            "contribution_details": self.contribution_details,  # Evidence linkage for explainability
        }


@dataclass
class ConditionProfile:
    """
    Universal condition abstraction for any collectible item.

    Core dimensions are universal across all item types.
    Derived dimensions are item-type specific (e.g., spine_integrity for comics).
    """

    # Core integrity dimensions (universal)
    surface_integrity: ConditionDimension = field(default_factory=ConditionDimension)
    edge_integrity: ConditionDimension = field(default_factory=ConditionDimension)
    corner_integrity: ConditionDimension = field(default_factory=ConditionDimension)
    structural_integrity: ConditionDimension = field(default_factory=ConditionDimension)

    # Contamination / appearance
    surface_contamination: ConditionDimension = field(
        default_factory=ConditionDimension
    )
    manufacturing_anomalies: ConditionDimension = field(
        default_factory=ConditionDimension
    )

    # Derived dimensions (item-type specific)
    derived: Dict[str, ConditionDimension] = field(default_factory=dict)

    # Metadata
    raw_detection_count: int = 0
    item_type: str = "comic"
    profile_version: str = "1.0.0"

    # Computed overall score (cached)
    _overall_score: Optional[float] = field(default=None, repr=False)

    def get_dimension(self, name: str) -> ConditionDimension:
        """Get a dimension by name, supporting both core and derived."""
        if name.startswith("derived."):
            derived_name = name[8:]  # Remove "derived." prefix
            if derived_name not in self.derived:
                self.derived[derived_name] = ConditionDimension()
            return self.derived[derived_name]

        if hasattr(self, name):
            dim = getattr(self, name)
            if isinstance(dim, ConditionDimension):
                return dim

        raise ValueError(f"Unknown dimension: {name}")

    def compute_overall_score(
        self, weights: Optional[Dict[str, float]] = None
    ) -> float:
        """
        Compute weighted overall condition score.

        Default weights prioritize structural and surface integrity.
        """
        if weights is None:
            weights = {
                "surface_integrity": 0.20,
                "edge_integrity": 0.15,
                "corner_integrity": 0.15,
                "structural_integrity": 0.25,
                "surface_contamination": 0.10,
                "manufacturing_anomalies": 0.05,
            }
            # Add derived dimension weights
            if "spine_integrity" in self.derived:
                weights["derived.spine_integrity"] = 0.10

        total_weight = 0.0
        weighted_score = 0.0

        for dim_name, weight in weights.items():
            try:
                dim = self.get_dimension(dim_name)
                weighted_score += dim.score * weight
                total_weight += weight
            except ValueError:
                continue

        if total_weight > 0:
            self._overall_score = weighted_score / total_weight
        else:
            self._overall_score = 0.0

        return self._overall_score

    @property
    def overall_score(self) -> float:
        """Get cached overall score, computing if needed."""
        if self._overall_score is None:
            return self.compute_overall_score()
        return self._overall_score

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary for storage/API."""
        return {
            "surface_integrity": self.surface_integrity.to_dict(),
            "edge_integrity": self.edge_integrity.to_dict(),
            "corner_integrity": self.corner_integrity.to_dict(),
            "structural_integrity": self.structural_integrity.to_dict(),
            "surface_contamination": self.surface_contamination.to_dict(),
            "manufacturing_anomalies": self.manufacturing_anomalies.to_dict(),
            "derived": {k: v.to_dict() for k, v in self.derived.items()},
            "raw_detection_count": self.raw_detection_count,
            "item_type": self.item_type,
            "profile_version": self.profile_version,
            "overall_score": round(self.overall_score, 4),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ConditionProfile":
        """Deserialize from dictionary."""

        def dict_to_dimension(d: Dict[str, Any]) -> ConditionDimension:
            return ConditionDimension(
                score=d.get("score", 0.0),
                evidence_ids=d.get("evidence_ids", []),
                severity_breakdown=d.get("severity_breakdown", {}),
            )

        profile = cls(
            surface_integrity=dict_to_dimension(data.get("surface_integrity", {})),
            edge_integrity=dict_to_dimension(data.get("edge_integrity", {})),
            corner_integrity=dict_to_dimension(data.get("corner_integrity", {})),
            structural_integrity=dict_to_dimension(
                data.get("structural_integrity", {})
            ),
            surface_contamination=dict_to_dimension(
                data.get("surface_contamination", {})
            ),
            manufacturing_anomalies=dict_to_dimension(
                data.get("manufacturing_anomalies", {})
            ),
            derived={
                k: dict_to_dimension(v) for k, v in data.get("derived", {}).items()
            },
            raw_detection_count=data.get("raw_detection_count", 0),
            item_type=data.get("item_type", "comic"),
            profile_version=data.get("profile_version", "1.0.0"),
        )
        return profile
