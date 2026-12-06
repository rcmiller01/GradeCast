# Heuristics Engine — Internal Developer Guide

## Overview

The heuristics engine is a class-specific CV feature extraction layer that sits between the M2F bouncer and VLM verification in the premium grading pipeline. It uses OpenCV-based image analysis to validate whether a proposed defect region actually looks like the claimed defect class.

**Pipeline position (locked 2026-06-23):**
```
RF-DETR/YOLO/SAHI/DINO proposals
  -> proposal fusion / geometry snap
  -> Heuristics Engine
  -> local Qwen-Codex judge lanes
       context pass -> zoom pass -> disagreement critic -> edge-class consensus
  -> Grade
```

The VLM judge is not a raw one-pass Ollama/cloud call. The current production
direction is self-hosted `qwen3-vl:32b` running through the Codex-style harness
documented in `docs/architecture_decisions/2026-06-23_qwen_codex_judge_architecture.md`.
Heuristics provide class-specific physical cues and routing pressure before
the Qwen reviewer/critic lanes; they do not bypass final provenance,
deduplication, grading, or human audit controls.

## Core Concepts

### class_match_score (0-1)

**"Does this crop look like a crease / stain / tear / etc?"**

Each defect class has specific visual signatures. The class_match_score measures how well the crop matches those signatures using lightweight CV features (edge density, color deviation, contour shape, etc.).

- **0.0**: No evidence of this defect class
- **0.5**: Ambiguous — could be this class, could be something else
- **1.0**: Strong, unambiguous match to expected class features

This is NOT detection confidence. YOLO already gave us confidence. This is a second opinion using domain-specific physics.

### severity_signal (0-1)

**"If this defect is real, how bad is it?"**

Separate from validity. A crease can be clearly a crease (high class_match) but minor (low severity) or major (high severity).

- **0.0**: Negligible impact (tiny, faint, barely visible)
- **0.5**: Moderate (clearly visible, affects grade by ~0.5)
- **1.0**: Severe (large, deep, structural damage)

### Why They're Separate

A detection might have:
- High match + low severity: "Definitely a crease, but a very minor one" → ACCEPT
- Low match + any severity: "This doesn't look like a crease at all" → REJECT
- Medium match + medium severity: "Might be a crease, not sure" → ESCALATE to VLM

Conflating them would lose information. The pipeline uses class_match for routing decisions and severity for grade computation.

## Three-Way Decision Routing

## Reference Evidence Policy

Clean-cover pixel diff and DINO reference-anomaly overlap are treated as
existence evidence, not grading consensus. When either signal overlaps a
detector box, the trust engine may lift that detector candidate from marginal
to confirmed for audit/review prioritization and records `diff_confirmed` or
`dino_corroborated` reason codes. These signals are intentionally stored as
`clean_diff_evidence` and `dino_reference_evidence` flags instead of being
added to `consensus_sources`.

The grading bar still requires harness judge confirmation unless an explicit
audit calibration policy overrides it. If judge confirmation is required and no
context/zoom/critic verdict is available, reference-backed detections remain
review-only and are excluded from detector-only degraded fallback grading.

### ACCEPT
Detection passes through to grade computation without VLM verification.

**Conditions (all must be true):**
- M2F mask is valid (non-empty, on correct device)
- class_match_score >= per-class `accept_above` threshold
- No conflicting signals from other features

### ESCALATE
Detection routes to the local Qwen-Codex reviewer/critic lanes for visual
confirmation.

**Conditions (any):**
- class_match_score is between reject and accept thresholds
- Mask exists but is weak (low quality score)
- Class is known but visual evidence is mixed
- Severity is ambiguous

### REJECT
Detection is dropped entirely.

**Conditions (any):**
- Mask is degenerate (empty or invalid)
- class_match_score <= per-class `reject_below` threshold
- Required physical cues are absent (e.g., no linear edges for crease)

**Safety override:** Critical classes (stain, corner_wear, foxing, surface_wear) with high YOLO confidence (>0.45) bypass heuristic rejection.

## Per-Class Thresholds

Defined in `CLASS_THRESHOLDS` dict in `heuristics_engine.py`:

```python
CLASS_THRESHOLDS = {
    "crease_bend":     {"accept_above": 0.55, "reject_below": 0.20},
    "spine_stress":    {"accept_above": 0.50, "reject_below": 0.15},
    "tear_chip":       {"accept_above": 0.55, "reject_below": 0.25},
    "stain":           {"accept_above": 0.50, "reject_below": 0.20},
    "foxing":          {"accept_above": 0.60, "reject_below": 0.25},
    "writing_marking": {"accept_above": 0.55, "reject_below": 0.20},
    "surface_wear":    {"accept_above": 0.45, "reject_below": 0.15},
    "corner_wear":     {"accept_above": 0.50, "reject_below": 0.20},
    ...
}
```

### How to Tune Per-Class Thresholds

1. Run in `log` mode to collect class_match_score distributions
2. Look at the telemetry: `HEURISTIC view=front_flat cls=crease_bend decision=accept match=0.72 ...`
3. If too many false accepts: raise `accept_above`
4. If too many false rejects: lower `reject_below`
5. If the escalation zone is too wide: narrow the gap between thresholds

**Rule of thumb:** Start conservative (wide escalation zone), tighten as you gain confidence from logs.

## Per-Class Feature Weights

Each analyzer computes features specific to that defect class:

| Class | Key Features | Weights |
|-------|-------------|---------|
| crease_bend | edge_density, linearity (Hough), contrast_delta | 0.40, 0.35, 0.25 |
| spine_stress | vertical_dominance (Sobel-X), thin_line_score, v_energy | 0.50, 0.30, 0.20 |
| tear_chip | perimeter/area ratio, jaggedness (1-solidity), edge_sharpness | 0.35, 0.35, 0.30 |
| stain | color_deviation (Delta-E LAB), saturation_anomaly, blob_compactness | 0.45, 0.30, 0.25 |
| foxing | brown_ratio (HSV), speckle_count, size_uniformity | 0.40, 0.35, 0.25 |
| writing_marking | contrast_score (Otsu), stroke_coherence, color_uniformity | 0.40, 0.35, 0.25 |
| surface_wear | texture_roughness (Laplacian var), low_contrast, diffuse_edges | 0.35, 0.35, 0.30 |
| corner_wear | corner_response (Harris), edge_density, texture_variance | 0.35, 0.35, 0.30 |

### How to Tune Feature Weights

Feature weights within each analyzer control the composite class_match_score. To adjust:

1. Edit the `class_match_score = (w1 * feat1 + w2 * feat2 + ...)` line in the analyzer
2. Weights must sum to 1.0
3. Increase weight on features that best discriminate true vs false positives
4. Use the `features` dict in heuristic results to see raw values

## Adding a New Defect Class

1. Create a new analyzer class extending `BaseAnalyzer`:
```python
class NewDefectAnalyzer(BaseAnalyzer):
    name = "new_defect"

    def analyze(self, crop, mask, yolo_confidence):
        # Extract class-specific features
        # Compute class_match_score and severity_signal
        return self._apply_decision(
            class_match_score, severity_signal, features,
            reason, self.name, mask_valid,
        )
```

2. Register in `ANALYZERS` dict:
```python
ANALYZERS["new_defect"] = NewDefectAnalyzer()
```

3. Add thresholds to `CLASS_THRESHOLDS`:
```python
"new_defect": {"accept_above": 0.50, "reject_below": 0.20},
```

4. Start with permissive thresholds and tighten based on log data.

Classes without a dedicated analyzer fall through to `FallbackAnalyzer`, which biases toward ESCALATE to avoid false rejections.

## Feature Flag: ENABLE_HEURISTICS_STAGE

Set via environment variable. Three modes:

| Mode | Behavior | Use When |
|------|----------|----------|
| `off` (default) | Engine not loaded, zero overhead | Production baseline |
| `log` | Engine runs, decisions logged, but NOT enforced | Calibration phase — compare decisions against VLM outcomes |
| `active` | Engine runs AND enforces accept/reject routing | After calibration confirms accuracy |

Example:
```bash
ENABLE_HEURISTICS_STAGE=log   # observe only
ENABLE_HEURISTICS_STAGE=active # enforce routing
```

## Inspecting Logs for Miscalibration

### Key log patterns

**Per-detection heuristic result:**
```
HEURISTIC front_flat cls=crease_bend decision=accept match=0.72 sev=0.45 [edges=0.134 lines=3 contrast=0.167]
```

**Per-view summary (in telemetry line):**
```
TELEMETRY bouncer_stats ... heur_accept=5 heur_escalate=3 heur_reject=1 heur_mode=log
```

### Signs of miscalibration

1. **High reject rate (>30%)**: Thresholds too aggressive. Lower `reject_below` for affected classes.
2. **Low accept rate (<20%)**: Accept thresholds too high. Lower `accept_above`.
3. **Class always escalates**: Features aren't discriminative enough for that class. Consider new features or wider accept zone.
4. **VLM disagrees with accepts**: Heuristics accepting things VLM would reject. Raise `accept_above`.
5. **VLM disagrees with rejects**: Heuristics dropping real defects. Lower `reject_below`.

### Calibration workflow

1. Set `ENABLE_HEURISTICS_STAGE=log`
2. Run batch of images through premium pipeline
3. Compare heuristic decisions vs VLM outcomes:
   - How many heuristic accepts did VLM confirm?
   - How many heuristic rejects did VLM find real?
4. Adjust thresholds per class
5. Repeat until reject false-positive rate < 5%
6. Switch to `ENABLE_HEURISTICS_STAGE=active`

## File Map

| File | Role |
|------|------|
| `app/services/heuristics_engine.py` | Core engine, all analyzers, decision policy |
| `app/services/premium_pipeline.py` | Integration (lines ~1945-1980 approx.) |
| `app/core/config.py` | `ENABLE_HEURISTICS_STAGE` setting |
| `app/services/HEURISTICS_ENGINE.md` | This document |
