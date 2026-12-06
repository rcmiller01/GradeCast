import base64
import logging
import os
import tempfile
import uuid

from app.core.roi import (  # Kept for backward compatibility if needed, but we overlay new logic
    compute_roi_and_recommendation,
)
from app.core.roi_simulation import simulate_roi_with_pricing
from app.core.user_config import UserConfig
from app.core.variant_resolver import VariantResolver
from app.models.analysis import AnalysisResult, ComicIdentity, Defect
from app.models.grading_model import quick_grade_inference

logger = logging.getLogger(__name__)


def sanitize_inference_result(raw: dict) -> dict:
    """
    Recursively remove bytes and ensure JSON safety.
    """
    if isinstance(raw, dict):
        return {
            k: sanitize_inference_result(v)
            for k, v in raw.items()
            if not isinstance(v, bytes)
        }
    elif isinstance(raw, list):
        return [sanitize_inference_result(i) for i in raw if not isinstance(i, bytes)]
    elif isinstance(raw, bytes):
        return None  # Should be caught by parent, but safe fallback
    else:
        return raw


async def analyze_image_b64(
    image_b64: str,
    deep_grade: bool,
    include_defect_map: bool,
    user_config: UserConfig,
    image_role: str = "front_cover",
) -> dict:
    # 1. Decode to temp file
    if "," in image_b64:
        image_b64 = image_b64.split(",")[1]

    image_bytes = base64.b64decode(image_b64)

    # Create temp file
    fd, temp_path = tempfile.mkstemp(suffix=".jpg")
    try:
        with os.fdopen(fd, "wb") as tmp:
            tmp.write(image_bytes)

        # 2. Run quick-grade model
        # Generate session_id for caching/heatmaps
        session_id = str(uuid.uuid4())
        model_result = await quick_grade_inference(
            temp_path, role=image_role, comic_id=session_id
        )

        # Ensure ID is propagated if not set by model
        if not model_result.issue_id:
            model_result.issue_id = session_id

        # 3. Enhance with ROI Simulation (uses live pricing when available)
        roi_result = await simulate_roi_with_pricing(
            current_grade=model_result.current_grade,
            potential_grade=model_result.potential_grade,
            defects=[Defect(**d.__dict__) for d in model_result.defects],
            comic_id=session_id,
            comic_name=model_result.comic_name,
            issue_number=model_result.issue_number,
            year=model_result.publication_year,
            publisher=model_result.publisher,
        )

        # 4. Resolve Variants (GCD) — optional, fails gracefully if GCD DB unavailable
        try:
            resolver = VariantResolver()
            resolution = resolver.resolve_variants(
                comic_name=model_result.comic_name,
                issue_number=model_result.issue_number,
                year=model_result.publication_year,
                publisher=model_result.publisher,
            )
        except Exception as e:
            logger.warning("Variant resolution failed (GCD unavailable?): %s", e)
            from dataclasses import dataclass
            @dataclass
            class _EmptyResolution:
                candidates: list = None
                variant_detected: bool = False
                def __post_init__(self):
                    if self.candidates is None:
                        self.candidates = []
            resolution = _EmptyResolution()

    finally:
        # Cleanup
        if os.path.exists(temp_path):
            os.remove(temp_path)

    # 4. Construct final result
    # We use the new simulation result to populate the 'roi' field

    analysis_result = AnalysisResult(
        issue_id=model_result.issue_id,
        current_grade=str(model_result.current_grade),
        potential_grade=str(model_result.potential_grade),
        defects=[Defect(**d.__dict__) for d in model_result.defects],
        defect_count=len(model_result.defects),
        # Identity
        comic_name=model_result.comic_name,
        issue_number=model_result.issue_number,
        publication_year=model_result.publication_year,
        publisher=model_result.publisher,
        page_quality=model_result.page_quality,
        candidates=resolution.candidates,
        variant_detected=resolution.variant_detected,
        roi={
            "current_value": roi_result.current_value,
            "potential_value": roi_result.potential_value_range[1],
            "estimated_profit": roi_result.potential_value_range[1]
            - roi_result.current_value
            - roi_result.pressing_scenario.cost,
            "recommendation": roi_result.recommendation,
            "pressing_cost": roi_result.pressing_scenario.cost,
            "pressing_probability": roi_result.pressing_scenario.success_probability,
            "value_range": roi_result.potential_value_range,  # Add this for range display
            "pressing_notes": roi_result.pressing_scenario.description,
        },
        mode="quick" if not deep_grade else "deep",
        model_version=model_result.model_version,
        confidence_score=model_result.confidence_score,
        grade_range=model_result.grade_range,
        dimension_scores=model_result.dimension_scores,
        confidence_display=model_result.confidence_display,
        grading_meta=model_result.grading_meta,
    )

    raw_result = analysis_result.model_dump()

    logger.debug(
        "Endpoint returning %s defects. Grade: %s. ROI Rec: %s",
        len(raw_result["defects"]),
        raw_result["current_grade"],
        raw_result["roi"]["recommendation"],
    )

    # Sanitize to ensure no bytes leak
    clean_result = sanitize_inference_result(raw_result)

    return clean_result
