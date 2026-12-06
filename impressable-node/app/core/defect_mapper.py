"""
Defect Mapper - Transforms SAHI/VLM detections into ConditionProfile dimensions.

This is the core mapping layer that:
1. Loads configurable mappings from condition_mapping.json
2. Maps each detection to one or more condition dimensions
3. Applies severity weighting
4. Generates evidence for explainability
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .condition_evidence import (
    ConditionEvidence,
    EvidenceCollection,
    normalize_severity,
    severity_to_label,
)
from .condition_profile import ConditionDimension, ConditionProfile

# Default path to mapping configuration
CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"
DEFAULT_MAPPING_PATH = CONFIG_DIR / "condition_mapping.json"


@dataclass
class DimensionMapping:
    """A single dimension mapping with weight."""

    name: str  # e.g., "corner_integrity" or "derived.spine_integrity"
    weight: float


@dataclass
class DefectMapping:
    """Complete mapping for a defect type."""

    dimensions: List[DimensionMapping]
    severity_modifier: float = 1.0


@dataclass
class SAHIDetection:
    """
    Represents a single SAHI/VLM detection.

    This is the input format from the VLM-SAHI annotation pipeline.
    """

    id: str
    defect_type: str
    bbox: List[float]  # [x, y, width, height]
    severity: float  # 1-10 scale from VLM
    description: Optional[str] = None
    source_tile: Optional[int] = None
    confidence: Optional[float] = None

    @classmethod
    def from_coco_annotation(
        cls, anno: Dict[str, Any], image_size: Tuple[int, int] = (1000, 1000)
    ) -> "SAHIDetection":
        """Create from COCO format annotation."""
        attributes = anno.get("attributes", {})
        return cls(
            id=str(anno.get("id", uuid.uuid4())),
            defect_type=anno.get("category_name", "unknown"),
            bbox=anno.get("bbox", [0, 0, 10, 10]),
            severity=float(attributes.get("severity", 5)),
            description=attributes.get("description"),
            source_tile=attributes.get("source_tile"),
            confidence=anno.get("score"),
        )


class DefectMapper:
    """
    Maps SAHI/VLM detections to ConditionProfile dimensions.

    Usage:
        mapper = DefectMapper()
        profile, evidence = mapper.map_detections(detections)
    """

    def __init__(self, mapping_path: Optional[Path] = None):
        self.mapping_path = mapping_path or DEFAULT_MAPPING_PATH
        self._config: Optional[Dict[str, Any]] = None
        self._mappings: Dict[str, DefectMapping] = {}
        self._fallback: Optional[DefectMapping] = None
        self._load_config()

    def _load_config(self) -> None:
        """Load mapping configuration from JSON."""
        if not self.mapping_path.exists():
            raise FileNotFoundError(f"Condition mapping not found: {self.mapping_path}")

        with open(self.mapping_path, "r", encoding="utf-8") as f:
            self._config = json.load(f)

        # Parse defect mappings
        for defect_type, mapping_data in self._config.get(
            "defect_mappings", {}
        ).items():
            dimensions = [
                DimensionMapping(name=d["name"], weight=d["weight"])
                for d in mapping_data.get("dimensions", [])
            ]
            self._mappings[defect_type] = DefectMapping(
                dimensions=dimensions,
                severity_modifier=mapping_data.get("severity_modifier", 1.0),
            )

        # Parse fallback for unknown defects
        fallback_data = self._config.get("unknown_defect_fallback", {})
        if fallback_data:
            dimensions = [
                DimensionMapping(name=d["name"], weight=d["weight"])
                for d in fallback_data.get("dimensions", [])
            ]
            self._fallback = DefectMapping(
                dimensions=dimensions,
                severity_modifier=fallback_data.get("severity_modifier", 0.5),
            )

    def get_mapping(self, defect_type: str) -> Optional[DefectMapping]:
        """Get mapping for a defect type, falling back if unknown."""
        if defect_type in self._mappings:
            return self._mappings[defect_type]

        # Try case-insensitive match
        lower_type = defect_type.lower().replace(" ", "_").replace("-", "_")
        for key, mapping in self._mappings.items():
            if key.lower() == lower_type:
                return mapping

        return self._fallback

    def map_detection(
        self,
        detection: SAHIDetection,
        profile: ConditionProfile,
        image_size: Tuple[int, int] = (1000, 1000),
    ) -> List[ConditionEvidence]:
        """
        Map a single detection to profile dimensions.

        Returns list of evidence items created.
        """
        mapping = self.get_mapping(detection.defect_type)
        if not mapping:
            return []

        evidence_items: List[ConditionEvidence] = []

        # Normalize severity
        severity_norm = normalize_severity(detection.severity)
        severity_norm *= mapping.severity_modifier
        severity_norm = min(1.0, severity_norm)
        severity_label = severity_to_label(severity_norm)

        # Compute normalized bbox
        bbox_normalized = None
        if detection.bbox and len(detection.bbox) == 4:
            w, h = image_size
            bbox_normalized = [
                detection.bbox[0] / w,
                detection.bbox[1] / h,
                detection.bbox[2] / w,
                detection.bbox[3] / h,
            ]

        # Apply to each mapped dimension
        for dim_mapping in mapping.dimensions:
            try:
                dimension = profile.get_dimension(dim_mapping.name)
            except ValueError:
                continue

            # Add contribution
            dimension.add_contribution(
                detection_id=detection.id,
                defect_type=detection.defect_type,
                weight=dim_mapping.weight,
                severity_normalized=severity_norm,
                severity_label=severity_label,
                confidence=detection.confidence,
            )

            # Create evidence
            evidence = ConditionEvidence(
                dimension=dim_mapping.name,
                detection_id=detection.id,
                defect_type=detection.defect_type,
                bbox=detection.bbox,
                bbox_normalized=bbox_normalized,
                severity_raw=detection.severity,
                severity_normalized=severity_norm,
                severity_label=severity_label,
                weight=dim_mapping.weight,
                contribution=dim_mapping.weight * severity_norm,
                source_tile=detection.source_tile,
            )
            evidence_items.append(evidence)

        return evidence_items

    def map_detections(
        self,
        detections: List[SAHIDetection],
        item_type: str = "comic",
        image_size: Tuple[int, int] = (1000, 1000),
    ) -> Tuple[ConditionProfile, EvidenceCollection]:
        """
        Map all detections to a ConditionProfile.

        Returns:
            Tuple of (ConditionProfile, EvidenceCollection)
        """
        profile = ConditionProfile(
            item_type=item_type, raw_detection_count=len(detections)
        )

        # Initialize derived dimensions for item type
        derived_dims = (
            self._config.get("dimensions", {}).get("derived", {}).get(item_type, [])
        )
        for dim_name in derived_dims:
            profile.derived[dim_name] = ConditionDimension()

        evidence = EvidenceCollection()

        for detection in detections:
            items = self.map_detection(detection, profile, image_size)
            for item in items:
                evidence.add(item)

        # Compute overall score
        profile.compute_overall_score()

        return profile, evidence

    def map_from_coco(
        self,
        annotations: List[Dict[str, Any]],
        categories: Dict[int, str],
        image_size: Tuple[int, int] = (1000, 1000),
        item_type: str = "comic",
    ) -> Tuple[ConditionProfile, EvidenceCollection]:
        """
        Map directly from COCO format annotations.

        Args:
            annotations: List of COCO annotation dicts
            categories: Dict mapping category_id to category name
            image_size: (width, height) of the image
            item_type: Type of collectible
        """
        detections: List[SAHIDetection] = []

        for anno in annotations:
            cat_id = anno.get("category_id")
            cat_name = categories.get(cat_id, "unknown")

            attributes = anno.get("attributes", {})

            detection = SAHIDetection(
                id=str(anno.get("id", uuid.uuid4())),
                defect_type=cat_name,
                bbox=anno.get("bbox", [0, 0, 10, 10]),
                severity=float(attributes.get("severity", 5)),
                description=attributes.get("description"),
                source_tile=attributes.get("source_tile"),
            )
            detections.append(detection)

        return self.map_detections(detections, item_type, image_size)


# Singleton instance for convenience
_mapper_instance: Optional[DefectMapper] = None


def get_defect_mapper() -> DefectMapper:
    """Get singleton DefectMapper instance."""
    global _mapper_instance
    if _mapper_instance is None:
        _mapper_instance = DefectMapper()
    return _mapper_instance
