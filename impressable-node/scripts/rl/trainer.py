"""
RL Trainer - Generates training data and enhances prompts from user corrections.

Two training modes:
1. Prompt Enhancement: Add correction examples to VLM prompt (fast, no fine-tuning)
2. YOLO Export: Generate YOLO training data from corrections (for detector fine-tuning)
"""

import json
from pathlib import Path
from datetime import datetime
from typing import List, Dict, Any, Optional
from .edit_tracker import CorrectionRecord


# Training data paths
PROMPT_EXAMPLES_PATH = Path("data/rl/prompt_examples.json")
YOLO_TRAINING_PATH = Path("data/rl/training_examples")

# 8-class VLM defect taxonomy (matches trained YOLOv26 models)
DEFECT_CLASSES = [
    "spine_stress",
    "corner_wear",
    "crease_bend",
    "tear_chip",
    "stain",
    "foxing",
    "surface_wear",
    "writing_marking",
]
DEFECT_CLASS_TO_ID = {name: idx for idx, name in enumerate(DEFECT_CLASSES)}

# Production model paths (200-epoch YOLOv26 trained on VLM 8-class dataset)
PROJECT_ROOT = Path(__file__).resolve().parents[3]  # impressable-node -> comic_grader
QUICK_MODEL_PATH = PROJECT_ROOT / "training_results/vlm_yolov26s_200ep/yolov26s/runs/train_20260210_193346/weights/best.pt"
PREMIUM_MODEL_PATH = PROJECT_ROOT / "training_results/vlm_yolov26m_200ep/yolov26m/runs/train_20260210_202819/weights/best.pt"
PRODUCTION_MODEL_PATH = QUICK_MODEL_PATH  # Default to quick model for RL updates


def generate_prompt_examples(corrections: List[CorrectionRecord]) -> List[Dict]:
    """
    Generate example prompts from corrections to enhance VLM accuracy.
    
    These examples can be prepended to the VLM prompt to teach it
    common correction patterns.
    """
    examples = []
    
    for correction in corrections:
        if correction.edit_type == "modify":
            # Learn from bbox/type modifications
            orig = correction.original_annotation
            corr = correction.corrected_annotation
            
            if orig and corr:
                example = {
                    "type": "correction",
                    "original": {
                        "defect_type": orig.get("defect_type"),
                        "bbox": orig.get("bbox"),
                        "severity": orig.get("severity")
                    },
                    "corrected": {
                        "defect_type": corr.get("defect_type"),
                        "bbox": corr.get("bbox"),
                        "severity": corr.get("severity")
                    },
                    "lesson": _generate_lesson(orig, corr)
                }
                examples.append(example)
        
        elif correction.edit_type == "delete":
            # Learn from false positives
            orig = correction.original_annotation
            if orig:
                example = {
                    "type": "false_positive",
                    "defect_type": orig.get("defect_type"),
                    "description": orig.get("description", ""),
                    "lesson": f"Do not detect {orig.get('defect_type')} for: {orig.get('description', '')[:100]}"
                }
                examples.append(example)
        
        elif correction.edit_type == "add":
            # Learn from missed defects
            corr = correction.corrected_annotation
            if corr:
                example = {
                    "type": "missed_defect",
                    "defect_type": corr.get("defect_type"),
                    "description": corr.get("description", ""),
                    "lesson": f"Look for {corr.get('defect_type')}: {corr.get('description', '')[:100]}"
                }
                examples.append(example)
    
    return examples


def _generate_lesson(original: Dict, corrected: Dict) -> str:
    """Generate a natural language lesson from a correction."""
    lessons = []
    
    # Bbox was adjusted
    if original.get("bbox") != corrected.get("bbox"):
        lessons.append("Adjust bounding box coordinates more precisely")
    
    # Type was changed
    if original.get("defect_type") != corrected.get("defect_type"):
        lessons.append(f"This was {corrected.get('defect_type')}, not {original.get('defect_type')}")
    
    # Severity was adjusted
    if original.get("severity") != corrected.get("severity"):
        orig_sev = original.get("severity", 0)
        corr_sev = corrected.get("severity", 0)
        if corr_sev > orig_sev:
            lessons.append(f"Severity was higher ({corr_sev}/10 not {orig_sev}/10)")
        else:
            lessons.append(f"Severity was lower ({corr_sev}/10 not {orig_sev}/10)")
    
    return "; ".join(lessons) if lessons else "Minor adjustment"


def save_prompt_examples(examples: List[Dict]):
    """Save prompt examples to disk."""
    PROMPT_EXAMPLES_PATH.parent.mkdir(parents=True, exist_ok=True)
    
    # Load existing examples if any
    existing = []
    if PROMPT_EXAMPLES_PATH.exists():
        try:
            with open(PROMPT_EXAMPLES_PATH, 'r', encoding='utf-8') as f:
                existing = json.load(f).get('examples', [])
        except:
            pass
    
    # Combine and deduplicate
    all_examples = existing + examples
    
    # Keep last 100 examples
    all_examples = all_examples[-100:]
    
    with open(PROMPT_EXAMPLES_PATH, 'w', encoding='utf-8') as f:
        json.dump({
            'examples': all_examples,
            'count': len(all_examples),
            'last_updated': datetime.now().isoformat()
        }, f, indent=2)
    
    print(f"[RL] Saved {len(examples)} new prompt examples (total: {len(all_examples)})")


def get_prompt_enhancement() -> str:
    """
    Get prompt enhancement text from saved examples.
    
    Returns text to prepend to VLM prompt for improved accuracy.
    """
    if not PROMPT_EXAMPLES_PATH.exists():
        return ""
    
    try:
        with open(PROMPT_EXAMPLES_PATH, 'r', encoding='utf-8') as f:
            data = json.load(f)
            examples = data.get('examples', [])
    except:
        return ""
    
    if not examples:
        return ""
    
    # Format examples as prompt text
    lines = ["\n\nLEARNED CORRECTIONS (apply these patterns):"]
    
    for ex in examples[-10:]:  # Last 10 examples
        if ex.get("type") == "false_positive":
            lines.append(f"- FALSE POSITIVE: {ex.get('lesson', '')}")
        elif ex.get("type") == "missed_defect":
            lines.append(f"- OFTEN MISSED: {ex.get('lesson', '')}")
        elif ex.get("type") == "correction":
            lines.append(f"- CORRECTION: {ex.get('lesson', '')}")
    
    return "\n".join(lines)


def export_yolo_training_data(
    corrections: List[CorrectionRecord],
    images_dir: Path = Path("data/test_images")
) -> Path:
    """
    Export corrections as YOLO training data format.
    
    Creates:
    - images/ directory with relevant images
    - labels/ directory with YOLO format labels
    - data.yaml configuration file
    """
    output_dir = YOLO_TRAINING_PATH / datetime.now().strftime("%Y%m%d_%H%M%S")
    images_out = output_dir / "images"
    labels_out = output_dir / "labels"
    
    images_out.mkdir(parents=True, exist_ok=True)
    labels_out.mkdir(parents=True, exist_ok=True)
    
    # Use fixed 8-class mapping (must match trained YOLO models)
    categories = dict(DEFECT_CLASS_TO_ID)

    # Process corrections
    for correction in corrections:
        # Skip deletions (false positives)
        if correction.edit_type == "delete":
            continue

        annotation = correction.corrected_annotation or correction.original_annotation
        if not annotation:
            continue

        defect_type = annotation.get("defect_type") or annotation.get("type", "unknown")

        # Skip unknown defect types not in our taxonomy
        if defect_type not in categories:
            print(f"[RL] Warning: Unknown defect type '{defect_type}', skipping")
            continue
        
        # Find image file - prefer archived copy, fall back to original location
        image_path = None
        
        # First: check archived path (most reliable)
        if correction.archived_image_path:
            from .edit_tracker import RL_IMAGES_PATH
            archived = RL_IMAGES_PATH / correction.archived_image_path
            if archived.exists():
                image_path = archived
        
        # Fallback: search in images_dir
        if image_path is None:
            for ext in ['.jpg', '.jpeg', '.png', '.JPG', '.JPEG', '.PNG']:
                candidate = images_dir / f"{correction.image_id}{ext}"
                if candidate.exists():
                    image_path = candidate
                    break
        
        if image_path is None:
            print(f"[RL] Warning: Image not found for {correction.image_id}")
            continue
        
        # Copy image (if not already copied)
        dest_image = images_out / image_path.name
        if not dest_image.exists():
            import shutil
            shutil.copy2(image_path, dest_image)
        
        # Create/append YOLO label
        bbox = annotation.get("bbox", [0, 0, 0, 0])
        label_file = labels_out / f"{image_path.stem}.txt"
        
        # Get image dimensions for normalization
        from PIL import Image
        with Image.open(image_path) as img:
            img_w, img_h = img.size
        
        # Convert to YOLO format (center_x, center_y, width, height) normalized
        x, y, w, h = bbox
        center_x = (x + w / 2) / img_w
        center_y = (y + h / 2) / img_h
        norm_w = w / img_w
        norm_h = h / img_h
        
        # Write label line
        with open(label_file, 'a') as f:
            f.write(f"{categories[defect_type]} {center_x:.6f} {center_y:.6f} {norm_w:.6f} {norm_h:.6f}\n")
    
    # Create data.yaml (always use full 8-class taxonomy for consistency)
    yaml_content = f"""# YOLO Training Data from RL Corrections
# Generated: {datetime.now().isoformat()}

path: {output_dir.absolute()}
train: images
val: images

nc: {len(DEFECT_CLASSES)}
names: {DEFECT_CLASSES}
"""
    
    with open(output_dir / "data.yaml", 'w') as f:
        f.write(yaml_content)
    
    print(f"[RL] Exported YOLO training data to {output_dir}")
    print(f"     Images: {len(list(images_out.glob('*')))}")
    print(f"     Classes: {len(categories)}")
    
    return output_dir


def train_from_corrections(corrections: List[CorrectionRecord]):
    """
    Main training function called when threshold is reached.

    Runs both prompt enhancement and YOLO retraining.
    """
    print(f"\n[RL] Training from {len(corrections)} corrections...")

    # Generate and save prompt examples
    examples = generate_prompt_examples(corrections)
    if examples:
        save_prompt_examples(examples)

    # Export YOLO training data
    yolo_dir = export_yolo_training_data(corrections)

    # Retrain YOLO model with new corrections
    try:
        retrain_yolo_incremental(yolo_dir)
    except Exception as e:
        print(f"[RL] Warning: YOLO retraining failed: {e}")

    print(f"[RL] Training complete!")
    print(f"     Prompt examples: {PROMPT_EXAMPLES_PATH}")
    print(f"     YOLO data: {yolo_dir}")


def retrain_yolo_incremental(new_corrections_dir: Path):
    """
    Retrain YOLO model by merging new corrections with existing training data.

    Strategy:
    1. Merge new RL corrections with original human-corrected dataset
    2. Retrain YOLO from scratch with combined data
    3. Replace production model if validation improves
    """
    print(f"\n[RL] Starting incremental YOLO retraining...")

    try:
        from ultralytics import YOLO
    except ImportError:
        print("[RL] Ultralytics not available, skipping YOLO retraining")
        return

    # Paths - VLM YOLO dataset on S3 (synced locally)
    base_dataset_dir = PROJECT_ROOT / "data" / "yolo_vlm_dataset"
    rl_yaml = new_corrections_dir / "data.yaml"

    current_model = PRODUCTION_MODEL_PATH
    backup_model = PROJECT_ROOT / "training_results" / "rl_backup" / "best.pt"

    # Check if base VLM dataset exists locally (sync from S3 if needed)
    if not (base_dataset_dir / "images" / "train").exists():
        print(f"[RL] Base VLM dataset not found at {base_dataset_dir}")
        print("[RL] Attempting to sync from S3...")
        try:
            import subprocess
            subprocess.run(
                ["aws", "s3", "sync",
                 "s3://comic-grader-training-data/yolo_vlm_dataset/",
                 str(base_dataset_dir) + "/",
                 "--region", "us-east-2"],
                check=True, capture_output=True, text=True
            )
            print("[RL] VLM dataset synced from S3")
        except Exception as e:
            print(f"[RL] Could not sync base dataset: {e}")
            print("[RL] Training on RL corrections only")
            train_on_corrections_only(new_corrections_dir, current_model)
            return

    # Merge strategy: Add RL corrections to existing VLM training set
    print("[RL] Merging RL corrections with VLM base training data...")
    merged_dir = merge_rl_with_base_data(new_corrections_dir, base_dataset_dir)

    # Backup current model
    if current_model.exists():
        print(f"[RL] Backing up current model to {backup_model}")
        backup_model.parent.mkdir(parents=True, exist_ok=True)
        import shutil
        shutil.copy2(current_model, backup_model)

    # Train on merged dataset (fine-tune from our best.pt)
    print("[RL] Training YOLO on merged dataset...")
    model = YOLO(str(current_model) if current_model.exists() else "yolo26s.pt")

    rl_project = str(PROJECT_ROOT / "training_results" / "rl_runs")
    results = model.train(
        data=str(merged_dir / "data.yaml"),
        epochs=50,  # Shorter training for RL updates
        batch=16,
        imgsz=640,
        patience=20,
        project=rl_project,
        name="comic_defects_rl",
        exist_ok=True,
        verbose=False,
        plots=False
    )

    # Check if new model is better
    new_model_path = Path(rl_project) / "comic_defects_rl" / "weights" / "best.pt"
    if new_model_path.exists():
        print(f"[RL] Training complete! New model saved to {new_model_path}")

        # TODO: Add validation comparison logic
        # For now, always use the new model
        print(f"[RL] Replacing production model with retrained version")
        current_model.parent.mkdir(parents=True, exist_ok=True)
        import shutil
        shutil.copy2(new_model_path, current_model)
        print(f"[RL] Production model updated at {current_model}")
    else:
        print("[RL] Training failed - no model produced")


def train_on_corrections_only(corrections_dir: Path, output_model: Path):
    """Fallback: Train only on RL corrections (when base data unavailable)."""
    try:
        from ultralytics import YOLO

        model = YOLO(str(output_model) if output_model.exists() else "yolo26s.pt")
        rl_project = str(PROJECT_ROOT / "training_results" / "rl_runs")
        results = model.train(
            data=str(corrections_dir / "data.yaml"),
            epochs=30,
            batch=8,
            imgsz=640,
            patience=15,
            project=rl_project,
            name="comic_defects_rl_only",
            exist_ok=True,
            verbose=False
        )

        new_model = Path(rl_project) / "comic_defects_rl_only" / "weights" / "best.pt"
        if new_model.exists():
            output_model.parent.mkdir(parents=True, exist_ok=True)
            import shutil
            shutil.copy2(new_model, output_model)
            print(f"[RL] Model trained on {corrections_dir.name} corrections only")
    except Exception as e:
        print(f"[RL] Training on corrections only failed: {e}")


def merge_rl_with_base_data(rl_dir: Path, base_dataset_dir: Path) -> Path:
    """
    Merge RL correction YOLO data with base VLM YOLO training data.

    The base VLM dataset is already in YOLO format (images/ + labels/).
    RL corrections are added to the training set with an 'rl_' prefix.

    Returns path to merged data directory with data.yaml.
    """
    import shutil
    from datetime import datetime

    merged_dir = PROJECT_ROOT / "data" / "rl" / "merged_training" / datetime.now().strftime("%Y%m%d_%H%M%S")

    train_images = merged_dir / "images" / "train"
    train_labels = merged_dir / "labels" / "train"
    val_images = merged_dir / "images" / "val"
    val_labels = merged_dir / "labels" / "val"

    for d in [train_images, train_labels, val_images, val_labels]:
        d.mkdir(parents=True, exist_ok=True)

    # Copy base VLM dataset (already YOLO format)
    base_train_imgs = base_dataset_dir / "images" / "train"
    base_train_lbls = base_dataset_dir / "labels" / "train"
    base_val_imgs = base_dataset_dir / "images" / "val"
    base_val_lbls = base_dataset_dir / "labels" / "val"

    copied = 0
    for src_dir, dst_dir in [
        (base_train_imgs, train_images), (base_train_lbls, train_labels),
        (base_val_imgs, val_images), (base_val_lbls, val_labels),
    ]:
        if src_dir.exists():
            for f in src_dir.glob("*"):
                shutil.copy2(f, dst_dir / f.name)
                copied += 1

    print(f"[RL] Copied {copied} base dataset files")

    # Add RL corrections to training set (prefixed to avoid collisions)
    rl_images = rl_dir / "images"
    rl_labels = rl_dir / "labels"

    rl_count = 0
    if rl_images.exists():
        for img in rl_images.glob("*"):
            shutil.copy2(img, train_images / f"rl_{img.name}")
            rl_count += 1
    if rl_labels.exists():
        for lbl in rl_labels.glob("*"):
            shutil.copy2(lbl, train_labels / f"rl_{lbl.name}")

    print(f"[RL] Added {rl_count} RL correction images to training set")

    # Create data.yaml using fixed 8-class taxonomy
    import yaml
    data_config = {
        'path': str(merged_dir),
        'train': 'images/train',
        'val': 'images/val',
        'nc': len(DEFECT_CLASSES),
        'names': DEFECT_CLASSES,
    }

    with open(merged_dir / "data.yaml", 'w') as f:
        yaml.dump(data_config, f)

    print(f"[RL] Merged dataset: {copied} base + {rl_count} RL corrections")
    return merged_dir


if __name__ == "__main__":
    # Demo: show prompt enhancement
    enhancement = get_prompt_enhancement()
    if enhancement:
        print("Current prompt enhancement:")
        print(enhancement)
    else:
        print("No prompt enhancements yet (make some corrections first)")
