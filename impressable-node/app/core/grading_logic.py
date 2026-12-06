import hashlib
import random
import uuid
import warnings
from typing import List, Optional, Tuple

from app.models.analysis import AnalysisResult, Defect

# Constants
GRADE_BANDS = [
    "0.5",
    "1.0",
    "1.5",
    "1.8",
    "2.0",
    "2.5",
    "3.0",
    "3.5",
    "4.0",
    "4.5",
    "5.0",
    "5.5",
    "6.0",
    "6.5",
    "7.0",
    "7.5",
    "8.0",
    "8.5",
    "9.0",
    "9.2",
    "9.4",
    "9.6",
    "9.8",
    "10.0",
]

GRADING_RUBRIC = """
9.8 (Near Mint/Mint): Nearly perfect. Negligible handling defects. White pages.
9.0 (Very Fine/Near Mint): Very minor defects. 1-2 tiny spine ticks (<1/16"). Flat cover.
8.0 (Very Fine): Minor handling wear. A few spine ticks. Corners may be slightly blunted.
6.0 (Fine): Moderate wear. Some creases/ticks. No major tears or soil.
4.0 (Very Good): Significant wear. Creases, fading, minor tears. Complete.
2.0 (Good): Heavy wear. Major creases, soiling, small pieces missing.
"""

EXAMPLE_JSON = """
{
    "current_grade": "9.2",
    "potential_grade": "9.6",
    "page_quality": "white",
    "comic_name": "Amazing Spider-Man",
    "issue_number": "129",
    "publication_year": "1974",
    "publisher": "Marvel",
    "variant_type": null,
    "defects": [
        {
            "type": "spine_tick",
            "severity": "minor",
            "description": "Tiny color-breaking tick on spine",
            "bbox": [50, 200, 80, 210],
            "pressable": false,
            "cleanable": false
        }
    ]
}
"""


def _seeded_random_from_image(image_bytes: bytes) -> random.Random:
    """Create a deterministic RNG seeded by the image content."""
    # Hash the image bytes to get a stable seed
    digest = hashlib.sha256(image_bytes).hexdigest()
    # Use a portion of the digest as an integer seed
    seed = int(digest[:16], 16)
    return random.Random(seed)


def get_prompt_for_role(role: str, region_context: Optional[str] = None) -> str:
    common_instructions = f"""
    You are an Expert Comic Book Grader (CGC/CBCS standard).
    Use this grading scale:
    {GRADING_RUBRIC}
    
    Example Output format:
    {EXAMPLE_JSON}
    """

    BBOX_INSTRUCTIONS = """
    Bounding boxes:
    - bbox is [x1,y1,x2,y2] with INTEGER values in [0,1000]
    - x is relative to image width, y is relative to image height
    - coordinates are relative to the image you are viewing (full image or this quadrant crop)
    """

    context_str = ""
    if region_context:
        key = region_context.lower().strip()
        if key in {"tl", "tr", "bl", "br"}:
            context_str = (
                f"You are analyzing ONLY the {key.upper()} QUADRANT crop of the image. "
            )
        else:
            context_str = f"You are analyzing ONLY the {key.upper().replace('_',' ')} REGION crop of the image. "
        context_str += "Report ONLY defects visible inside this crop. Do not infer defects outside it."

    if role == "front_cover":
        return f"""
        {common_instructions}
        
        Analyze this comic book FRONT COVER.
        {context_str}
        
        ROLE: You are a hostile, hyper-critical grader. Your job is to DEVALUE this book.
        Assume the book is damaged until proven mint. 
        
        INSTRUCTION:
        1. FIRST, READ ALL VISIBLE TEXT on the cover to identify the comic:
           - "comic_name": The SERIES TITLE (e.g. "Amazing Spider-Man", "Batman", "X-Men")
             Look at the TOP of the cover, in large stylized lettering.
           - "issue_number": The ISSUE NUMBER (e.g. "129", "1", "500")
             Usually near the title, often with "#" prefix, or in corner box.
           - "publication_year": The YEAR (e.g. "1974", "2020")
             Check indicia, corner box, or barcode area. Estimate from art style if not visible.
           - Also look for PUBLISHER (Marvel, DC, Image) and any VARIANT text (Virgin, Facsimile, Reprint).
           
        2. SECOND, scan the image for ANY visual anomaly: white lines, bends, ticks, soft corners, dirt.
        3. THIRD, map these to the defect JSON structure.
        
        LOOK SPECIFICALLY FOR:
        - Spine Ticks: Tiny stress lines breaking color perpendicular to the spine.
        - Color-Breaking Creases: White lines where ink has cracked due to folding.
        - Corner Blunting: Soft, rounded, or "crunched" corners.
        - Surface Impressions: Indentations visible in the light.
        
        DEFECT DEFINITIONS:
        - Crease: "linear fold; long continuous line; may have highlight/shadow; not spot clusters."
        - Foxing: "many small brown/orange dots or blotches; speckled; usually near edges; not a continuous line."
        - If unsure between crease and foxing: prefer soil/stain (less wrong than calling everything a crease).
        
        CONSTRAINTS:
        - Report EVERY flaw, even if minor.
        - Precision: bounding boxes must be accurate.
        - If you see a line that might be a crease, report it as a crease.
        
        BOUNDING BOX CONTRACT:
        - Provide bbox as [x1, y1, x2, y2] INTEGER values in [0,1000]
        - x is relative to image width, y is relative to image height
        - coordinates are relative to the image you are currently viewing (this crop)

        SCAN ORDER (do not skip):
        1) left edge / spine (top→bottom)
        2) bottom edge (left→right)
        3) right edge (bottom→top)
        4) interior surface
        
        {BBOX_INSTRUCTIONS}
        
        IMPORTANT: For each defect, you MUST:
        1. determine if it breaks color ("color_break": true/false).
        2. assign "severity": "minor" (barely visible), "moderate" (obvious), "major" (significant damage), or "severe" (catastrophic).
        
        - White lines across ink = color break (true).
        - Indentations without ink loss = no color break (false).
        
        Return ONLY valid JSON matching the structure above.
        """
    elif role == "back_cover":
        return f"""
        {common_instructions}
        
        Analyze this comic book BACK COVER.
        {context_str}
        
        CRITICAL INSTRUCTION: Be EXTREMELY STRICT.
        
        Scan for these specific defects:
        1. Soiling/Dirt: Look for dark smudges or dirt on the white background.
        2. Foxing: Look for reddish-brown aging spots.
        3. Tears/Folds: Check edges and corners for damage.
        
        NEGATIVE CONSTRAINTS:
        - Do NOT hallucinate defects.
        - Do NOT guess Page Quality.
        - JSON ONLY.
        
        {BBOX_INSTRUCTIONS}
        
        For each defect:
        - estimate if it is CLEANABLE (dirt, foxing) or PRESSABLE.
        - assign "severity": "minor", "moderate", "major", or "severe".
        - Provide bounding boxes [x1, y1, x2, y2] on a 0-1000 scale.
        
        Return ONLY valid JSON matching the structure above.
        """
    elif role == "interior_page":
        return f"""
        {common_instructions}
        
        Analyze this comic book INTERIOR PAGE.
        
        Focus specifically on:
        1. PAGE QUALITY: Determine the color (white, off-white, cream, tan, brittle).
        2. Tears/Cuts: Any rips or missing coupons?
        3. Stains: Any oil or water stains?
        
        IGNORE spine ticks or cover defects. This is an internal page.
        
        Return ONLY valid JSON matching the structure above.
        """
    elif role == "staples_centerfold":
        return f"""
        {common_instructions}
        
        Analyze this comic book CENTERFOLD / STAPLES.
        
        Focus specifically on:
        1. STAPLES: Are they rusty? Shiny? Missing?
        2. Centerfold: Is it detached?
        3. Paper Color: Check the page quality here too.
        
        Return ONLY valid JSON matching the structure above.
        """
    elif role == "refiner":
        return """
        Analyze this small crop of a potential comic book defect.
        
        Task: Classify the CENTRAL visual anomaly.
        
        Allowed Types:
        - "crease" (continuous line, fold)
        - "foxing" (spotted, brown/orange dots)
        - "soiling" (dirt, stain, smudge)
        - "edge_wear" (chipping, abrasion at edge)
        - "spine_tick" (small stress line perpendicular to edge)
        - "unknown" (if unclear)

        Definitions:
        - Crease: linear fold; long continuous line; may have highlight/shadow; NOT speckled.
        - Foxing: many small brown/orange dots or blotches; "salt-and-pepper" texture; often clustered near edges.
        - Edge Wear: damage aligned with the cut edge; fraying/chipping/paper loss at boundary.
        - Soiling: smudgy/patchy discoloration; less dot-like than foxing.
        
        NEGATIVE CONSTRAINT:
        - IGNORE printed artwork lines (e.g. motion lines, diagonal beams). Those are crisp and intentional.
        
        Return JSON:
        {
            "defects": [
                {
                    "type": "crease", // or other type
                    "confidence": 0.95,
                    "description": "short description"
                }
            ]
        }
        """
    else:
        return f"""
        {common_instructions}
        
        Analyze this comic book image. Identify defects and estimate grade.
        Return ONLY valid JSON matching the structure above.
        """


def calculate_iou(box1: list[float], box2: list[float]) -> float:
    """Calculate Intersection over Union (IoU) between two bounding boxes [x1, y1, x2, y2]."""
    x1_1, y1_1, x2_1, y2_1 = box1
    x1_2, y1_2, x2_2, y2_2 = box2

    # Intersection
    xi1 = max(x1_1, x1_2)
    yi1 = max(y1_1, y1_2)
    xi2 = min(x2_1, x2_2)
    yi2 = min(y2_1, y2_2)

    inter_area = max(0, xi2 - xi1) * max(0, yi2 - yi1)

    # Union
    box1_area = (x2_1 - x1_1) * (y2_1 - y1_1)
    box2_area = (x2_2 - x1_2) * (y2_2 - y1_2)
    union_area = box1_area + box2_area - inter_area

    if union_area == 0:
        return 0.0

    return inter_area / union_area


def calculate_grade_from_defects(defects: List[Defect]) -> Tuple[str, str, dict]:
    """
    Calculate grade based on defects with GATING Logic.
    Returns: (current_grade, potential_grade, explanation_dict)

    .. deprecated::
        Use CIL pipeline instead: DefectMapper.map_detections() →
        compute_grade_from_profile(). See combine_grades.py for example.
    """
    warnings.warn(
        "calculate_grade_from_defects() is deprecated. "
        "Use CIL pipeline (DefectMapper + compute_grade_from_profile) instead.",
        DeprecationWarning,
        stacklevel=2,
    )
    # 1. Base Score (10.0)
    current_score = 10.0
    potential_score = 10.0

    # 2. Define Caps (Gating) & Sort Defects
    # Sort defects by severity (Severe -> Minor) so biggest hits land first.
    # This ensures "minor" defects are the ones subject to the <9.0 penalty multiplier if they come later.
    def severity_score(d):
        s = d.severity.lower() if d.severity else "moderate"
        if s in ["critical", "severe"]:
            return 3
        if s in ["major"]:
            return 2
        if s in ["moderate"]:
            return 1
        return 0

    sorted_defects = sorted(defects, key=severity_score, reverse=True)

    caps = []

    for d in sorted_defects:
        deduction = 0.0
        fixable = False

        # Severity Mapping: "minor"->Light, "moderate"->Moderate, "major"/"severe"->Severe
        # Default to MODERATE if unspecified, to avoid under-grading hidden defects.
        sev = d.severity.lower() if d.severity else "moderate"
        is_severe = sev in ["major", "severe", "critical"]
        is_moderate = sev == "moderate"

        # Structural-spine signal: spine_stress folded in former spine_split.
        # When the VLM/depth pass labels a spine_stress defect as structural
        # (depth_assessment == "structural" or pressing_difficulty == "impossible"),
        # apply the harsher structural-separation deductions instead of the
        # cosmetic crease/bend logic.
        is_structural_spine = (
            d.type == "spine_stress"
            and (
                getattr(d, "depth_assessment", None) == "structural"
                or getattr(d, "pressing_difficulty", None) == "impossible"
            )
        )

        # 1. CREASES & BENDS (YOLO: crease_bend, spine_stress non-structural)
        if d.type in ["crease", "bend", "crease_bend"] or (
            d.type == "spine_stress" and not is_structural_spine
        ):
            if not d.color_break:
                if is_severe:
                    deduction = 0.4
                elif is_moderate:
                    deduction = 0.2
                else:
                    deduction = 0.1
                fixable = True
            else:
                if is_severe:
                    deduction = 1.0
                elif is_moderate:
                    deduction = 0.5
                else:
                    deduction = 0.3
                fixable = False

        # 2. DISTORTION / WATER DAMAGE (YOLO: water_damage)
        elif d.type in ["ripple", "warping", "spine_roll", "distortion", "water_damage"]:
            fixable = True
            if d.type == "spine_roll":
                if is_severe:
                    deduction = 1.0
                elif is_moderate:
                    deduction = 0.6
                else:
                    deduction = 0.3
            else:
                if is_severe:
                    deduction = 0.7
                elif is_moderate:
                    deduction = 0.4
                else:
                    deduction = 0.2

        # 3. TEARS & MISSING PARTS (YOLO: tear_chip, missing_piece)
        elif d.type in ["missing_piece", "chip", "tear", "tear_chip"]:
            fixable = False
            if d.type == "missing_piece":
                if is_severe:
                    deduction = 4.0
                elif is_moderate:
                    deduction = 1.0
                else:
                    deduction = 0.5
                caps.append(("missing_piece", 4.0 if is_severe else 8.0))
            else:
                # tear, chip, tear_chip
                if is_severe:
                    deduction = 1.0
                elif is_moderate:
                    deduction = 0.6
                else:
                    deduction = 0.3
                caps.append(("tear", 6.0 if is_severe else 9.0))

        # 4. STAINS (YOLO: stain, foxing)
        elif d.type in [
            "stain", "soiling", "foxing", "dirt", "fingerprint",
            "water_stain", "rust",
        ]:
            if d.type in ["water_stain", "rust", "mold"]:
                fixable = False
                if is_severe:
                    deduction = 3.0
                elif is_moderate:
                    deduction = 1.5
                else:
                    deduction = 0.5
            elif d.type == "foxing":
                if is_severe:
                    deduction = 2.0
                elif is_moderate:
                    deduction = 1.0
                else:
                    deduction = 0.5
                # Foxing is oxidation — only minor/negligible might be
                # cleaned; moderate/severe foxing is permanent
                fixable = not (is_severe or is_moderate)
            else:
                if is_severe:
                    deduction = 1.0
                elif is_moderate:
                    deduction = 0.5
                else:
                    deduction = 0.2
                # Stains: light soiling can be cleaned, but moderate/severe
                # stains are permanent
                fixable = not (is_severe or is_moderate)

        # 5. CORNER WEAR (YOLO: corner_wear)
        elif d.type == "corner_wear":
            fixable = False
            if is_severe:
                deduction = 0.5
            elif is_moderate:
                deduction = 0.3
            else:
                deduction = 0.1

        # 6. SURFACE WEAR (YOLO: surface_wear)
        elif d.type == "surface_wear":
            fixable = False
            if is_severe:
                deduction = 1.0
            elif is_moderate:
                deduction = 0.5
            else:
                deduction = 0.2

        # 7. WRITING / MARKINGS (YOLO: writing_marking)
        elif d.type == "writing_marking":
            fixable = False
            if is_severe:
                deduction = 2.5
            elif is_moderate:
                deduction = 1.0
            else:
                deduction = 0.5
            caps.append(("writing_marking", 6.0 if is_severe else 8.0))

        # 8. TAPE (YOLO: tape — tape, tape stain, sticker, residue)
        elif d.type == "tape":
            fixable = False
            if is_severe:
                deduction = 3.0
            elif is_moderate:
                deduction = 1.5
            else:
                deduction = 1.0
            # Tape is a restoration flag — CGC caps grade significantly
            caps.append(("tape", 4.0 if is_severe else 6.0))

        # 9. STRUCTURAL SPINE (folded former spine_split into spine_stress)
        elif is_structural_spine:
            fixable = False
            if is_severe:
                deduction = 4.0
            elif is_moderate:
                deduction = 2.5
            else:
                deduction = 1.5
            caps.append(("spine_stress", 4.0 if is_severe else 7.5))

        # 11. DETACHED COVER (YOLO: detached_cover)
        elif d.type == "detached_cover":
            fixable = False
            if is_severe:
                deduction = 4.0
            elif is_moderate:
                deduction = 2.5
            else:
                deduction = 2.5
            caps.append(("detached_cover", 2.0 if is_severe else 4.0))

        # 12. COLOR FADING / TANNING (YOLO: color_fading)
        elif d.type in ["color_fading", "tanning"]:
            fixable = False
            if is_severe:
                deduction = 1.5
            elif is_moderate:
                deduction = 0.7
            else:
                deduction = 0.3

        # 13. STAPLE ISSUES (YOLO: staple_issue — rust, missing, recessed)
        elif d.type == "staple_issue":
            fixable = False
            if is_severe:
                deduction = 3.0
            elif is_moderate:
                deduction = 1.5
            else:
                deduction = 0.5
            # CGC staple rust caps: light→9.0, moderate→7.5, heavy→5.0
            if is_severe:
                caps.append(("staple_issue", 5.0))
            elif is_moderate:
                caps.append(("staple_issue", 7.5))
            else:
                caps.append(("staple_issue", 9.0))

        # 14. SPINE TICKS (fine-grained VLM type)
        elif d.type == "spine_tick":
            count_factor = 3.0 if is_severe else (2.0 if is_moderate else 1.0)
            base = 0.2 if d.color_break else 0.1
            deduction = base * count_factor
            fixable = not d.color_break

        elif d.type == "unknown":
            deduction = 0.2

        else:
            # Generic fallback
            deduction = 0.2

        # DYNAMIC SCALING:
        # If we are already below 9.0, deductions become heavier (min 0.5 per defect steps).
        if current_score <= 9.0:
            deduction = max(deduction, 0.5)

        current_score -= deduction

        # Potential grade: represents grade AFTER pressing/cleaning.
        # - Non-fixable defects: full deduction (defect remains)
        # - Fixable + minor/negligible: no deduction (fully correctable)
        # - Fixable + moderate: 25% of deduction (residual visible)
        # - Fixable + severe/major: 50% of deduction (pressing helps but
        #   doesn't eliminate — creases leave memory, pressed spines still
        #   show stress marks)
        is_fixable = fixable or d.pressability != "none" or d.fix_method_category == "cleaning"

        if is_fixable:
            # Even fixable defects leave residual damage at higher severity
            if is_severe:
                residual = deduction * 0.50
            elif is_moderate:
                residual = deduction * 0.25
            else:
                residual = 0.0  # Minor/negligible: fully correctable
            if potential_score <= 9.0:
                residual = max(residual, 0.25) if residual > 0 else 0.0
            potential_score -= residual
        else:
            # Non-fixable: full deduction to potential
            if potential_score <= 9.0:
                deduction = max(deduction, 0.5)
            potential_score -= deduction

    # 3. Apply Low Grade Gating Logic for 'Major' accumulations
    # If score drops below X, ensure it doesn't float too high?
    # Actually just simple subtraction works for accumulation,
    # but specific defects should CAP the grade.

    current_cap = 10.0
    cap_reason = "none"

    for reason, max_grade in caps:
        if max_grade < current_cap:
            current_cap = max_grade
            cap_reason = reason

    # Apply Cap — caps from non-fixable defects also limit potential
    # (tape, writing, spine_split, detached_cover can't be pressed away)
    final_score = min(current_score, current_cap)
    potential_score = min(potential_score, current_cap)

    # Bottom out at 0.5
    final_score = max(0.5, final_score)
    potential_score = max(0.5, potential_score)

    # Helper to snap to nearest band
    def snap(val):
        valid_grades = sorted([float(g) for g in GRADE_BANDS], reverse=True)
        return min(valid_grades, key=lambda x: abs(x - val))

    final_grade = snap(final_score)
    final_potential = snap(potential_score)

    # Ensure potential >= current
    if final_potential < final_grade:
        final_potential = final_grade

    return (
        str(final_grade),
        str(final_potential),
        {
            "calculated_score": round(final_score, 2),
            "cap_applied": current_cap < 10.0,
            "cap_reason": cap_reason,
            "cap_value": current_cap,
        },
    )


def aggregate_results(results: List[AnalysisResult]) -> AnalysisResult:
    """
    Aggregate multiple analysis results (Ensemble Grading).
    - Grade: Average and round.
    - Defects: IoU clustering + Majority Vote (>= 2/3).
    - Page Quality: Majority Vote.
    """
    if not results:
        return None

    # 1. We will recalculate grades at the end using the merged defects list.
    # So we skip the averaging step essentially, or use it as a fallback.
    pass

    # 2. Cluster Defects
    all_defects = []
    for r in results:
        all_defects.extend(r.defects)

    clusters = []
    processed_ids = set()

    for i, d1 in enumerate(all_defects):
        if i in processed_ids:
            continue

        cluster = [d1]
        processed_ids.add(i)

        for j, d2 in enumerate(all_defects):
            if j in processed_ids:
                continue

            # Match if same type and IoU > 0.25
            if d1.type == d2.type:
                iou = calculate_iou(d1.bbox, d2.bbox)
                if iou > 0.25:
                    cluster.append(d2)
                    processed_ids.add(j)

        clusters.append(cluster)

    # 3. Filter and Merge Clusters
    final_defects = []
    min_votes = 2 if len(results) >= 3 else 1  # Majority rule if N>=3

    for cluster in clusters:
        if len(cluster) < min_votes:
            continue

        # Merge logic
        base_defect = cluster[0]

        # Average bbox
        avg_bbox = [0.0, 0.0, 0.0, 0.0]
        for d in cluster:
            for k in range(4):
                avg_bbox[k] += d.bbox[k]
        avg_bbox = [c / len(cluster) for c in avg_bbox]

        # Merge attributes
        is_pressable = any(d.pressability in ["high", "medium"] for d in cluster)
        is_cleanable = any(d.fix_method_category == "cleaning" for d in cluster)

        pressability = "high" if is_pressable else "none"
        fix_method = (
            "cleaning"
            if is_cleanable
            else ("standard_dry_press" if is_pressable else "none")
        )
        if is_cleanable:
            pressability = "none"

        final_defects.append(
            Defect(
                id=str(uuid.uuid4()),
                type=base_defect.type,
                # Handle source/roi if present
                roi_region=getattr(base_defect, "roi_region", None),
                source=getattr(base_defect, "source", None),
                color_break=base_defect.color_break,
                pressability=pressability,
                fix_method_category=fix_method,
                safety_level=base_defect.safety_level,
                severity=base_defect.severity if base_defect.severity else "moderate",
                expected_grade_delta_min=base_defect.expected_grade_delta_min,
                expected_grade_delta_max=base_defect.expected_grade_delta_max,
                bbox=avg_bbox,
                confidence=0.95,  # Boost confidence for confirmed defects
            )
        )

    # 4. Page Quality Vote
    pq_counts = {}
    for r in results:
        if r.page_quality:
            pq_counts[r.page_quality] = pq_counts.get(r.page_quality, 0) + 1

    final_pq = results[0].page_quality
    if pq_counts:
        final_pq = max(pq_counts, key=pq_counts.get)

    # 5. Calculate Final Grade via CIL pipeline
    from app.core.combine_grades import defect_to_sahi_detection
    from app.core.condition_grading import compute_grade_from_profile
    from app.core.defect_mapper import get_defect_mapper

    mapper = get_defect_mapper()
    sahi_dets = [defect_to_sahi_detection(d) for d in final_defects]
    profile, _evidence = mapper.map_detections(sahi_dets)
    grade_result = compute_grade_from_profile(profile)

    return AnalysisResult(
        current_grade=grade_result.current_grade_str,
        potential_grade=grade_result.potential_grade_str,
        defects=final_defects,
        page_quality=final_pq,
        comic_name=results[0].comic_name,
        issue_number=results[0].issue_number,
        publication_year=results[0].publication_year,
        roi={},
        mode="vision_ensemble",
        model_version=results[0].model_version,
        grading_meta=grade_result.to_dict(),
        confidence_score=grade_result.confidence_score,
        grade_range=list(grade_result.grade_range),
        dimension_scores=grade_result.dimension_scores,
    )
