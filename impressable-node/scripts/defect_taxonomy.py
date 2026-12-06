"""
Defect Taxonomy Management

Utilities for working with the comprehensive defect classification system.
"""

import json
from pathlib import Path
from typing import Dict, List, Optional
from dataclasses import dataclass


TAXONOMY_PATH = Path("data/defect_taxonomy.json")


@dataclass
class DefectInfo:
    """Information about a specific defect type."""
    type: str
    name: str
    severity: int
    description: str
    category: str
    yolo_class: Optional[str]
    grade_impact_min: float
    grade_impact_max: float
    pressable: bool
    category_weight: float


class DefectTaxonomy:
    """Manager for defect classification and grading logic."""

    def __init__(self, taxonomy_path: Path = TAXONOMY_PATH):
        self.taxonomy_path = taxonomy_path
        self._load()

    def _load(self):
        """Load taxonomy from JSON file."""
        with open(self.taxonomy_path, 'r', encoding='utf-8') as f:
            self.data = json.load(f)

        # Build lookup maps
        self._defect_map = {}
        self._yolo_map = {}

        for category in self.data['categories']:
            cat_weight = category['severity_weight']
            cat_id = category['id']

            for defect in category['defects']:
                info = DefectInfo(
                    type=defect['type'],
                    name=defect['name'],
                    severity=defect['severity'],
                    description=defect['description'],
                    category=cat_id,
                    yolo_class=defect.get('yolo_class'),
                    grade_impact_min=defect['grade_impact']['min'],
                    grade_impact_max=defect['grade_impact']['max'],
                    pressable=defect['pressable'],
                    category_weight=cat_weight
                )

                self._defect_map[defect['type']] = info

                if defect.get('yolo_class'):
                    self._yolo_map[defect['yolo_class']] = info

    def get_defect(self, defect_type: str) -> Optional[DefectInfo]:
        """Get defect information by type."""
        return self._defect_map.get(defect_type)

    def get_by_yolo_class(self, yolo_class: str) -> Optional[DefectInfo]:
        """Get defect information by YOLO class name."""
        return self._yolo_map.get(yolo_class)

    def get_category_defects(self, category: str) -> List[DefectInfo]:
        """Get all defects in a category."""
        return [d for d in self._defect_map.values() if d.category == category]

    def get_trainable_defects(self) -> List[DefectInfo]:
        """Get defects that have YOLO classes (currently trainable)."""
        return [d for d in self._defect_map.values() if d.yolo_class is not None]

    def calculate_grade_impact(
        self,
        defect_type: str,
        count: int = 1,
        severity_override: Optional[int] = None
    ) -> float:
        """
        Calculate grade point impact for a defect.

        Args:
            defect_type: The defect type identifier
            count: Number of occurrences
            severity_override: Override default severity (1-5)

        Returns:
            Grade point reduction (0.0 - 10.0)
        """
        info = self.get_defect(defect_type)
        if not info:
            return 0.0

        # Use override severity or default
        severity = severity_override if severity_override is not None else info.severity

        # Base impact from defect definition
        base_impact = info.grade_impact_min + (
            (info.grade_impact_max - info.grade_impact_min) * (severity / 5.0)
        )

        # Apply category weight
        weighted_impact = base_impact * info.category_weight

        # Apply count (with diminishing returns)
        if count > 1:
            # Each additional instance has 80% of previous impact
            total_impact = weighted_impact
            for i in range(1, count):
                total_impact += weighted_impact * (0.8 ** i)
            return min(total_impact, 10.0)  # Cap at 10.0

        return weighted_impact

    def estimate_grade(
        self,
        defects: List[Dict[str, any]],
        base_grade: float = 10.0
    ) -> Dict[str, any]:
        """
        Estimate final grade based on detected defects.

        Args:
            defects: List of dicts with 'type' and optional 'severity', 'count'
            base_grade: Starting grade (default 10.0 for pristine)

        Returns:
            Dict with final_grade, impact_breakdown, category_impacts
        """
        total_impact = 0.0
        category_impacts = {}
        defect_breakdown = []

        for defect in defects:
            defect_type = defect.get('type')
            count = defect.get('count', 1)
            severity_override = defect.get('severity')

            impact = self.calculate_grade_impact(
                defect_type,
                count=count,
                severity_override=severity_override
            )

            total_impact += impact

            info = self.get_defect(defect_type)
            if info:
                category = info.category
                category_impacts[category] = category_impacts.get(category, 0.0) + impact

                defect_breakdown.append({
                    'type': defect_type,
                    'name': info.name,
                    'category': category,
                    'count': count,
                    'severity': severity_override or info.severity,
                    'impact': impact
                })

        final_grade = max(0.5, base_grade - total_impact)

        return {
            'final_grade': round(final_grade, 1),
            'total_impact': round(total_impact, 2),
            'defect_breakdown': defect_breakdown,
            'category_impacts': {k: round(v, 2) for k, v in category_impacts.items()}
        }

    def get_yolo_class_mapping(self) -> Dict[str, str]:
        """Get mapping of YOLO class names to defect types."""
        return {
            info.yolo_class: info.type
            for info in self._defect_map.values()
            if info.yolo_class
        }

    def generate_summary(self) -> str:
        """Generate human-readable taxonomy summary."""
        lines = []
        lines.append("=" * 80)
        lines.append("COMIC DEFECT TAXONOMY SUMMARY")
        lines.append("=" * 80)
        lines.append(f"\nVersion: {self.data['version']}")
        lines.append(f"Total Defects: {len(self._defect_map)}")
        lines.append(f"YOLO-Trainable: {len(self._yolo_map)}")
        lines.append("")

        for category in self.data['categories']:
            cat_defects = self.get_category_defects(category['id'])
            yolo_count = sum(1 for d in cat_defects if d.yolo_class)

            lines.append(f"\n{category['emoji']} {category['name'].upper()}")
            lines.append(f"   Weight: {category['severity_weight']}")
            lines.append(f"   Defects: {len(cat_defects)} ({yolo_count} YOLO-trainable)")
            lines.append(f"   {category['description']}")
            lines.append("")

            # Group by severity
            by_severity = {}
            for defect in cat_defects:
                by_severity.setdefault(defect.severity, []).append(defect)

            for severity in sorted(by_severity.keys(), reverse=True):
                defects = by_severity[severity]
                severity_label = self.data['severity_scale'][str(severity)]['label']
                lines.append(f"   Severity {severity} ({severity_label}):")
                for d in defects:
                    yolo_mark = "[YOLO]" if d.yolo_class else "      "
                    press_mark = "[P]" if d.pressable else "   "
                    lines.append(f"     {yolo_mark} {press_mark} {d.name}")

        lines.append("\n" + "=" * 80)
        lines.append("SEVERITY SCALE")
        lines.append("=" * 80)
        for level, info in self.data['severity_scale'].items():
            lines.append(f"\n{level}: {info['label'].upper()}")
            lines.append(f"   {info['description']}")
            lines.append(f"   Grade Range: {info['grade_range']}")

        lines.append("\n" + "=" * 80)
        return "\n".join(lines)


def export_yolo_classes_yaml(output_path: Path = Path("data/yolo_classes.yaml")):
    """Export YOLO class names to YAML for training."""
    taxonomy = DefectTaxonomy()

    yolo_classes = sorted([
        info.yolo_class
        for info in taxonomy._defect_map.values()
        if info.yolo_class
    ])

    import yaml
    with open(output_path, 'w') as f:
        yaml.dump({'names': yolo_classes}, f, default_flow_style=False)

    print(f"Exported {len(yolo_classes)} YOLO classes to {output_path}")


if __name__ == "__main__":
    # Load and display taxonomy
    taxonomy = DefectTaxonomy()

    print(taxonomy.generate_summary())

    # Example: Calculate grade for a comic with defects
    print("\n" + "=" * 80)
    print("EXAMPLE GRADE CALCULATION")
    print("=" * 80)

    defects = [
        {'type': 'spine_tick', 'count': 3},
        {'type': 'corner_blunting', 'count': 2},
        {'type': 'water_stain', 'severity': 4},
        {'type': 'color_break', 'count': 1}
    ]

    result = taxonomy.estimate_grade(defects, base_grade=10.0)

    print(f"\nBase Grade: 10.0")
    print(f"Final Grade: {result['final_grade']}")
    print(f"Total Impact: -{result['total_impact']}")
    print("\nDefect Breakdown:")
    for d in result['defect_breakdown']:
        print(f"  - {d['name']} x{d['count']} (Severity {d['severity']}): -{d['impact']:.2f}")

    print("\nCategory Impacts:")
    for cat, impact in result['category_impacts'].items():
        print(f"  - {cat}: -{impact}")

    # Export YOLO classes
    print("\n" + "=" * 80)
    export_yolo_classes_yaml()
