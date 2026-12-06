"""
Generate a detailed report of VLM defect annotations for review.

Creates both a markdown report and a CSV for easy review of detected defects.
"""

import json
from pathlib import Path
from collections import defaultdict
from datetime import datetime


def generate_report(
    annotations_file: Path = Path("data/vlm_annotations_v1.json"),
    output_dir: Path = Path("data/reports")
):
    """Generate a detailed report of VLM annotations."""
    
    print("="*70)
    print("VLM ANNOTATION REPORT GENERATOR")
    print("="*70)
    
    # Load annotations
    with open(annotations_file, 'r') as f:
        coco = json.load(f)
    
    print(f"\nLoaded {len(coco['images'])} images, {len(coco['annotations'])} annotations")
    
    # Build lookup tables
    categories = {c['id']: c['name'] for c in coco['categories']}
    images_by_id = {img['id']: img for img in coco['images']}
    
    # Group annotations by image
    annotations_by_image = defaultdict(list)
    for anno in coco['annotations']:
        annotations_by_image[anno['image_id']].append(anno)
    
    # Separate images with and without defects
    images_with_defects = []
    images_without_defects = []
    
    for img in coco['images']:
        img_id = img['id']
        annos = annotations_by_image.get(img_id, [])
        if annos:
            images_with_defects.append((img, annos))
        else:
            images_without_defects.append(img)
    
    # Sort by number of defects (descending)
    images_with_defects.sort(key=lambda x: -len(x[1]))
    
    # Count defects by type
    defect_counts = defaultdict(int)
    severity_sum = defaultdict(float)
    for anno in coco['annotations']:
        cat_name = categories[anno['category_id']]
        defect_counts[cat_name] += 1
        severity_sum[cat_name] += anno.get('attributes', {}).get('severity', 5)
    
    # Generate markdown report
    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / f"vlm_annotation_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md"
    
    with open(report_path, 'w', encoding='utf-8') as f:
        f.write("# VLM Annotation Report\n\n")
        f.write(f"**Generated:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n")
        f.write(f"**Source:** `{annotations_file}`\n\n")
        
        # Summary statistics
        f.write("## Summary\n\n")
        f.write(f"| Metric | Value |\n")
        f.write(f"|--------|-------|\n")
        f.write(f"| Total Images | {len(coco['images'])} |\n")
        f.write(f"| Images WITH Defects | {len(images_with_defects)} |\n")
        f.write(f"| Images WITHOUT Defects | {len(images_without_defects)} |\n")
        f.write(f"| Total Defects Found | {len(coco['annotations'])} |\n")
        f.write(f"| Avg Defects/Image (with defects) | {len(coco['annotations'])/max(len(images_with_defects),1):.1f} |\n")
        f.write(f"| Detection Rate | {100*len(images_with_defects)/max(len(coco['images']),1):.1f}% |\n\n")
        
        # Defect breakdown
        f.write("## Defect Type Breakdown\n\n")
        f.write("| Defect Type | Count | Avg Severity |\n")
        f.write("|-------------|-------|-------------|\n")
        for defect_type, count in sorted(defect_counts.items(), key=lambda x: -x[1]):
            avg_sev = severity_sum[defect_type] / count if count > 0 else 0
            f.write(f"| {defect_type} | {count} | {avg_sev:.1f}/10 |\n")
        f.write("\n")
        
        # Images with defects (detailed)
        f.write("## Images WITH Defects (for review)\n\n")
        f.write("Review these images to verify VLM accuracy:\n\n")
        
        for img, annos in images_with_defects:
            f.write(f"### {img['file_name']}\n\n")
            f.write(f"- **Size:** {img['width']}x{img['height']}\n")
            f.write(f"- **Defects Found:** {len(annos)}\n\n")
            
            f.write("| # | Type | BBox | Severity | Description |\n")
            f.write("|---|------|------|----------|-------------|\n")
            
            for i, anno in enumerate(annos, 1):
                cat_name = categories[anno['category_id']]
                bbox = anno.get('bbox', [0,0,0,0])
                attrs = anno.get('attributes', {})
                severity = attrs.get('severity', '?')
                desc = attrs.get('description', 'N/A')[:50]  # Truncate long descriptions
                f.write(f"| {i} | {cat_name} | [{bbox[0]:.0f},{bbox[1]:.0f},{bbox[2]:.0f},{bbox[3]:.0f}] | {severity}/10 | {desc} |\n")
            
            f.write("\n---\n\n")
        
        # Images without defects (just list)
        f.write("## Images WITHOUT Defects\n\n")
        f.write(f"The following {len(images_without_defects)} images had no defects detected:\n\n")
        
        # Group by first letter for readability
        for img in sorted(images_without_defects, key=lambda x: x['file_name']):
            f.write(f"- {img['file_name']}\n")
    
    print(f"\n[OK] Report saved to: {report_path}")
    
    # Also generate CSV for easy filtering
    csv_path = output_dir / f"vlm_annotations_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    
    with open(csv_path, 'w', encoding='utf-8') as f:
        f.write("image_file,image_id,defect_type,bbox_x,bbox_y,bbox_w,bbox_h,severity,description\n")
        
        for anno in coco['annotations']:
            img = images_by_id.get(anno['image_id'], {})
            cat_name = categories[anno['category_id']]
            bbox = anno.get('bbox', [0,0,0,0])
            attrs = anno.get('attributes', {})
            severity = attrs.get('severity', '')
            desc = attrs.get('description', '').replace('"', "'").replace(',', ';')
            
            f.write(f'"{img.get("file_name", "")}","{anno["image_id"]}","{cat_name}",')
            f.write(f'{bbox[0]},{bbox[1]},{bbox[2]},{bbox[3]},{severity},"{desc}"\n')
    
    print(f"[OK] CSV saved to: {csv_path}")
    
    # Print summary to console
    print("\n" + "="*70)
    print("SUMMARY")
    print("="*70)
    print(f"\nTotal images: {len(coco['images'])}")
    print(f"Images with defects: {len(images_with_defects)} ({100*len(images_with_defects)/len(coco['images']):.1f}%)")
    print(f"Total defects: {len(coco['annotations'])}")
    
    print("\nDefect breakdown:")
    for defect_type, count in sorted(defect_counts.items(), key=lambda x: -x[1]):
        avg_sev = severity_sum[defect_type] / count if count > 0 else 0
        print(f"  {defect_type:20s}: {count:3d} (avg severity: {avg_sev:.1f})")
    
    print("\nTop 10 images with most defects:")
    for img, annos in images_with_defects[:10]:
        defect_types = [categories[a['category_id']] for a in annos]
        print(f"  {img['file_name'][:40]:40s} - {len(annos)} defects: {', '.join(defect_types)}")
    
    return report_path, csv_path


if __name__ == "__main__":
    import argparse
    
    parser = argparse.ArgumentParser(description="Generate VLM annotation report")
    parser.add_argument("--input", type=str, default="data/vlm_annotations_v1.json",
                        help="Input COCO annotations file")
    parser.add_argument("--output-dir", type=str, default="data/reports",
                        help="Output directory for reports")
    
    args = parser.parse_args()
    
    generate_report(
        annotations_file=Path(args.input),
        output_dir=Path(args.output_dir)
    )
