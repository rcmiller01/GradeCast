"""
Vision Backend Implementations.

Defines the abstract VisionBackend interface and four concrete backends:
  - StubBackend      — deterministic test/demo backend
  - OllamaBackend    — VLM inference via Ollama HTTP API
  - BaselineBackend  — TensorFlow classifier wrapper
  - YOLOBackend      — YOLOv26 defect detection (optional SAHI tiling)
"""

import logging
import os
import time
import uuid
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Optional

from app.config import Settings
from app.core.bbox import VIRTUAL_CANVAS_SIZE, sanitize_virtual_bbox
from app.core.defect_normalization import normalize_defect_type
from app.core.grading_logic import get_prompt_for_role
from app.models.analysis import AnalysisResult, Defect
from app.models.grading_model import (
    _seeded_random_from_image,
    get_baseline_classifier_runner,
)
from app.services.vision_client import VisionClient

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Abstract interface
# ---------------------------------------------------------------------------

class VisionBackend(ABC):
    @abstractmethod
    def name(self) -> str:
        """Return unique backend name."""
        pass

    @abstractmethod
    async def analyze(
        self, image_path: str, role: str, region_context: Optional[str] = None
    ) -> Optional[AnalysisResult]:
        """Perform analysis on the image with optional region context."""
        pass


# ---------------------------------------------------------------------------
# Stub — deterministic test / demo backend
# ---------------------------------------------------------------------------

class StubBackend(VisionBackend):
    def name(self) -> str:
        return "stub"

    async def analyze(
        self, image_path: str, role: str, region_context: Optional[str] = None
    ) -> Optional[AnalysisResult]:
        # Determine image bytes for seed
        try:
            with open(image_path, "rb") as f:
                image_bytes = f.read()
        except Exception:
            image_bytes = image_path.encode("utf-8")

        rng = _seeded_random_from_image(image_bytes)

        # Deterministic stub logic
        simulated_defects = []
        if rng.random() > 0.3:
            simulated_defects.append(
                Defect(
                    id=str(uuid.uuid4()),
                    type="spine_tick",
                    severity="minor",
                    description="Small tick on spine",
                    bbox=[100.0, 200.0, 150.0, 250.0],
                    confidence=0.95,
                    color_break=True,
                    pressability="none",
                    fix_method_category="none",
                    safety_level="high",
                    expected_grade_delta_min=0.1,
                    expected_grade_delta_max=0.2,
                )
            )

        # Deterministic page quality for interior pages
        page_quality = None
        if role == "interior_page":
            pq_options = ["white", "off-white", "cream", "tan"]
            page_quality = pq_options[rng.randint(0, len(pq_options) - 1)]

        # Vary grade slightly using RNG for test determinism
        base_grade = 9.0 + rng.random() * 1.0
        grade_str = str(round(base_grade, 1))

        return AnalysisResult(
            current_grade=grade_str,
            potential_grade=str(round(base_grade + 0.2, 1)),
            defects=simulated_defects,
            page_quality=page_quality,
            mode="stub",
            model_version="stub-v1",
        )


# ---------------------------------------------------------------------------
# Ollama — VLM inference via HTTP
# ---------------------------------------------------------------------------

class OllamaBackend(VisionBackend):
    def __init__(self, settings: Settings):
        self.client = VisionClient(settings)
        self.settings = settings

    def name(self) -> str:
        return self.settings.vision_model_name

    async def analyze(
        self, image_path: str, role: str, region_context: Optional[str] = None
    ) -> Optional[AnalysisResult]:
        start_time = time.time()
        prompt = get_prompt_for_role(role, region_context)

        try:
            res = await self.client.analyze_image(image_path, prompt)
            if not res:
                return None

            # DEBUG: Capture raw response
            if hasattr(self.client, "last_raw_response"):
                raw_resp = self.client.last_raw_response
                with open("last_llm_response.txt", "w", encoding="utf-8") as f:
                    f.write(raw_resp)

            if not res:
                return None

            # Convert raw dict to AnalysisResult
            defects = []
            for d in res.get("defects", []):
                # Normalize bbox if needed (assuming 0-1000 from prompt instructions)
                raw_bbox = d.get("bbox", [0, 0, 0, 0])
                if len(raw_bbox) != 4:
                    raw_bbox = [0, 0, 0, 0]

                bbox = list(sanitize_virtual_bbox(raw_bbox, size=VIRTUAL_CANVAS_SIZE))

                # Extract attributes
                raw_type = d.get("type", "unknown")
                type_name = normalize_defect_type(raw_type)
                pressable = d.get("pressable", False)
                cleanable = d.get("cleanable", False)

                pressability = "high" if pressable else "none"
                fix_method = "standard_dry_press" if pressable else "none"
                if cleanable:
                    fix_method = "cleaning"
                    pressability = "none"

                # Severity: Handle missing keys AND explicit nulls
                raw_sev = d.get("severity")
                severity = raw_sev if raw_sev else "moderate"

                defects.append(
                    Defect(
                        id=str(uuid.uuid4()),
                        type=type_name,
                        description=d.get("description", ""),
                        severity=severity,
                        bbox=bbox,
                        confidence=0.8,  # Vision models don't typically return confidence, default to 0.8
                        color_break=d.get(
                            "color_break", True
                        ),  # Assume break if not specified
                        pressability=pressability,
                        fix_method_category=fix_method,
                        safety_level="medium",
                        source=self.name(),
                        expected_grade_delta_min=0.1,  # Default
                        expected_grade_delta_max=0.2,
                    )
                )

            # Extract grades (safely)
            try:
                c_grade = str(res.get("current_grade", "0.5"))
                p_grade = str(res.get("potential_grade", "0.5"))
            except:
                c_grade = "0.5"
                p_grade = "0.5"

            return AnalysisResult(
                current_grade=c_grade,
                potential_grade=p_grade,
                defects=defects,
                page_quality=res.get("page_quality"),
                comic_name=res.get("comic_name"),
                issue_number=res.get("issue_number"),
                publication_year=res.get("publication_year"),
                publisher=res.get("publisher"),
                variant_type=res.get("variant_type"),
                mode="ollama",
                model_version=self.name(),
            )

        except Exception as e:
            logger.error(f"Ollama inference failed: {e}")
            return None


# ---------------------------------------------------------------------------
# Baseline — TensorFlow classifier wrapper
# ---------------------------------------------------------------------------

class BaselineBackend(VisionBackend):
    def name(self) -> str:
        return "baseline_classifier"

    async def analyze(
        self, image_path: str, role: str, region_context: Optional[str] = None
    ) -> Optional[AnalysisResult]:
        # Baseline classifier (TensorFlow) likely doesn't support cropped context prompting yet
        # We just pass the image.
        runner = get_baseline_classifier_runner()
        if not runner:
            return None

        try:
            # Run Sync logic
            return runner.run(image_path, role)
        except Exception as e:
            logger.error(f"Baseline inference failed: {e}")
            return None


# ---------------------------------------------------------------------------
# YOLO — YOLOv26 defect detection with optional SAHI tiling
# ---------------------------------------------------------------------------

class YOLOBackend(VisionBackend):
    """YOLOv26 defect detection backend — explicit subset emitter.

    Emits only the 8 classes in `Taxonomy.QUICK_GRADE_SUBSET` (the first
    8 canonical classes: spine_stress, corner_wear, crease_bend, tear_chip,
    stain, foxing, surface_wear, writing_marking). The other 6 canonical
    classes (tape, detached_cover, missing_piece, water_damage,
    color_fading, staple_issue) are not produced by this backend.

    Downstream consumers handling a quick-grade response should treat
    absence of a class as "not detected by quick-grade", not "absent in
    the comic" — those classes still surface via the premium pipeline or
    user-entered defects. See `app/core/taxonomy.py` for the canonical
    taxonomy contract.
    """

    _PROJECT_ROOT = Path(__file__).resolve().parents[3]
    YOLO_MODELS = {
        # Quick grade: v5 YOLOv26m (200ep, 3K VLM dataset, trained 2026-02-21)
        "quick": _PROJECT_ROOT / "runs/detect/runs/v5_yolov26m/yolov26m/runs/train_20260221_095847/weights/best.pt",
        # Premium/full grade: same v5 YOLOv26m as Stage 1 (followed by M2F + VLM)
        "premium": _PROJECT_ROOT / "runs/detect/runs/v5_yolov26m/yolov26m/runs/train_20260221_095847/weights/best.pt",
    }

    def __init__(self, model_path: Optional[Path] = None, tier: str = "quick", use_sahi: bool = False):
        self.model = None
        # Check YOLO_MODEL_PATH env var first (set by Docker entrypoint)
        env_path = os.environ.get("YOLO_MODEL_PATH")
        if model_path:
            self.model_path = model_path
        elif env_path:
            self.model_path = Path(env_path)
        else:
            self.model_path = self.YOLO_MODELS.get(tier, self.YOLO_MODELS["quick"])
        self.taxonomy = None
        self.sahi_detector = None

        # Load defect taxonomy for severity mapping
        try:
            import sys

            sys.path.insert(0, str(Path(__file__).parent.parent.parent))
            from scripts.defect_taxonomy import DefectTaxonomy

            self.taxonomy = DefectTaxonomy()
            logger.info("[YOLO] Loaded defect taxonomy")
        except Exception as e:
            logger.warning(f"[YOLO] Could not load defect taxonomy: {e}")

        # Try to load YOLO model
        try:
            from ultralytics import YOLO

            if self.model_path.exists():
                self.model = YOLO(str(self.model_path))
                logger.info(f"[YOLO] Loaded model from {self.model_path}")
            else:
                logger.warning(f"[YOLO] Model not found at {self.model_path}")
        except ImportError:
            logger.warning("[YOLO] Ultralytics not available, YOLO backend disabled")
        except Exception as e:
            logger.error(f"[YOLO] Failed to load model: {e}")

        # Optionally init SAHI for tiled inference (better small defect detection)
        if use_sahi and self.model is not None:
            try:
                from app.services.sahi_inference import SAHIDetector, SAHIConfig, is_sahi_available

                if is_sahi_available():
                    sahi_config = SAHIConfig(
                        slice_width=512, slice_height=512,
                        overlap_width_ratio=0.2, overlap_height_ratio=0.2,
                        confidence_threshold=0.25,
                        perform_standard_pred=True, fallback_on_error=True,
                    )
                    self.sahi_detector = SAHIDetector(model_path=self.model_path, config=sahi_config)
                    logger.info("[YOLO] SAHI tiled inference enabled")
                else:
                    logger.info("[YOLO] SAHI not available, using standard inference")
            except Exception as e:
                logger.warning(f"[YOLO] Could not init SAHI: {e}")

    def name(self) -> str:
        return "yolov26_defect_detector"

    async def _analyze_sahi(self, image_path: str) -> Optional[AnalysisResult]:
        """Run SAHI tiled inference and convert results to AnalysisResult."""
        try:
            sahi_result = self.sahi_detector.predict(image_path)
            defects = []
            for det in sahi_result.detections:
                x1, y1, x2, y2 = det.bbox
                virtual_x1 = (x1 / sahi_result.image_width) * VIRTUAL_CANVAS_SIZE
                virtual_y1 = (y1 / sahi_result.image_height) * VIRTUAL_CANVAS_SIZE
                virtual_x2 = (x2 / sahi_result.image_width) * VIRTUAL_CANVAS_SIZE
                virtual_y2 = (y2 / sahi_result.image_height) * VIRTUAL_CANVAS_SIZE

                yolo_class = det.class_name
                severity_map = {
                    "spine_stress": "minor", "corner_wear": "moderate",
                    "crease_bend": "moderate", "tear_chip": "significant",
                    "stain": "moderate", "foxing": "minor",
                    "surface_wear": "minor", "writing_marking": "moderate",
                }
                defects.append(Defect(
                    id=str(uuid.uuid4()), type=yolo_class,
                    description=f"SAHI tiled detection: {yolo_class}",
                    severity=severity_map.get(yolo_class, "moderate"),
                    bbox=[virtual_x1, virtual_y1, virtual_x2, virtual_y2],
                    confidence=det.confidence,
                    color_break=yolo_class in ["spine_stress", "tear_chip"],
                    pressability="none", fix_method_category="none",
                    safety_level="medium", source=self.name(),
                    expected_grade_delta_min=0.1, expected_grade_delta_max=0.3,
                ))

            logger.info(f"[SAHI] Detected {len(defects)} defects from {sahi_result.num_slices} slices")
            return AnalysisResult(
                current_grade="unknown", potential_grade="unknown",
                defects=defects, mode="yolo_sahi", model_version=self.name(),
            )
        except Exception as e:
            logger.error(f"[SAHI] Inference failed: {e}, falling back to standard YOLO")
            return None

    async def analyze(
        self, image_path: str, role: str, region_context: Optional[str] = None
    ) -> Optional[AnalysisResult]:
        if self.model is None:
            return None

        # Use SAHI tiled inference if available
        if self.sahi_detector is not None:
            sahi_result = await self._analyze_sahi(image_path)
            if sahi_result is not None:
                return sahi_result

        try:
            # Run standard YOLO inference
            results = self.model(image_path, conf=0.25, iou=0.45, verbose=False)

            if not results or len(results) == 0:
                return None

            result = results[0]

            # Convert YOLO detections to Defect objects
            defects = []

            if result.boxes is not None and len(result.boxes) > 0:
                for box in result.boxes:
                    # Get bbox in xyxy format (pixels)
                    x1, y1, x2, y2 = box.xyxy[0].cpu().numpy()

                    # Convert to VIRTUAL_CANVAS_SIZE coordinates
                    img_w, img_h = result.orig_shape[1], result.orig_shape[0]
                    virtual_x1 = (x1 / img_w) * VIRTUAL_CANVAS_SIZE
                    virtual_y1 = (y1 / img_h) * VIRTUAL_CANVAS_SIZE
                    virtual_x2 = (x2 / img_w) * VIRTUAL_CANVAS_SIZE
                    virtual_y2 = (y2 / img_h) * VIRTUAL_CANVAS_SIZE

                    bbox = [virtual_x1, virtual_y1, virtual_x2, virtual_y2]

                    # Get class name (YOLO class)
                    class_id = int(box.cls[0])
                    yolo_class = result.names[class_id]

                    # Get confidence
                    confidence = float(box.conf[0])

                    # Map YOLO class to defect info from taxonomy
                    if self.taxonomy:
                        defect_info = self.taxonomy.get_by_yolo_class(yolo_class)
                        if defect_info:
                            defect_type = defect_info.type

                            # Map numeric severity to string
                            severity_labels = {
                                1: "minimal",
                                2: "minor",
                                3: "moderate",
                                4: "significant",
                                5: "severe",
                            }
                            severity = severity_labels.get(
                                defect_info.severity, "moderate"
                            )

                            pressability = "high" if defect_info.pressable else "none"
                            fix_method = (
                                "standard_dry_press"
                                if defect_info.pressable
                                else "none"
                            )

                            grade_delta_min = defect_info.grade_impact_min
                            grade_delta_max = defect_info.grade_impact_max
                        else:
                            # Taxonomy lookup failed, use YOLO class as type
                            defect_type = yolo_class
                            severity = "moderate"
                            pressability = "none"
                            fix_method = "none"
                            grade_delta_min = 0.1
                            grade_delta_max = 0.3
                    else:
                        # No taxonomy lookup available — fallback heuristic.
                        # Phase 0.5.3: keys here are sourced from
                        # Taxonomy.QUICK_GRADE_SUBSET so this map can't drift
                        # out of sync with the canonical taxonomy. If
                        # quick-grade is ever retrained on a different subset,
                        # `Taxonomy.QUICK_GRADE_SUBSET` is the single edit
                        # site and a regression test in test_taxonomy.py
                        # catches the change.
                        from app.core.taxonomy import Taxonomy
                        defect_type = yolo_class
                        _quick_grade_severity_defaults = {
                            "spine_stress":    "minor",
                            "corner_wear":     "moderate",
                            "crease_bend":     "moderate",
                            "tear_chip":       "significant",
                            "stain":           "moderate",
                            "foxing":          "minor",
                            "surface_wear":    "minor",
                            "writing_marking": "moderate",
                        }
                        # Invariant: every class in QUICK_GRADE_SUBSET has a
                        # severity default. Documented in taxonomy module.
                        assert set(_quick_grade_severity_defaults.keys()) == set(
                            Taxonomy.QUICK_GRADE_SUBSET
                        ), (
                            "Quick-grade severity defaults drifted from "
                            "Taxonomy.QUICK_GRADE_SUBSET."
                        )
                        severity = _quick_grade_severity_defaults.get(yolo_class, "moderate")
                        pressability = "none"
                        fix_method = "none"
                        grade_delta_min = 0.1
                        grade_delta_max = 0.3

                    defects.append(
                        Defect(
                            id=str(uuid.uuid4()),
                            type=defect_type,
                            description=f"YOLO detected {defect_type}",
                            severity=severity,
                            bbox=bbox,
                            confidence=confidence,
                            color_break=defect_type in ["spine_stress", "tear_chip"],
                            pressability=pressability,
                            fix_method_category=fix_method,
                            safety_level="medium",
                            source=self.name(),
                            expected_grade_delta_min=grade_delta_min,
                            expected_grade_delta_max=grade_delta_max,
                        )
                    )

            # Return analysis result (no grade prediction, just defects)
            return AnalysisResult(
                current_grade="unknown",
                potential_grade="unknown",
                defects=defects,
                mode="yolo",
                model_version=self.name(),
            )

        except Exception as e:
            logger.error(f"[YOLO] Inference failed: {e}")
            return None
