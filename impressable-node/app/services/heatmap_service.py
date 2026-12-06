"""
Condition Heatmap Service

Generates visual overlays of defects on comic covers to "show the work".
Uses Pillow to draw semi-transparent masks over detected regions.
"""

from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageDraw

from app.core.bbox import VIRTUAL_CANVAS_SIZE
from app.core.condition_evidence import ConditionEvidence, EvidenceCollection

# Color mapping for dimensions (RGBA)
DIMENSION_COLORS = {
    "structural_integrity": (255, 0, 0, 100),  # Red
    "surface_integrity": (255, 165, 0, 100),  # Orange
    "edge_integrity": (255, 165, 0, 100),  # Orange
    "corner_integrity": (255, 69, 0, 100),  # Red-Orange
    "surface_contamination": (255, 255, 0, 80),  # Yellow
    "manufacturing_anomalies": (0, 0, 255, 80),  # Blue
    "default": (128, 128, 128, 80),  # Gray
}


class ConditionHeatmapService:
    def generate_heatmap(
        self,
        image_path: Path,
        evidence: List[ConditionEvidence] | EvidenceCollection,
        dimension_filter: Optional[str] = None,
        output_size: Tuple[int, int] = (800, 1200),
    ) -> Image.Image:
        """
        Generate a heatmap overlay on the provided image.

        Args:
            image_path: Path to source image
            evidence: List of evidence items or EvidenceCollection
            dimension_filter: If provided, only show defects for this dimension
            output_size: Resize output to this for consistency/performance

        Returns:
            PIL Image object (RGBA)
        """
        # Load base image
        try:
            with Image.open(image_path) as im:
                base = im.convert("RGBA")
        except Exception as e:
            raise ValueError(f"Failed to load image {image_path}: {e}")

        # Create overlay layer
        overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)

        # Get evidence items
        items = (
            evidence.evidence if isinstance(evidence, EvidenceCollection) else evidence
        )

        width, height = base.size

        for item in items:
            # Filter
            if dimension_filter and item.dimension != dimension_filter:
                continue

            # Skip if no bbox
            if not item.bbox or len(item.bbox) < 4:
                continue

            # Get color
            color = DIMENSION_COLORS.get(item.dimension, DIMENSION_COLORS["default"])

            # Draw bbox
            # Bbox is in VIRTUAL_CANVAS_SIZE (1000x1000)
            # Convert to actual image coordinates
            x1 = (item.bbox[0] / VIRTUAL_CANVAS_SIZE) * width
            y1 = (item.bbox[1] / VIRTUAL_CANVAS_SIZE) * height
            x2 = (item.bbox[2] / VIRTUAL_CANVAS_SIZE) * width
            y2 = (item.bbox[3] / VIRTUAL_CANVAS_SIZE) * height

            # Draw filled rectangle with alpha
            draw.rectangle(
                [x1, y1, x2, y2], fill=color, outline=color[:3] + (255,), width=2
            )

        # Compose
        combined = Image.alpha_composite(base, overlay)

        # Resize safely (thumbnail)
        combined.thumbnail(output_size, Image.Resampling.LANCZOS)

        return combined


heatmap_service = ConditionHeatmapService()
