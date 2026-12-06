"""
harness.families
================

Defect-family lane implementations and rubric loading.

Responsibilities
----------------
- Code-defined family subgraphs (one sub-package per family bucket)
- Detector stage wrappers
- Optional geometry refiner stage wrappers
- Challenger stage wrappers
- Severity stage wrappers
- Family result emission helpers
- Family rubric loading and interpretation
- Family-level helper utilities

V1 family buckets
-----------------
- spine_defects
- corner_edge_wear
- crease_fold_defects
- tear_chip_loss
- stain_discoloration
- foxing_aging
- surface_wear
- writing_markings

Design rule
-----------
Family lanes are code-defined subgraphs in v1.
They are NOT primarily dynamic config-registered workflows.
Each lane must implement the shared lane contract from harness.core.
"""

from app.harness.families.rubric_loader import (
    FileSystemRubricLoader,
    InMemoryRubricLoader,
    RubricLoader,
)
from app.harness.families.lane_interface import (
    BaseFamilyLane,
    ChallengerInput,
    ChallengerOutput,
    DetectorInput,
    DetectorOutput,
    ExistenceGateResult,
    FamilyLane,
    FamilyResultEmitterInput,
    FamilyResultEmitterOutput,
    RefinerInput,
    RefinerOutput,
    SeverityChallengerInput,
    SeverityChallengerOutput,
    SeverityDetectorInput,
    SeverityDetectorOutput,
)
from app.harness.families.foxing_aging import FoxingAgingLane
from app.harness.families.surface_wear import SurfaceWearLane
from app.harness.families.tear_chip_loss import TearChipLossLane
from app.harness.families.writing_markings import WritingMarkingsLane
from app.harness.families.spine_defects import SpineDefectsLane
from app.harness.families.corner_edge_wear import CornerEdgeWearLane
from app.harness.families.crease_fold_defects import CreaseFoldDefectsLane
from app.harness.families.stain_discoloration import StainDiscolorationLane
from app.harness.families.tape_restoration import TapeRestorationLane
from app.harness.families.color_printing_defects import ColorPrintingDefectsLane

__all__ = [
    # Rubric loader
    "RubricLoader",
    "FileSystemRubricLoader",
    "InMemoryRubricLoader",
    # Lane interface
    "FamilyLane",
    "BaseFamilyLane",
    "DetectorInput",
    "DetectorOutput",
    "RefinerInput",
    "RefinerOutput",
    "ChallengerInput",
    "ChallengerOutput",
    "ExistenceGateResult",
    "SeverityDetectorInput",
    "SeverityDetectorOutput",
    "SeverityChallengerInput",
    "SeverityChallengerOutput",
    "FamilyResultEmitterInput",
    "FamilyResultEmitterOutput",
    # Concrete lanes
    "SpineDefectsLane",
    "CornerEdgeWearLane",
    "CreaseFoldDefectsLane",
    "TearChipLossLane",
    "StainDiscolorationLane",
    "FoxingAgingLane",
    "SurfaceWearLane",
    "WritingMarkingsLane",
    "TapeRestorationLane",
    "ColorPrintingDefectsLane",
]
