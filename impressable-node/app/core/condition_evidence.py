"""
Condition Evidence - Links condition scores back to raw SAHI detections.

Provides explainability by tracing every condition dimension score
back to the specific detections that contributed to it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class ConditionEvidence:
    """
    Links a condition dimension score back to a raw detection.

    This enables:
    - Explainable grading ("your corner grade is low because of detection X")
    - Visual highlighting of contributing defects
    - Audit trail for grade disputes
    """

    # Dimension this evidence applies to
    dimension: str  # e.g., "corner_integrity", "derived.spine_integrity"

    # Raw detection reference
    detection_id: str  # UUID from SAHI/VLM
    defect_type: str  # Original label (e.g., "corner_crease")

    # Location
    bbox: List[float]  # [x, y, width, height] in pixels
    bbox_normalized: Optional[List[float]] = None  # [x, y, w, h] as 0-1 ratios

    # Severity
    severity_raw: float = 5.0  # Original 1-10 from VLM
    severity_normalized: float = 0.5  # Normalized 0-1
    severity_label: str = "moderate"  # "minor", "moderate", "major", "severe"

    # Contribution to dimension
    weight: float = 1.0  # From mapping table
    contribution: float = 0.0  # Actual score contribution (weight × severity)

    # Source tracking
    source_tile: Optional[int] = None  # If from SAHI tiled detection
    source_view: Optional[str] = None  # e.g., "front_cover", "back_cover"

    # Confidence (CIL Phase 2)
    confidence: float = 1.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "dimension": self.dimension,
            "detection_id": self.detection_id,
            "defect_type": self.defect_type,
            "bbox": self.bbox,
            "bbox_normalized": self.bbox_normalized,
            "severity_raw": self.severity_raw,
            "severity_normalized": round(self.severity_normalized, 4),
            "severity_label": self.severity_label,
            "weight": self.weight,
            "contribution": round(self.contribution, 4),
            "source_tile": self.source_tile,
            "source_view": self.source_view,
            "confidence": self.confidence,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ConditionEvidence":
        return cls(
            dimension=data["dimension"],
            detection_id=data["detection_id"],
            defect_type=data["defect_type"],
            bbox=data.get("bbox", [0, 0, 0, 0]),
            bbox_normalized=data.get("bbox_normalized"),
            severity_raw=data.get("severity_raw", 5.0),
            severity_normalized=data.get("severity_normalized", 0.5),
            severity_label=data.get("severity_label", "moderate"),
            weight=data.get("weight", 1.0),
            contribution=data.get("contribution", 0.0),
            source_tile=data.get("source_tile"),
            source_view=data.get("source_view"),
            confidence=data.get("confidence", 1.0),
        )


@dataclass
class EvidenceCollection:
    """
    Collection of all evidence for a grading session.

    Provides query methods for retrieving evidence by dimension,
    defect type, or severity level.
    """

    evidence: List[ConditionEvidence] = field(default_factory=list)

    def add(self, evidence: ConditionEvidence) -> None:
        self.evidence.append(evidence)

    def by_dimension(self, dimension: str) -> List[ConditionEvidence]:
        """Get all evidence for a specific dimension."""
        return [e for e in self.evidence if e.dimension == dimension]

    def by_defect_type(self, defect_type: str) -> List[ConditionEvidence]:
        """Get all evidence for a specific defect type."""
        return [e for e in self.evidence if e.defect_type == defect_type]

    def by_severity(
        self, min_severity: float = 0.0, max_severity: float = 1.0
    ) -> List[ConditionEvidence]:
        """Get evidence within a severity range."""
        return [
            e
            for e in self.evidence
            if min_severity <= e.severity_normalized <= max_severity
        ]

    def top_contributors(self, n: int = 5) -> List[ConditionEvidence]:
        """Get the N highest-contribution evidence items."""
        return sorted(self.evidence, key=lambda e: e.contribution, reverse=True)[:n]

    def total_contribution_by_dimension(self) -> Dict[str, float]:
        """Get total contribution for each dimension."""
        totals: Dict[str, float] = {}
        for e in self.evidence:
            totals[e.dimension] = totals.get(e.dimension, 0.0) + e.contribution
        return totals

    def to_list(self) -> List[Dict[str, Any]]:
        return [e.to_dict() for e in self.evidence]

    @classmethod
    def from_list(cls, data: List[Dict[str, Any]]) -> "EvidenceCollection":
        collection = cls()
        for item in data:
            collection.add(ConditionEvidence.from_dict(item))
        return collection


def severity_to_label(severity_normalized: float) -> str:
    """Convert normalized severity (0-1) to human-readable label."""
    if severity_normalized < 0.25:
        return "minor"
    elif severity_normalized < 0.5:
        return "moderate"
    elif severity_normalized < 0.75:
        return "major"
    else:
        return "severe"


def normalize_severity(severity_raw: float, scale_max: float = 10.0) -> float:
    """Normalize raw severity to 0-1 range."""
    return min(1.0, max(0.0, severity_raw / scale_max))
