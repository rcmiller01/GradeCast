#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Set up Label Studio for reviewing and correcting VLM annotations.

This script:
1. Installs Label Studio (if needed)
2. Converts VLM COCO annotations to Label Studio format
3. Creates annotation guidelines
4. Provides commands to start Label Studio

Usage:
    poetry run python scripts/setup_label_studio.py
"""

import json
import subprocess
import sys
from pathlib import Path
from typing import List, Dict, Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def check_label_studio_installed() -> bool:
    """Check if Label Studio is installed."""
    try:
        result = subprocess.run(
            ["label-studio", "--version"],
            capture_output=True,
            text=True,
            timeout=5
        )
        return result.returncode == 0
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False


def install_label_studio():
    """Install Label Studio."""
    print("\n=== Installing Label Studio ===")
    print("This will install via pip...")

    try:
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "label-studio"],
            check=True
        )
        print("[OK] Label Studio installed successfully")
        return True
    except subprocess.CalledProcessError as e:
        print(f"[ERROR] Failed to install Label Studio: {e}")
        print("\nManual installation:")
        print("  pip install label-studio")
        return False


def convert_coco_to_label_studio(
    coco_json_path: Path,
    image_dir: Path,
    output_path: Path
) -> List[Dict[str, Any]]:
    """
    Convert COCO annotations to Label Studio format.

    Args:
        coco_json_path: Path to COCO JSON file
        image_dir: Directory containing images
        output_path: Output path for Label Studio JSON

    Returns:
        List of Label Studio tasks
    """
    print(f"\n=== Converting {coco_json_path.name} to Label Studio format ===")

    # Load COCO data
    with open(coco_json_path, 'r', encoding='utf-8') as f:
        coco_data = json.load(f)

    # Create category lookup
    categories = {cat['id']: cat['name'] for cat in coco_data['categories']}

    # Group annotations by image
    annotations_by_image = {}
    for ann in coco_data['annotations']:
        img_id = ann['image_id']
        if img_id not in annotations_by_image:
            annotations_by_image[img_id] = []
        annotations_by_image[img_id].append(ann)

    # Create Label Studio tasks
    tasks = []
    for img in coco_data['images']:
        img_id = img['id']
        img_path = image_dir / img['file_name']

        if not img_path.exists():
            print(f"[WARNING] Image not found: {img_path}")
            continue

        # Convert to relative path for Label Studio
        relative_path = f"/data/local-files/?d={img_path.as_posix()}"

        # Get image dimensions
        width = img['width']
        height = img['height']

        # Convert annotations to Label Studio format
        predictions = []
        for ann in annotations_by_image.get(img_id, []):
            # COCO bbox: [x, y, width, height] (pixels)
            # Label Studio: [x, y, width, height] (percentages)
            x, y, w, h = ann['bbox']

            # Convert to percentages
            x_percent = (x / width) * 100
            y_percent = (y / height) * 100
            width_percent = (w / width) * 100
            height_percent = (h / height) * 100

            # Get category name
            cat_name = categories.get(ann['category_id'], 'unknown')

            # Get VLM attributes
            attrs = ann.get('attributes', {})

            prediction = {
                "value": {
                    "x": x_percent,
                    "y": y_percent,
                    "width": width_percent,
                    "height": height_percent,
                    "rotation": 0,
                    "rectanglelabels": [cat_name]
                },
                "id": str(ann.get('id', '')),
                "from_name": "label",
                "to_name": "image",
                "type": "rectanglelabels",
                "origin": "manual"
            }

            predictions.append(prediction)

        # Create task
        task = {
            "data": {
                "image": relative_path,
                "filename": img['file_name'],
                "vlm_source": True,
                "image_width": width,
                "image_height": height
            },
            "predictions": [{
                "model_version": "qwen3-vl",
                "score": 0.7,
                "result": predictions
            }] if predictions else []
        }

        tasks.append(task)

    # Save to file
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, 'w', encoding='utf-8') as f:
        json.dump(tasks, f, indent=2)

    print(f"[OK] Converted {len(tasks)} images")
    print(f"[OK] Saved to: {output_path}")

    return tasks


def create_label_config(output_path: Path):
    """Create Label Studio labeling configuration."""

    config = """<View>
  <Header value="Comic Defect Annotation Review"/>
  <Text name="instructions" value="Review VLM predictions (shown in orange). Correct bboxes, add missed defects, delete false positives."/>

  <Image name="image" value="$image" zoom="true" zoomControl="true"/>

  <RectangleLabels name="label" toName="image" strokeWidth="3" smart="true">
    <Label value="spine_stress" background="#FF6B6B"/>
    <Label value="spine_tick" background="#4ECDC4"/>
    <Label value="corner_crease" background="#FFD93D"/>
    <Label value="edge_chip" background="#95E1D3"/>
    <Label value="surface_crease" background="#F38181"/>
    <Label value="tear" background="#AA96DA"/>
    <Label value="color_break" background="#FCBAD3"/>
    <Label value="foxing" background="#A8D8EA"/>
    <Label value="soiling" background="#FFB6B9"/>
    <Label value="water_stain" background="#B4E7CE"/>
  </RectangleLabels>

  <Choices name="severity" toName="image" choice="single" showInline="true">
    <Choice value="minor"/>
    <Choice value="moderate"/>
    <Choice value="severe"/>
  </Choices>

  <TextArea name="notes" toName="image" placeholder="Notes about this image (optional)" rows="2"/>
</View>"""

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(config, encoding='utf-8')

    print(f"[OK] Label config saved to: {output_path}")


def create_annotation_guidelines(output_path: Path):
    """Create annotation guidelines document."""

    guidelines = """# Comic Defect Annotation Guidelines

## Defect Type Definitions

### Spine Defects

**spine_stress**
- Definition: Compression or stress marks along the spine edge
- Visual: Discoloration, compression lines, minor creasing
- Bbox: Narrow vertical strip along spine (5-25px wide)
- Severity: Based on visibility and color breaking

**spine_tick**
- Definition: Small individual stress marks on spine
- Visual: Short horizontal lines/ticks perpendicular to spine
- Bbox: Small rectangles for each tick (10-30px wide, 5-15px tall)
- Severity: Count + color breaking (3+ ticks = moderate, 5+ = severe)

### Crease Defects

**corner_crease**
- Definition: Crease or fold at comic corner
- Visual: Diagonal fold line, often with color break
- Bbox: Triangle from corner extending into cover
- Severity: Depth + color breaking (minor: <5mm, moderate: 5-10mm, severe: >10mm)

**surface_crease**
- Definition: Crease across the cover surface
- Visual: Linear fold mark, may have color break
- Bbox: Rectangle following crease path
- Severity: Length + color breaking

### Edge Defects

**edge_chip**
- Definition: Missing piece from edge
- Visual: White exposed paper, irregular edge
- Bbox: Rectangle covering chipped area
- Severity: Size (minor: <3mm, moderate: 3-8mm, severe: >8mm)

**tear**
- Definition: Rip or tear in the cover
- Visual: Irregular gap, exposed paper layers
- Bbox: Rectangle covering entire tear
- Severity: Length (minor: <10mm, moderate: 10-25mm, severe: >25mm)

### Surface Defects

**color_break**
- Definition: Break in the ink/color layer
- Visual: White line where paper shows through
- Bbox: Rectangle covering color break area
- Note: Often accompanies creases/stress

**foxing**
- Definition: Brown age spots from oxidation
- Visual: Brown/tan spots, irregular shape
- Bbox: Rectangle covering affected area
- Severity: Coverage (minor: <5%, moderate: 5-15%, severe: >15%)

**soiling**
- Definition: Dirt or staining on surface
- Visual: Discoloration, smudges
- Bbox: Rectangle covering soiled area
- Severity: Coverage + removability

**water_stain**
- Definition: Staining from water damage
- Visual: Watermark, tide lines, discoloration
- Bbox: Rectangle covering stained area
- Severity: Contrast + spread

## Bounding Box Guidelines

### General Rules
1. **Tight fit**: Bbox should closely surround the defect
2. **No overlap**: Avoid overlapping bboxes unless defects actually overlap
3. **Complete coverage**: Include entire defect, not just part of it
4. **Minimum size**: At least 10x10 pixels

### Edge Cases
- **Multiple defects**: Create separate bboxes for each distinct defect
- **Connected defects**: If defects touch, use judgment - separate if different types
- **Unclear boundaries**: Include a small margin (5-10px) around uncertain areas
- **Very small defects**: If defect is <5px, it may not be significant enough to annotate

## VLM Prediction Review Workflow

### Step 1: Initial Review
- Look at all orange bboxes (VLM predictions)
- Check if they match actual defects in image

### Step 2: Corrections
**Fix incorrect bboxes:**
- Drag corners to adjust size
- Drag center to move position
- Change label if type is wrong

**Add missed defects:**
- Click "Create Rectangle"
- Draw bbox around defect
- Select correct label

**Delete false positives:**
- Click bbox to select
- Press Delete key

### Step 3: Severity & Notes
- Select severity for each significant defect
- Add notes if needed (e.g., "pressable", "color breaking")

### Step 4: Submit
- Review final annotations
- Click "Submit" to save

## Common VLM Errors to Watch For

1. **Out-of-bounds boxes**: VLM may create boxes outside image boundaries
2. **Hallucinated defects**: VLM may detect defects that don't exist
3. **Missed subtle defects**: VLM often misses light creases or small chips
4. **Wrong classification**: Confuses spine_stress with spine_tick, etc.
5. **Oversized boxes**: Includes too much surrounding area

## Quality Standards

Before submitting an image, verify:
- [ ] All visible defects are annotated
- [ ] Bboxes are tight-fitting
- [ ] Labels are correct
- [ ] No duplicate bboxes
- [ ] No out-of-bounds coordinates
- [ ] Severity matches defect extent

## Tips

- **Zoom in**: Use zoom to see small defects clearly
- **Check edges**: VLM often misses edge defects
- **Check spine carefully**: Most defects are on spine
- **Be consistent**: Use same criteria for all images
- **When in doubt**: Err on the side of annotating (better to have it than miss it)

## Keyboard Shortcuts

- `Space`: Next image
- `Ctrl+Z`: Undo
- `Delete`: Remove selected bbox
- `1-9`: Quick select labels (order matches config)
- `Ctrl+Enter`: Submit

---

**Questions?** Refer to example images in `/data/annotation_examples/`
"""

    output_path.write_text(guidelines, encoding='utf-8')
    print(f"[OK] Guidelines saved to: {output_path}")


def main():
    """Main setup function."""
    print("="*80)
    print("LABEL STUDIO SETUP FOR VLM ANNOTATION REVIEW")
    print("="*80)

    # Check if Label Studio is installed
    if not check_label_studio_installed():
        print("\n[!] Label Studio not found")
        response = input("Install Label Studio now? (y/n): ")
        if response.lower() == 'y':
            if not install_label_studio():
                print("\n[ERROR] Setup failed. Install Label Studio manually:")
                print("  pip install label-studio")
                return
        else:
            print("\n[!] Please install Label Studio manually:")
            print("  pip install label-studio")
            return
    else:
        print("\n[OK] Label Studio is already installed")

    # Paths
    data_dir = PROJECT_ROOT / "data"
    image_dir = data_dir / "test_images"

    # VLM annotation files
    train_json = data_dir / "vlm_annotations_train_filtered.json"
    val_json = data_dir / "vlm_annotations_val_filtered.json"

    # Output directory for Label Studio
    ls_dir = data_dir / "label_studio"
    ls_dir.mkdir(exist_ok=True)

    # Convert COCO to Label Studio format
    tasks = []

    if train_json.exists():
        train_tasks = convert_coco_to_label_studio(
            train_json,
            image_dir,
            ls_dir / "tasks_train.json"
        )
        tasks.extend(train_tasks)

    if val_json.exists():
        val_tasks = convert_coco_to_label_studio(
            val_json,
            image_dir,
            ls_dir / "tasks_val.json"
        )
        tasks.extend(val_tasks)

    # Merge all tasks
    all_tasks_path = ls_dir / "tasks_all.json"
    with open(all_tasks_path, 'w', encoding='utf-8') as f:
        json.dump(tasks, f, indent=2)

    print(f"\n[OK] Total tasks: {len(tasks)} images")
    print(f"[OK] Merged tasks saved to: {all_tasks_path}")

    # Create label config
    config_path = ls_dir / "label_config.xml"
    create_label_config(config_path)

    # Create guidelines
    guidelines_path = PROJECT_ROOT / "docs" / "ANNOTATION_GUIDELINES.md"
    create_annotation_guidelines(guidelines_path)

    # Instructions
    print("\n" + "="*80)
    print("SETUP COMPLETE!")
    print("="*80)

    print(f"\n=== Next Steps ===\n")

    print("1. Start Label Studio:")
    print("   label-studio start")
    print()

    print("2. Open browser to: http://localhost:8080")
    print()

    print("3. Create a new project:")
    print("   - Click 'Create Project'")
    print("   - Name: 'Comic Defect Annotation Review'")
    print()

    print("4. Import labeling config:")
    print(f"   - Go to Settings > Labeling Interface")
    print(f"   - Click 'Code' tab")
    print(f"   - Paste contents from: {config_path}")
    print()

    print("5. Import tasks:")
    print(f"   - Go to project dashboard")
    print(f"   - Click 'Import'")
    print(f"   - Upload: {all_tasks_path}")
    print()

    print("6. Configure local file serving:")
    print("   - In project settings, enable 'Treat URLs as local files'")
    print(f"   - Set local storage: {image_dir}")
    print()

    print("7. Start annotating!")
    print("   - Review VLM predictions (shown in orange)")
    print("   - Correct bboxes, add missed defects, delete false positives")
    print()

    print(f"8. Read annotation guidelines: {guidelines_path}")
    print()

    print("9. Export corrected annotations when done:")
    print("   - Project > Export")
    print("   - Format: JSON")
    print("   - Save to data/label_studio/annotations_corrected.json")
    print()

    print("="*80)
    print(f"Total images to review: {len(tasks)}")
    print("Estimated time: 2-5 minutes per image")
    print(f"Total time needed: {len(tasks) * 2 // 60} - {len(tasks) * 5 // 60} hours")
    print("="*80)


if __name__ == "__main__":
    main()
