"""
Visualize VLM annotations by drawing bounding boxes on images.

Creates annotated copies of images with defect bounding boxes for visual review.
"""

import json
from pathlib import Path
from datetime import datetime
from PIL import Image, ImageDraw, ImageFont


# Colors for different defect types
DEFECT_COLORS = {
    "spine_stress": "#FF6B6B",    # Red
    "corner_crease": "#4ECDC4",   # Teal
    "edge_chip": "#45B7D1",       # Blue
    "surface_crease": "#F7DC6F",  # Yellow
    "tear": "#E74C3C",            # Dark Red
    "default": "#95A5A6"          # Gray
}


def draw_annotations(
    annotations_file: Path = Path("data/vlm_annotations_v1.json"),
    images_dir: Path = Path("data/test_images"),
    output_dir: Path = Path("data/vlm_visualizations_review"),
    max_images: int = 50  # Limit to avoid generating too many
):
    """Draw bounding boxes on images for visual review."""
    
    print("="*70)
    print("VLM ANNOTATION VISUALIZER")
    print("="*70)
    
    # Load annotations
    with open(annotations_file, 'r') as f:
        coco = json.load(f)
    
    print(f"\nLoaded {len(coco['images'])} images, {len(coco['annotations'])} annotations")
    
    # Build lookup tables
    categories = {c['id']: c['name'] for c in coco['categories']}
    
    # Group annotations by image
    from collections import defaultdict
    annotations_by_image = defaultdict(list)
    for anno in coco['annotations']:
        annotations_by_image[anno['image_id']].append(anno)
    
    # Get images with defects
    images_with_defects = [
        img for img in coco['images'] 
        if img['id'] in annotations_by_image
    ]
    
    # Remove duplicates (by file_name)
    seen_files = set()
    unique_images = []
    for img in images_with_defects:
        if img['file_name'] not in seen_files:
            seen_files.add(img['file_name'])
            unique_images.append(img)
    
    images_with_defects = unique_images[:max_images]
    
    print(f"Found {len(images_with_defects)} unique images with defects (limiting to {max_images})")
    
    # Create output directory
    output_dir.mkdir(parents=True, exist_ok=True)
    
    # Try to get a font
    try:
        font = ImageFont.truetype("arial.ttf", 16)
        small_font = ImageFont.truetype("arial.ttf", 12)
    except:
        font = ImageFont.load_default()
        small_font = font
    
    processed = 0
    skipped = 0
    
    for img_info in images_with_defects:
        # Find image file
        image_path = images_dir / img_info['file_name']
        
        # Search recursively if not found
        if not image_path.exists():
            matches = list(images_dir.rglob(img_info['file_name']))
            if matches:
                image_path = matches[0]
            else:
                print(f"  [SKIP] Image not found: {img_info['file_name']}")
                skipped += 1
                continue
        
        print(f"\n[{processed+1}/{len(images_with_defects)}] Processing: {img_info['file_name']}")
        
        # Open image
        try:
            img = Image.open(image_path)
            draw = ImageDraw.Draw(img)
        except Exception as e:
            print(f"  [ERROR] Failed to open image: {e}")
            skipped += 1
            continue
        
        # Get annotations for this image
        annos = annotations_by_image.get(img_info['id'], [])
        
        # Draw each annotation
        for i, anno in enumerate(annos, 1):
            cat_name = categories.get(anno['category_id'], 'unknown')
            color = DEFECT_COLORS.get(cat_name, DEFECT_COLORS['default'])
            
            bbox = anno.get('bbox', [0, 0, 0, 0])
            x, y, w, h = bbox
            
            # Draw rectangle
            draw.rectangle(
                [(x, y), (x + w, y + h)],
                outline=color,
                width=3
            )
            
            # Draw label background
            severity = anno.get('attributes', {}).get('severity', '?')
            label = f"{i}. {cat_name} ({severity}/10)"
            
            # Get text size
            try:
                text_bbox = draw.textbbox((0, 0), label, font=small_font)
                text_w = text_bbox[2] - text_bbox[0]
                text_h = text_bbox[3] - text_bbox[1]
            except:
                text_w, text_h = len(label) * 7, 15
            
            # Draw label background
            label_y = max(0, y - text_h - 4)
            draw.rectangle(
                [(x, label_y), (x + text_w + 4, label_y + text_h + 4)],
                fill=color
            )
            
            # Draw label text
            draw.text((x + 2, label_y + 2), label, fill='white', font=small_font)
        
        # Add summary at bottom
        summary = f"Defects found: {len(annos)}"
        draw.rectangle([(0, img.height - 25), (200, img.height)], fill='black')
        draw.text((5, img.height - 22), summary, fill='white', font=font)
        
        # Save
        output_path = output_dir / f"annotated_{img_info['file_name']}"
        
        # Convert to RGB if necessary (for JPEG saving)
        if img.mode in ('RGBA', 'P'):
            img = img.convert('RGB')
        
        img.save(output_path, quality=95)
        print(f"  [OK] Saved: {output_path.name}")
        processed += 1
    
    print("\n" + "="*70)
    print("VISUALIZATION COMPLETE")
    print("="*70)
    print(f"\nProcessed: {processed} images")
    print(f"Skipped: {skipped} images")
    print(f"\nOutput directory: {output_dir}")
    print("\nLEGEND:")
    for defect_type, color in DEFECT_COLORS.items():
        if defect_type != 'default':
            print(f"  {defect_type:20s}: {color}")
    
    return output_dir


if __name__ == "__main__":
    import argparse
    
    parser = argparse.ArgumentParser(description="Visualize VLM annotations")
    parser.add_argument("--input", type=str, default="data/vlm_annotations_v1.json",
                        help="Input COCO annotations file")
    parser.add_argument("--images", type=str, default="data/test_images",
                        help="Directory containing source images")
    parser.add_argument("--output", type=str, default="data/vlm_visualizations_review",
                        help="Output directory for annotated images")
    parser.add_argument("--max", type=int, default=50,
                        help="Maximum number of images to process")
    
    args = parser.parse_args()
    
    draw_annotations(
        annotations_file=Path(args.input),
        images_dir=Path(args.images),
        output_dir=Path(args.output),
        max_images=args.max
    )
