"""
Premium VLM (Vision Language Model) service for Stage 3 of the premium pipeline.

Provides two levels of analysis:
  1. Per-defect: ROI crop + context -> severity, color_break, pressability, description
  2. Holistic: Full image + defect summary -> overall quality, missed defects, grade modifier

Uses the existing VisionClient transport (Ollama API with cloud VLM model).
Only VLM-verifies edge cases (confidence 0.3-0.7); high-confidence detections
use heuristic severity classification.

Graceful degradation: if VLM is unavailable or fails, falls back to
existing heuristic severity from classify_severity().
"""

import asyncio
import base64
import io
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from dataclasses import dataclass, field
from PIL import Image

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# VLM Telemetry — per-pipeline-run, no globals (concurrency-safe)
# ---------------------------------------------------------------------------

@dataclass
class VlmTelemetry:
    """Accumulates VLM cost/latency for a single pipeline run.

    Created by the caller (premium_pipeline.py), attached to the service
    via ``set_telemetry()``, read back after the run.  One source of truth
    for call counts so we never compute them twice in two layers.
    """
    call_count: int = 0              # total VLM inference calls
    escalated_count: int = 0         # defects that were VLM-verified
    total_ms: float = 0.0            # wall-clock VLM time (all calls)
    assess_defect_ms: float = 0.0    # per-stage breakdown
    assess_holistic_ms: float = 0.0
    page_quality_ms: float = 0.0
    capped: bool = False             # circuit breaker tripped?
    cap_reason: str = ""             # "call_count" | "latency_budget"

    def record_call(self, stage: str, elapsed_ms: float):
        """Record one VLM call with its stage and duration."""
        self.call_count += 1
        self.total_ms += elapsed_ms
        if stage == "assess_defect":
            self.assess_defect_ms += elapsed_ms
            self.escalated_count += 1
        elif stage == "assess_holistic":
            self.assess_holistic_ms += elapsed_ms
        elif stage == "page_quality":
            self.page_quality_ms += elapsed_ms


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

PER_DEFECT_PROMPT = """You are a comic book grading expert. Analyze this defect crop from a comic cover.

Defect type detected: {defect_type}
Detection confidence: {confidence:.0%}
Location: {location}
Size: {size_description}

Assess this defect and respond with ONLY a JSON object:
{{
  "severity": "negligible|minor|moderate|major|severe",
  "color_break": true/false,
  "pressable": true/false,
  "description": "Brief 1-sentence description of the defect",
  "confidence_adjustment": 0.0
}}

Rules:
- severity: Based on CGC grading standards. Consider size, depth, and impact on appearance.
- color_break: True if the defect has broken through the ink/color layer exposing white paper.
- pressable: True if professional pressing could reduce or eliminate this defect.
- description: What the defect looks like, its characteristics.
- confidence_adjustment: -0.2 to +0.2 adjustment to detection confidence (positive = more confident this IS the detected defect type, negative = less confident / might be misclassified).
"""

# Enriched prompt for bouncer-verified detections (mask + evidence packet available)
ENRICHED_DEFECT_PROMPT = """You are a comic book grading expert. Analyze this defect on a comic cover.

The image shows the defect region with a colored mask overlay highlighting the exact defect boundary.
Non-defect areas outside the mask are grayed out.

Detection evidence:
{evidence_json}

Assess this defect and respond with ONLY a JSON object:
{{
  "severity": "negligible|minor|moderate|major|severe",
  "color_break": true/false,
  "pressable": true/false,
  "description": "Brief 1-sentence description of the defect",
  "confidence_adjustment": 0.0
}}

IMPORTANT: Use the provided numeric evidence (defect_type, mask_area_pct, proximity_zones, defect_size_pct, normalized_center) as authoritative ground truth. Do not re-infer size, location, or proximity from pixels — the measurements are precise.

Rules:
- severity: Based on CGC grading standards. The mask overlay shows the exact extent of the defect — use it to judge depth and visual impact. Trust mask_area_pct for size.
- color_break: True if the defect has broken through the ink/color layer exposing white paper. Look carefully at the masked region.
- pressable: True if professional pressing could reduce or eliminate this defect (creases, bends, spine stress = yes; tears, stains, foxing = no).
- description: What the defect looks like and its characteristics, informed by the mask shape and provided metrics.
- confidence_adjustment: -0.2 to +0.2 adjustment to detection confidence. The mask quality score indicates segmentation quality — high scores mean the defect boundary is well-defined.
"""

# Specialized foxing prompt — distinguishes foxing from stain and print noise.
# Used when FOXING_AUDIT_MODE is enabled in premium_pipeline.
FOXING_VLM_PROMPT = """You are a comic book grading expert specializing in paper aging defects.

The image shows a region flagged as possible foxing with a colored mask overlay highlighting the suspect area.

Detection evidence:
{evidence_json}

CAREFULLY distinguish between:
1. **True foxing**: Small scattered brown/tan spots from fungal growth or iron oxidation in the paper. Appears as a speckled pattern, NOT ink or print artifacts. Spots are typically round or irregular, 1-5mm in diameter.
2. **Stain**: Larger, more uniform discoloration from liquid contact. Usually has defined edges and a single color tone.
3. **Print noise / halftone artifacts**: Regular dot patterns from the printing process. Look for consistent spacing and alignment with the printed artwork.
4. **Paper browning**: Uniform yellowing or browning across a larger area, not spotty.

Respond with ONLY a JSON object:
{{
  "severity": "negligible|minor|moderate|major|severe",
  "is_true_foxing": true/false,
  "foxing_subtype": "iron_oxide|fungal|ambiguous",
  "color_break": false,
  "pressable": false,
  "description": "Brief description distinguishing foxing from other paper conditions",
  "confidence_adjustment": 0.0,
  "alternative_classification": null
}}

Rules:
- Foxing is NEVER pressable and does NOT cause color breaks. If you see color breaks, this is likely a different defect type.
- alternative_classification: Set to "stain", "surface_wear", or "print_noise" if this is NOT true foxing. Set to null if it IS true foxing.
- confidence_adjustment: Positive if clearly foxing, negative if likely misclassified.
"""

DEPTH_SEVERITY_PROMPT = """You are a CGC-certified comic book grading expert. You are comparing TWO images of the SAME defect on a comic cover:

IMAGE 1 (LEFT/TOP): The defect viewed FLAT (straight-on).
IMAGE 2 (RIGHT/BOTTOM): The SAME area viewed at an ANGLE (~30°), revealing physical DEPTH.

Defect type: {defect_type}
Location: {location}

The angled shot reveals the TRUE physical severity — look for:
- SHADOWS and RIDGES that indicate depth of creases/bends
- SPINE ROLL visible as a curve/twist along the spine edge
- SURFACE IMPRESSIONS that catch light differently at angle
- MATERIAL LOSS at corners/edges visible as shadow behind the cover plane
- SEPARATION at spine indicating structural damage

Respond with ONLY a JSON object:
{{
  "severity": "negligible|minor|moderate|major|severe",
  "depth_assessment": "none|surface|shallow|deep|structural",
  "color_break": true/false,
  "pressable": true/false,
  "pressing_difficulty": "easy|moderate|difficult|impossible",
  "description": "Brief description including depth observation from angled view",
  "confidence": 0.0 to 1.0
}}

Severity guide based on DEPTH (from angled view):
- negligible: No visible depth at angle. Purely surface mark.
- minor: Very slight depth visible at angle. Shadow barely perceptible.
- moderate: Clear depth visible at angle. Definite ridge/shadow.
- major: Significant depth/displacement visible. Deep crease, material deformation.
- severe: Structural damage visible. Through-paper crease, spine separation, cover detachment.

Depth guide:
- none: No physical depth — surface mark only (dirt, ink transfer)
- surface: Barely perceptible depth — light impression
- shallow: Visible ridge but paper not fully deformed — pressable
- deep: Clear deformation, paper memory — partially pressable
- structural: Paper torn/separated — not pressable

Pressing difficulty:
- easy: Surface-level, responds well to pressing
- moderate: Shallow depth, pressing will reduce but not eliminate
- difficult: Deep crease/bend with paper memory, minimal improvement from pressing
- impossible: Structural damage (tears, missing pieces, spine issues) — pressing cannot fix

If the angled image is too straight-on or doesn't clearly show the defect area, set confidence to 0.3 and default severity to "moderate".
"""

DEPTH_SEVERITY_INSUFFICIENT_ANGLE_PROMPT = """The angled image does not provide sufficient angle to assess depth. Defaulting to moderate severity. User can adjust manually."""

PAGE_QUALITY_PROMPT = """You are a CGC-certified comic book grading expert. This image shows the centerfold or interior pages of a comic book.

Assess the paper quality by examining the color and condition of the visible interior pages. Compare against the CGC page quality standard:

- white: Bright white paper with no yellowing or discoloration whatsoever
- off-white: Very slight yellowing, barely perceptible, paper still appears mostly white
- cream: Noticeable yellowing, paper has a warm cream/ivory tone
- tan: Significant yellowing and browning, paper clearly aged
- brown: Heavy browning throughout, paper may feel brittle

Focus on the paper itself, not any printed ink or artwork. Look at margins, gutters between panels, and any exposed paper areas.

Respond with ONLY a JSON object:
{{
  "page_quality": "white|off-white|cream|tan|brown",
  "confidence": 0.0 to 1.0,
  "notes": "Brief description of paper condition observed"
}}
"""

HOLISTIC_PROMPT = """You are a CGC-certified comic book grading expert. Analyze this comic cover image.

Detected defects summary:
{defect_summary}

Total defects found: {defect_count}
Views analyzed: {views_analyzed}

Assess the overall condition and respond with ONLY a JSON object:
{{
  "overall_impression": "Brief 1-sentence overall condition description",
  "grade_modifier": -0.5 to +0.5,
  "missed_defects": ["list of defects visible but not detected"],
  "grade_confidence": 0.0 to 1.0
}}

Rules:
- overall_impression: CGC-style condition summary.
- grade_modifier: Adjust the computed grade. Positive = better than defects suggest (clean presentation despite defects). Negative = worse (defects compound, overall impression poor).
- missed_defects: Note any visible defects that weren't in the detection list. Use the class names: spine_stress, corner_wear, crease_bend, tear_chip, stain, foxing, surface_wear, writing_marking, tape, spine_issue, staple_detached, detached_cover, missing_piece, water_damage, color_fading, staple_issue.
- grade_confidence: How confident are you in the grading? 0.0 = very uncertain, 1.0 = very confident.
"""


# ---------------------------------------------------------------------------
# VLM Assessment Results
# ---------------------------------------------------------------------------

class DefectVLMAssessment:
    """VLM assessment for a single defect."""
    __slots__ = (
        "severity", "color_break", "pressable",
        "description", "confidence_adjustment",
        "alternative_classification",
    )

    def __init__(
        self,
        severity: Optional[str] = None,
        color_break: bool = False,
        pressable: bool = False,
        description: str = "",
        confidence_adjustment: float = 0.0,
        alternative_classification: Optional[str] = None,
    ):
        self.severity = severity
        self.color_break = color_break
        self.pressable = pressable
        self.description = description
        self.confidence_adjustment = confidence_adjustment
        self.alternative_classification = alternative_classification


class HolisticVLMAssessment:
    """VLM holistic assessment for the full comic."""
    __slots__ = (
        "overall_impression", "grade_modifier",
        "missed_defects", "grade_confidence",
    )

    def __init__(
        self,
        overall_impression: str = "",
        grade_modifier: float = 0.0,
        missed_defects: Optional[List[str]] = None,
        grade_confidence: float = 0.5,
    ):
        self.overall_impression = overall_impression
        self.grade_modifier = grade_modifier
        self.missed_defects = missed_defects or []
        self.grade_confidence = grade_confidence


# ---------------------------------------------------------------------------
# Premium VLM Service
# ---------------------------------------------------------------------------

class PremiumVLMService:
    """Stage 3: VLM-based judge/corrector and holistic analysis.

    Uses the existing VisionClient transport for inference. Premium overrides
    the generic quick-grade VLM with the model-role policy selected by the
    discovery harness: Gemini via OpenRouter as judge/corrector, while GPT-5
    mini remains the proposal-enhancement model in the upstream acquisition
    harness.
    Only processes edge-case detections (confidence 0.3-0.7) to minimize
    latency and cost. High-confidence detections use heuristic severity.
    """

    # Confidence range for VLM verification
    EDGE_CASE_LOW = 0.30
    EDGE_CASE_HIGH = 0.70

    # Wider range for bouncer-enriched detections (evidence quality is higher)
    BOUNCER_EDGE_CASE_HIGH = 0.85

    # Max concurrent VLM requests. Local Ollama serializes anyway (set low).
    # On AWS with cloud VLM API, set higher via VLM_CONCURRENCY env var.
    DEFAULT_CONCURRENCY = int(os.environ.get("VLM_CONCURRENCY", "4"))

    # ── Circuit breaker: prevents pathological images from nuking VLM spend ──
    # Per-image call cap: 9 total (reserves 1 for holistic → 8 defect calls).
    # SLO_VLM_CALLS_P95=9 accounts for the full cap.  Priority scorer
    # ensures capped images still get the most valuable defect calls.
    VLM_CALL_CAP = int(os.environ.get("VLM_CALL_CAP", "9"))
    VLM_GRADE_CAP_RESERVED_CALLS = int(os.environ.get("VLM_GRADE_CAP_RESERVED_CALLS", "4"))
    # Per-image latency budget (ms): stop escalating if cumulative VLM time exceeds.
    VLM_LATENCY_BUDGET_MS = float(os.environ.get("VLM_LATENCY_BUDGET_MS", "60000"))
    GRADE_CAP_CLASSES = {
        "detached_cover",
        "missing_piece",
        "spine_issue",
        "staple_detached",
        "tape",
        "water_damage",
        "staple_issue",
    }

    def __init__(self, vision_client=None):
        """
        Args:
            vision_client: Optional VisionClient instance. If None,
                          will attempt to create one from Settings.
        """
        self._client = vision_client
        self._available = None  # Lazy check
        self.call_count = 0  # Telemetry: total VLM inference calls (legacy counter)
        self._telemetry: Optional[VlmTelemetry] = None

    def set_telemetry(self, tel: VlmTelemetry):
        """Attach a per-run telemetry object. Call before run_stage3()."""
        self._telemetry = tel

    def set_cost_tracking(self, db=None, user_id=None, call_context=None):
        """Wire cost tracking into the underlying VisionClient.

        Call after is_available (which creates self._client) and before
        starting VLM calls so token usage is persisted to vlm_usage_log.
        """
        if self._client is not None and hasattr(self._client, "set_tracking_context"):
            self._client.set_tracking_context(db, user_id, call_context)

    def _record(self, stage: str, elapsed_ms: float):
        """Record a VLM call in both legacy counter and telemetry object."""
        self.call_count += 1
        if self._telemetry is not None:
            self._telemetry.record_call(stage, elapsed_ms)

    @property
    def is_available(self) -> bool:
        """Check if VLM service is available."""
        if self._available is None:
            if self._client is None:
                try:
                    from app.config import Settings
                    from app.services.vision_client import VisionClient
                    settings = Settings()
                    settings.vlm_provider = settings.premium_vlm_judge_provider
                    if settings.premium_vlm_judge_provider == "openrouter":
                        settings.openrouter_vlm_model = settings.premium_vlm_judge_model
                    elif settings.premium_vlm_judge_provider == "anthropic":
                        settings.anthropic_vision_model = settings.premium_vlm_judge_model
                    elif settings.premium_vlm_judge_provider == "ollama":
                        settings.vision_model_name = settings.premium_vlm_judge_model
                    self._client = VisionClient(settings)
                    self._available = self._client.enabled
                except Exception as e:
                    logger.warning("VLM service unavailable: %s", e)
                    self._available = False
            else:
                self._available = getattr(self._client, "enabled", True)
        return self._available

    def _should_vlm_verify(
        self,
        detection: Dict[str, Any],
        low_priority_count: int = 0,
    ) -> bool:
        """Determine if a detection needs VLM verification.

        Priority-aware routing (Option A):
          high   — M2F refined + quality passed → standard VLM range
          medium — critical override → standard VLM range
          low    — passthrough → stricter rules (higher conf floor, capped count)

        Bouncer-enriched detections (source='bouncer') get a wider
        confidence range since we have higher-quality evidence.
        """
        from app.services.premium_pipeline import (
            VLM_MAX_LOW_PRIORITY, VLM_LOW_PRIORITY_MIN_CONF,
        )

        confidence = detection.get("confidence", 0.0)
        priority = detection.get("priority", "high")
        has_evidence = detection.get("source") == "bouncer"

        # Low-priority detections: stricter rules
        if priority == "low":
            if low_priority_count >= VLM_MAX_LOW_PRIORITY:
                return False
            if confidence < VLM_LOW_PRIORITY_MIN_CONF:
                return False
            # Use standard (narrow) range for passthrough
            return self.EDGE_CASE_LOW <= confidence <= self.EDGE_CASE_HIGH

        # High/medium priority: standard routing
        upper = self.BOUNCER_EDGE_CASE_HIGH if has_evidence else self.EDGE_CASE_HIGH
        return self.EDGE_CASE_LOW <= confidence <= upper

    def _encode_pil_image(self, image: Image.Image) -> str:
        """Encode a PIL image to base64 string."""
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=85)
        return base64.b64encode(buffer.getvalue()).decode("utf-8")

    def _crop_roi(
        self,
        image: Image.Image,
        bbox: List[float],
        padding_pct: float = 0.15,
    ) -> Image.Image:
        """Crop a region of interest with padding for context."""
        x, y, w, h = bbox
        img_w, img_h = image.size

        # Add padding
        pad_x = w * padding_pct
        pad_y = h * padding_pct

        x1 = max(0, int(x - pad_x))
        y1 = max(0, int(y - pad_y))
        x2 = min(img_w, int(x + w + pad_x))
        y2 = min(img_h, int(y + h + pad_y))

        return image.crop((x1, y1, x2, y2))

    def _describe_location(
        self,
        bbox: List[float],
        img_w: int,
        img_h: int,
        view: Optional[str] = None,
    ) -> str:
        """Generate a human-readable location description."""
        cx = (bbox[0] + bbox[2] / 2) / img_w
        cy = (bbox[1] + bbox[3] / 2) / img_h
        is_back_view = view in {"back_flat", "back_angled"}

        h_pos = "left" if cx < 0.33 else "center" if cx < 0.67 else "right"
        v_pos = "top" if cy < 0.33 else "middle" if cy < 0.67 else "bottom"

        # Special zones
        if (is_back_view and cx > 0.88) or (not is_back_view and cx < 0.12):
            h_pos = "spine"
        if cx < 0.15 and cy < 0.15:
            return "top-left corner"
        if cx > 0.85 and cy < 0.15:
            return "top-right corner"
        if cx < 0.15 and cy > 0.85:
            return "bottom-left corner"
        if cx > 0.85 and cy > 0.85:
            return "bottom-right corner"

        return f"{v_pos}-{h_pos}"

    def _describe_size(
        self, bbox: List[float], img_w: int, img_h: int,
    ) -> str:
        """Generate a size description."""
        area_pct = (bbox[2] * bbox[3]) / (img_w * img_h) * 100
        if area_pct < 0.1:
            return "tiny (< 0.1% of cover)"
        elif area_pct < 0.5:
            return f"small ({area_pct:.1f}% of cover)"
        elif area_pct < 2.0:
            return f"medium ({area_pct:.1f}% of cover)"
        elif area_pct < 5.0:
            return f"large ({area_pct:.1f}% of cover)"
        else:
            return f"very large ({area_pct:.1f}% of cover)"

    async def assess_defect(
        self,
        image: Image.Image,
        detection: Dict[str, Any],
        img_w: int,
        img_h: int,
        evidence_packet=None,
    ) -> Optional[DefectVLMAssessment]:
        """Assess a single defect via VLM.

        Only called for edge-case detections. Returns None on failure.

        When evidence_packet is provided (bouncer-enriched detection),
        uses the overlay image and enriched prompt with numeric features
        instead of a raw ROI crop.
        """
        if not self.is_available:
            return None

        try:
            bbox = detection["bbox"]
            defect_type = detection.get("class_name", "unknown")
            confidence = detection.get("confidence", 0.0)

            if evidence_packet is not None:
                # Bouncer path: use overlay image + enriched prompt
                roi = evidence_packet.overlay_image
                evidence_json = json.dumps(
                    evidence_packet.numeric_features, indent=2,
                )
                prompt = ENRICHED_DEFECT_PROMPT.format(
                    evidence_json=evidence_json,
                )
            else:
                # Legacy path: raw ROI crop + basic prompt
                roi = self._crop_roi(image, bbox)
                prompt = PER_DEFECT_PROMPT.format(
                    defect_type=defect_type,
                    confidence=confidence,
                    location=self._describe_location(bbox, img_w, img_h),
                    size_description=self._describe_size(bbox, img_w, img_h),
                )

            # Foxing audit mode: override prompt for foxing detections
            try:
                from app.services.premium_pipeline import FOXING_AUDIT_MODE
            except ImportError:
                FOXING_AUDIT_MODE = False
            if FOXING_AUDIT_MODE and defect_type == "foxing" and evidence_packet is not None:
                prompt = FOXING_VLM_PROMPT.format(
                    evidence_json=json.dumps(
                        evidence_packet.numeric_features, indent=2,
                    ),
                )

            # Save ROI temporarily for VisionClient
            import tempfile
            with tempfile.NamedTemporaryFile(
                suffix=".jpg", delete=False
            ) as tmp:
                roi.save(tmp, format="JPEG", quality=85)
                tmp_path = tmp.name

            try:
                _t0 = time.time()
                result = await self._client.analyze_image(tmp_path, prompt)
                self._record("assess_defect", (time.time() - _t0) * 1000)
            finally:
                Path(tmp_path).unlink(missing_ok=True)

            if result is None:
                return None

            raw_severity = result.get("severity")
            severity = (
                str(raw_severity).strip().lower()
                if raw_severity is not None
                else None
            )
            if severity not in {"negligible", "minor", "moderate", "major", "severe"}:
                severity = None

            return DefectVLMAssessment(
                severity=severity,
                color_break=result.get("color_break", False),
                pressable=result.get("pressable", False),
                description=result.get("description", ""),
                confidence_adjustment=max(
                    -0.2, min(0.2, result.get("confidence_adjustment", 0.0))
                ),
                alternative_classification=result.get("alternative_classification"),
            )

        except Exception as e:
            logger.warning("VLM defect assessment failed: %s", e)
            return None

    async def assess_depth_severity(
        self,
        flat_image: Image.Image,
        angled_image: Image.Image,
        detection: Dict[str, Any],
        img_w: int,
        img_h: int,
    ) -> Optional[Dict[str, Any]]:
        """Assess defect severity by comparing flat and angled views.

        Creates a side-by-side composite of the defect ROI from both the
        flat and angled images, then asks the VLM to judge physical depth.

        Returns dict with severity, depth_assessment, pressable, pressing_difficulty,
        or None on failure. Falls back to "moderate" if angle is insufficient.
        """
        if not self.is_available:
            return None

        try:
            bbox = detection["bbox"]
            defect_type = detection.get("class_name", "unknown")

            # Crop the defect region from both images (with generous padding)
            flat_crop = self._crop_roi(flat_image, bbox, padding_pct=0.3)
            angled_crop = self._crop_roi(angled_image, bbox, padding_pct=0.3)

            # Create side-by-side composite: [flat | angled]
            # Resize both crops to same height for clean comparison
            target_h = 512
            flat_w = int(flat_crop.width * (target_h / max(flat_crop.height, 1)))
            angled_w = int(angled_crop.width * (target_h / max(angled_crop.height, 1)))

            flat_resized = flat_crop.resize((flat_w, target_h), Image.LANCZOS)
            angled_resized = angled_crop.resize((angled_w, target_h), Image.LANCZOS)

            # Composite: flat on left, angled on right with separator
            gap = 4
            composite = Image.new(
                "RGB",
                (flat_w + gap + angled_w, target_h),
                (40, 40, 40),  # dark gray separator
            )
            composite.paste(flat_resized, (0, 0))
            composite.paste(angled_resized, (flat_w + gap, 0))

            location = self._describe_location(
                bbox,
                img_w,
                img_h,
                detection.get("view"),
            )
            prompt = DEPTH_SEVERITY_PROMPT.format(
                defect_type=defect_type,
                location=location,
            )

            # Save composite temporarily for VisionClient
            import tempfile
            with tempfile.NamedTemporaryFile(
                suffix=".jpg", delete=False
            ) as tmp:
                composite.save(tmp, format="JPEG", quality=90)
                tmp_path = tmp.name

            try:
                _t0 = time.time()
                result = await self._client.analyze_image(tmp_path, prompt)
                self._record("assess_defect", (time.time() - _t0) * 1000)
            finally:
                Path(tmp_path).unlink(missing_ok=True)

            if result is None:
                return {"depth_assessment": "unknown",
                        "pressable": False, "pressing_difficulty": "unknown",
                        "confidence": 0.0, "description": "VLM unavailable; heuristic severity retained"}

            # Validate confidence — if VLM reports low confidence (bad angle),
            # retain the heuristic severity from the detector pipeline.
            confidence = result.get("confidence", 0.5)
            if confidence < 0.35:
                logger.info(
                    "Depth severity low confidence (%.2f) for %s — "
                    "angle likely insufficient; retaining heuristic severity",
                    confidence, defect_type,
                )
                return {"depth_assessment": "unknown",
                        "pressable": result.get("pressable", False),
                        "pressing_difficulty": result.get("pressing_difficulty", "unknown"),
                        "confidence": confidence,
                        "description": "Insufficient angle for depth assessment; heuristic severity retained"}

            return {
                "severity": result.get("severity", "moderate"),
                "depth_assessment": result.get("depth_assessment", "unknown"),
                "color_break": result.get("color_break", False),
                "pressable": result.get("pressable", False),
                "pressing_difficulty": result.get("pressing_difficulty", "moderate"),
                "description": result.get("description", ""),
                "confidence": confidence,
            }

        except Exception as e:
            logger.warning("VLM depth severity assessment failed: %s", e)
            return {"depth_assessment": "unknown",
                    "pressable": False, "pressing_difficulty": "unknown",
                    "confidence": 0.0, "description": f"Assessment failed; heuristic severity retained: {e}"}

    async def assess_holistic(
        self,
        image: Image.Image,
        defects: List[Dict[str, Any]],
        views_analyzed: int = 1,
    ) -> Optional[HolisticVLMAssessment]:
        """Run holistic VLM assessment on the full comic image.

        Called once per comic (typically on front_flat view).
        """
        if not self.is_available:
            return None

        try:
            # Build defect summary
            summary_lines = []
            for i, d in enumerate(defects[:20], 1):  # Cap at 20
                line = (
                    f"  {i}. {d.get('class_name', 'unknown')} "
                    f"(conf: {d.get('confidence', 0):.0%}, "
                    f"view: {d.get('view', 'unknown')})"
                )
                summary_lines.append(line)

            defect_summary = "\n".join(summary_lines) if summary_lines else "  None detected"

            prompt = HOLISTIC_PROMPT.format(
                defect_summary=defect_summary,
                defect_count=len(defects),
                views_analyzed=views_analyzed,
            )

            # Save full image temporarily
            import tempfile
            with tempfile.NamedTemporaryFile(
                suffix=".jpg", delete=False
            ) as tmp:
                image.save(tmp, format="JPEG", quality=85)
                tmp_path = tmp.name

            try:
                _t0 = time.time()
                result = await self._client.analyze_image(tmp_path, prompt)
                self._record("assess_holistic", (time.time() - _t0) * 1000)
            finally:
                Path(tmp_path).unlink(missing_ok=True)

            if result is None:
                return None

            return HolisticVLMAssessment(
                overall_impression=result.get("overall_impression", ""),
                grade_modifier=max(
                    -0.5, min(0.5, result.get("grade_modifier", 0.0))
                ),
                missed_defects=result.get("missed_defects", []),
                grade_confidence=max(
                    0.0, min(1.0, result.get("grade_confidence", 0.5))
                ),
            )

        except Exception as e:
            logger.warning("VLM holistic assessment failed: %s", e)
            return None

    async def assess_page_quality(
        self,
        image: Image.Image,
    ) -> Optional[str]:
        """Assess paper quality from centerfold image via VLM.

        Sends the centerfold/interior page image to the VLM with a
        dedicated prompt focused on paper whiteness against the CGC
        page quality standard.

        Returns one of: white, off-white, cream, tan, brown.
        Returns None on failure (caller should use heuristic fallback).
        """
        if not self.is_available:
            return None

        try:
            import tempfile
            with tempfile.NamedTemporaryFile(
                suffix=".jpg", delete=False
            ) as tmp:
                image.save(tmp, format="JPEG", quality=85)
                tmp_path = tmp.name

            try:
                _t0 = time.time()
                result = await self._client.analyze_image(
                    tmp_path, PAGE_QUALITY_PROMPT,
                )
                self._record("page_quality", (time.time() - _t0) * 1000)
            finally:
                Path(tmp_path).unlink(missing_ok=True)

            if result is None:
                return None

            pq = result.get("page_quality", "").lower().strip()
            valid = {"white", "off-white", "cream", "tan", "brown"}
            if pq in valid:
                logger.info("VLM page quality: %s", pq)
                return pq

            logger.warning(
                "VLM returned invalid page_quality '%s', falling back", pq,
            )
            return None

        except Exception as e:
            logger.warning("VLM page quality assessment failed: %s", e)
            return None

    async def run_stage3(
        self,
        images: Dict[str, Image.Image],
        all_detections: List[Dict[str, Any]],
        views_analyzed: int,
    ) -> Tuple[List[Dict[str, Any]], Optional[HolisticVLMAssessment]]:
        """Run full Stage 3: per-defect edge-case verification + holistic assessment.

        Per-defect VLM calls run concurrently (bounded by VLM_CONCURRENCY).
        Holistic assessment runs in parallel with per-defect batch.

        Args:
            images: Dict of view_name -> PIL Image
            all_detections: All detections from Stage 1+2 (with 'view' key)
            views_analyzed: Number of views processed

        Returns:
            (updated_detections, holistic_assessment)
        """
        if not self.is_available:
            logger.info("VLM not available, skipping Stage 3")
            return all_detections, None

        t0 = time.time()
        semaphore = asyncio.Semaphore(self.DEFAULT_CONCURRENCY)
        low_priority_vlm_count = 0

        # ── Phase 1: Score & rank detections by VLM value ─────────────
        # Instead of simple high/medium/low ordering, compute a composite
        # priority score so the most valuable detections get VLM first.
        # When the call cap triggers, we lose the *least* valuable calls.
        #
        # Score components:
        #   - Class importance (spine_stress/corner_wear > surface_wear)
        #   - Confidence proximity to decision threshold (uncertain = high)
        #   - Mask area % (larger defects matter more for grading)
        #   - Source quality (bouncer evidence > passthrough)

        _CLASS_VLM_IMPORTANCE = {
            "detached_cover": 1.0, "missing_piece": 0.98,
            "spine_issue": 0.96, "staple_detached": 0.94,
            "tape": 0.92, "water_damage": 0.90,
            "staple_issue": 0.88, "tear_chip": 0.86,
            "corner_wear": 0.84, "spine_stress": 0.82,
            "crease_bend": 0.8, "stain": 0.7, "foxing": 0.7,
            "color_fading": 0.65, "writing_marking": 0.6,
            "surface_wear": 0.5,
        }

        def _vlm_priority_score(det: Dict[str, Any]) -> float:
            """Compute composite VLM priority score (higher = more valuable)."""
            score = 0.0

            # Class importance [0..1]
            cls = det.get("class_name", "unknown")
            score += _CLASS_VLM_IMPORTANCE.get(cls, 0.4)

            # Confidence uncertainty: closer to 0.5 = more uncertain = more
            # value from VLM.  Maps conf to [0..1] where 0.5 → 1.0 peak.
            conf = det.get("confidence", 0.5)
            uncertainty = 1.0 - abs(conf - 0.5) * 2  # peaks at conf=0.5
            score += uncertainty * 0.5

            # Source quality: bouncer-enriched > critical override > passthrough
            source = det.get("source", "")
            if source == "bouncer":
                score += 0.3
            elif source == "critical_override":
                score += 0.2
            elif source == "bouncer_no_gate":
                score += 0.15
            # passthrough gets 0

            # Priority tier bonus
            priority = det.get("priority", "high")
            if priority == "high":
                score += 0.2
            elif priority == "medium":
                score += 0.1
            # low gets 0

            return score

        sorted_detections = sorted(
            all_detections,
            key=_vlm_priority_score,
            reverse=True,  # highest score first
        )

        # Collect eligible detections (sequential for budget tracking).
        # Circuit breaker: cap at VLM_CALL_CAP (reserve 1 for holistic).
        eligible: List[Tuple[Dict[str, Any], Image.Image, Any]] = []
        _call_cap = self.VLM_CALL_CAP - 1  # reserve 1 for holistic
        _normal_vlm_calls_selected = 0
        _reserved_grade_cap_calls_selected = 0
        _capped = False

        for detection in sorted_detections:
            # Circuit breaker: call cap
            is_grade_cap = (
                str(detection.get("class_name") or "") in self.GRADE_CAP_CLASSES
            )
            if is_grade_cap:
                if _reserved_grade_cap_calls_selected >= max(
                    0, self.VLM_GRADE_CAP_RESERVED_CALLS
                ):
                    detection["vlm_skipped_by_call_cap"] = True
                    _capped = True
                    continue
            elif _normal_vlm_calls_selected >= _call_cap:
                detection["vlm_skipped_by_call_cap"] = True
                _capped = True
                continue

            if not self._should_vlm_verify(
                detection, low_priority_count=low_priority_vlm_count,
            ):
                continue

            view_name = detection.get("view", "front_flat")
            img = images.get(view_name)
            if img is None:
                continue

            if detection.get("priority") == "low":
                low_priority_vlm_count += 1

            evidence_packet = detection.pop("_evidence_packet", None)
            eligible.append((detection, img, evidence_packet))
            if is_grade_cap:
                _reserved_grade_cap_calls_selected += 1
            else:
                _normal_vlm_calls_selected += 1

        if _capped:
            logger.warning(
                "VLM circuit breaker: capped at %d per-defect calls "
                "(cap=%d, %d detections skipped)",
                len(eligible), self.VLM_CALL_CAP,
                len(all_detections) - len(eligible),
            )
            if self._telemetry is not None:
                self._telemetry.capped = True
                self._telemetry.cap_reason = "call_count"

        logger.info(
            "Stage 3 VLM: %d/%d detections eligible for verification "
            "(concurrency=%d, cap=%d%s)",
            len(eligible), len(all_detections), self.DEFAULT_CONCURRENCY,
            self.VLM_CALL_CAP, ", CAPPED" if _capped else "",
        )

        # ── Phase 2: Fire all VLM calls concurrently ──────────────────
        _latency_breaker_tripped = False

        async def _assess_one(
            det: Dict[str, Any],
            img: Image.Image,
            evidence_packet,
        ) -> Tuple[Dict[str, Any], Optional[DefectVLMAssessment]]:
            nonlocal _latency_breaker_tripped
            # Latency circuit breaker: skip if cumulative VLM time exceeds budget
            if (self._telemetry is not None
                    and self._telemetry.total_ms > self.VLM_LATENCY_BUDGET_MS):
                if not _latency_breaker_tripped:
                    _latency_breaker_tripped = True
                    logger.warning(
                        "VLM circuit breaker: latency budget exceeded "
                        "(%.0fms > %.0fms), skipping remaining",
                        self._telemetry.total_ms, self.VLM_LATENCY_BUDGET_MS,
                    )
                    self._telemetry.capped = True
                    self._telemetry.cap_reason = "latency_budget"
                return det, None

            async with semaphore:
                img_w, img_h = img.size
                assessment = await self.assess_defect(
                    img, det, img_w, img_h,
                    evidence_packet=evidence_packet,
                )
                return det, assessment

        # Launch per-defect VLM + holistic in parallel
        per_defect_tasks = [
            _assess_one(det, img, ep)
            for det, img, ep in eligible
        ]

        front_img = images.get("front_flat")
        async def _noop():
            return None

        holistic_task = (
            self.assess_holistic(front_img, all_detections, views_analyzed)
            if front_img is not None
            else _noop()
        )

        # Gather everything concurrently
        results = await asyncio.gather(
            *per_defect_tasks,
            holistic_task,
            return_exceptions=True,
        )

        # ── Phase 3: Apply results back to detections ─────────────────
        holistic_result = results[-1]
        per_defect_results = results[:-1]

        vlm_count = 0
        for result in per_defect_results:
            if isinstance(result, Exception):
                logger.warning("VLM per-defect call failed: %s", result)
                continue

            detection, assessment = result
            if assessment is not None:
                if assessment.severity:
                    detection["vlm_severity"] = assessment.severity
                detection["vlm_description"] = assessment.description
                detection["vlm_color_break"] = assessment.color_break
                detection["vlm_pressable"] = assessment.pressable
                detection["vlm_confidence_adjustment"] = assessment.confidence_adjustment
                if assessment.alternative_classification:
                    detection["vlm_alternative_classification"] = (
                        assessment.alternative_classification
                    )
                # Preserve pre-VLM confidence for fusion consensus rules
                if "yolo_confidence" not in detection:
                    detection["yolo_confidence"] = detection["confidence"]
                detection["confidence"] = max(0.0, min(1.0,
                    detection["confidence"] + assessment.confidence_adjustment
                ))
                if assessment.color_break:
                    detection["color_break"] = True
                # Mark VLM-verified for consensus tracking
                sources = detection.get("consensus_sources", [])
                if "vlm" not in sources:
                    sources.append("vlm")
                    detection["consensus_sources"] = sources
                vlm_count += 1

        holistic = (
            holistic_result
            if not isinstance(holistic_result, Exception)
            else None
        )
        if isinstance(holistic_result, Exception):
            logger.warning("VLM holistic assessment failed: %s", holistic_result)

        elapsed_ms = (time.time() - t0) * 1000
        logger.info(
            "Stage 3 VLM: %d defects assessed, holistic=%s, %.0fms "
            "(was sequential: ~%.0fms estimated)",
            vlm_count, "yes" if holistic else "no", elapsed_ms,
            vlm_count * 25000,  # Rough estimate of sequential time
        )

        return all_detections, holistic
