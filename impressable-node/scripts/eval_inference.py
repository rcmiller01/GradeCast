
"""
Evaluation script to benchmark model performance against the dataset.
Metrics:
- MAE (Mean Absolute Error) for grading.
- Defect Recall (TP / (TP + FN)).
- Within-0.2 Accuracy.
"""
import asyncio
import logging
import sys
import time
import uuid
import json
from pathlib import Path
from typing import List, Dict, Optional

# Add project root to sys.path
project_root = Path(__file__).resolve().parents[1]
sys.path.append(str(project_root))

from app.core.annotation_schema import AnnotationEntry
from app.core.annotation_store import read_entries
from app.core.fs_layout import get_comic_root
from app.services.vision_ensemble import VisionEnsemble
from app.config import Settings
from app.models.analysis import AnalysisResult, Defect
from app.models.grading_model import compute_full_grade
from app.models.grading_session import FullGradeRequest
from app.core.defect_aggregate import aggregate_grading_request

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger(__name__)

def get_gt_grade_from_annotation(entry: AnnotationEntry) -> float:
    """
    Derive a 'Gold Standard' numeric grade from defect annotations.
    We convert the annotation entry into a synthetic FullGradeRequest 
    and run it through the exact same grading calculator the app uses.
    """
    
    # Create defects from annotation types
    # Since we don't have severity/pressability in simple AnnotationEntry, we assume "Standard" values
    # unless we can look them up in rules. 
    # For a robust eval, we assume these are 'Significant' enough to be noted.
    
    defects = []
    for defect_type in entry.defect_types:
        if not defect_type: continue
        
        # Create a proxy defect
        d = Defect(
            id=str(uuid.uuid4()),
            type=defect_type,
            bbox=[0,0,0,0],
            confidence=1.0, # It's GT, so 100% confidence
            # Default attributes that trigger deductions
            color_break=True,
            pressability="none", 
            fix_method_category="none",
            safety_level="high",
            expected_grade_delta_min=0.2, # Fallback, grading engine will look up real value if type matches
            expected_grade_delta_max=0.5
        )
        defects.append(d)
        
    # Wrap in an AnalysisResult
    ar = AnalysisResult(
        current_grade="10.0", # Placeholder
        potential_grade="10.0",
        defects=defects,
        mode="gt",
        model_version="gt"
    )
    
    # Construct a Request. We only populate the view relevant to this entry.
    # To get a valid grade for the *view*, we simulate a session.
    # NOTE: compute_full_grade expects a FullGradeRequest which implies a full book.
    # Using it on just one view might be skewed if grading engine balances across views.
    # However, it's the best approx we have.
    
    req = FullGradeRequest(
        front=ar if entry.view == "front_cover" else None,
        back=ar if entry.view == "back_cover" else None,
        interior=ar if entry.view == "interior_page" else None,
        staples=ar if entry.view == "staples_centerfold" else None,
        price_paid=0.0
    )
    
    # Use grading engine
    session = compute_full_grade(req)
    
    try:
        return float(session.final_grade)
    except:
        return 9.4 # Fallback

async def run_evaluation():
    settings = Settings()
    
    # Optional: Force specific backends or settings for eval
    # settings.vision_model_enabled = True 
    
    ensemble = VisionEnsemble(settings)
    
    entries = read_entries()
    logger.info(f"Loaded {len(entries)} annotations for evaluation.")
    
    # Metrics
    total_mae = 0.0
    valid_grade_samples = 0
    within_02_count = 0
    
    total_defects_gt = 0
    detected_defects_tp = 0
    
    report_data = []
    
    logger.info(f"Running inference with ensemble: {[b.name() for b in ensemble.backends]}...")
    
    for i, entry in enumerate(entries):
        comic_id = entry.comic_id
        view = entry.view
        
        # Locate image
        comic_root = get_comic_root(comic_id)
        candidate_1 = project_root / "dataset" / "comics" / entry.filename
        candidate_2 = comic_root / "baseline" / entry.filename
        candidate_3 = comic_root / entry.filename

        if candidate_1.exists():
            image_path = candidate_1
        elif candidate_2.exists():
            image_path = candidate_2
        elif candidate_3.exists():
            image_path = candidate_3
        else:
            # logger.warning(f"Image not found: {entry.filename}")
            continue
            
        # 1. Ground Truth
        gt_types = set(d for d in entry.defect_types if d)
        gt_grade = get_gt_grade_from_annotation(entry)
        
        # 2. Inference
        try:
            result = await ensemble.run(str(image_path), role=view, comic_id=comic_id)
        except Exception as e:
            logger.error(f"Inference error on {image_path}: {e}")
            continue
            
        pred_types = set(d.type for d in result.defects)
        
        try:
            pred_grade = float(result.current_grade)
        except:
            pred_grade = 0.5
            
        # 3. Metrics
        
        # Grade Error
        error = abs(pred_grade - gt_grade)
        total_mae += error
        if error <= 0.21: # float tolerance
            within_02_count += 1
        valid_grade_samples += 1
        
        # Recall
        local_tp = 0
        for gt_type in gt_types:
            total_defects_gt += 1
            if gt_type in pred_types:
                detected_defects_tp += 1
                local_tp += 1
                
        logger.info(f"[{i+1}/{len(entries)}] {view}: GT_Grade={gt_grade} Pred={pred_grade} (Err={error:.2f}) | GT_Defects={len(gt_types)} Found={local_tp}")
        
        report_data.append({
            "comic_id": comic_id,
            "view": view,
            "gt_grade": gt_grade,
            "pred_grade": pred_grade,
            "error": error,
            "gt_defects": list(gt_types),
            "pred_defects": list(pred_types)
        })

    # Summary
    mae = total_mae / valid_grade_samples if valid_grade_samples else 0.0
    acc_02 = within_02_count / valid_grade_samples if valid_grade_samples else 0.0
    recall = detected_defects_tp / total_defects_gt if total_defects_gt else 0.0
    
    logger.info("\n--- Evaluation Report ---")
    logger.info(f"Samples Evaluated: {valid_grade_samples}")
    logger.info(f"MAE (Grade Error): {mae:.3f}")
    logger.info(f"Accuracy (<= 0.2): {acc_02:.2%}")
    logger.info(f"Defect Recall:     {recall:.2%}")
    logger.info(f"GT Defects: {total_defects_gt}, Detected: {detected_defects_tp}")
    
    # Save Report
    report_path = project_root / "eval_report.json"
    with open(report_path, "w") as f:
        json.dump({
            "metrics": {
                "mae": mae,
                "accuracy_0_2": acc_02,
                "recall": recall,
                "total_samples": valid_grade_samples
            },
            "details": report_data
        }, f, indent=2)
    logger.info(f"Detailed report saved to {report_path}")

if __name__ == "__main__":
    asyncio.run(run_evaluation())
