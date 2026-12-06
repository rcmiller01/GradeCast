from fastapi import APIRouter

from app.core.condition_grading import score_bands
from app.models.grading_model import get_model_version

router = APIRouter(prefix="/model", tags=["model"])


@router.get("/info", summary="Model and hardware capabilities")
def get_model_info():
    return {
        "model_version": get_model_version(),
        "quick_grade_available": True,
        "deep_grade_available": False,
        "gpu_available": False,
        "input_shape": [1, 3, 640, 640],
        # Single source of truth: the score_bands table from
        # grading_rules.json. The legacy grading_logic.GRADE_BANDS list is
        # retired (wo20260821A review fix, Medium-4).
        "grade_bands": [
            {"min_score": b.min_score, "grade": b.grade, "label": b.label}
            for b in score_bands()
        ],
    }


@router.post("/warmup", summary="Warm up model weights")
def warmup_model():
    # Check if model exists (stub logic for v0.1)
    # In a real scenario, we would check for "model.onnx" or similar
    import pathlib

    model_path = pathlib.Path("model.onnx")
    if not model_path.exists():
        return {"status": "stubbed", "message": "No model loaded in v0.1"}

    # Else load ONNX session (stub)
    return {"status": "stubbed", "message": "No model loaded in v0.1"}
