/**
 * Local Premium Inference Stub
 *
 * Simulates the on-device YOLO + Mask2Former pipeline that will run
 * offline on the user's device once the real ONNX/WebGPU runtime is wired.
 *
 * Current status: STUB (deterministic fake output).
 *
 * When real on-device models are ready, replace the body of
 * _runYolo() and _runMask2Former() with actual ONNX Runtime Web calls.
 * The stage callbacks, result schema, and surrounding orchestration
 * remain unchanged — only the inference functions need to change.
 *
 * Stage callbacks allow the UI to show progressive status messages:
 *   preprocessing    → "Preparing images…"
 *   yolo_inference   → "Detecting defects…" (0-1 progress float)
 *   mask2former_inference → "Refining detections…" (0-1 progress float)
 *   postprocess      → "Finalising grade…"
 */

import { sha256 } from './captureBuffer';
import type {
    DerivedDefect,
    LocalPremiumResult,
    Mask2FormerSummary,
    PremiumSlot,
    YoloDetection,
} from '../types/premiumJob';

// ---------------------------------------------------------------------------
// Stage callback interface
// ---------------------------------------------------------------------------

export interface InferenceStageCallbacks {
    onPreprocessing?: () => void;
    onYoloInference?: (progress: number, slot: PremiumSlot) => void;
    onMask2FormerInference?: (progress: number, slot: PremiumSlot) => void;
    onPostprocess?: () => void;
}

// ---------------------------------------------------------------------------
// Defect taxonomy (mirrors backend 16 classes)
// ---------------------------------------------------------------------------

const DEFECT_CLASSES: Array<{ name: string; pressable: boolean }> = [
    { name: 'spine_stress', pressable: true },
    { name: 'corner_wear', pressable: true },
    { name: 'crease_bend', pressable: true },
    { name: 'surface_wear', pressable: true },
    { name: 'stain', pressable: false },
    { name: 'foxing', pressable: false },
    { name: 'writing_marking', pressable: false },
    { name: 'tear_chip', pressable: false },
    { name: 'tape', pressable: false },
    { name: 'spine_issue', pressable: false },
    { name: 'water_damage', pressable: false },
    { name: 'color_fading', pressable: false },
];

const SEVERITY_BANDS = ['negligible', 'minor', 'moderate', 'major', 'severe'] as const;

// ---------------------------------------------------------------------------
// Deterministic pseudo-random (seeded by image hash)
// ---------------------------------------------------------------------------

class SeededRng {
    private seed: number;
    constructor(seed: number) {
        this.seed = seed;
    }
    next(): number {
        // mulberry32
        this.seed |= 0;
        this.seed = (this.seed + 0x6d2b79f5) | 0;
        let t = Math.imul(this.seed ^ (this.seed >>> 15), 1 | this.seed);
        t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
        return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    }
    int(min: number, max: number): number {
        return Math.floor(this.next() * (max - min + 1)) + min;
    }
    float(min: number, max: number): number {
        return this.next() * (max - min) + min;
    }
    choice<T>(arr: T[]): T {
        return arr[Math.floor(this.next() * arr.length)];
    }
}

function seedFromHash(hash: string): number {
    // Use first 8 hex chars of hash as a uint32 seed
    return parseInt(hash.slice(0, 8), 16) || 0x1234abcd;
}

// ---------------------------------------------------------------------------
// Stub inference per-slot
// ---------------------------------------------------------------------------

async function _runYolo(
    _imageBytes: ArrayBuffer,
    slot: PremiumSlot,
    rng: SeededRng,
): Promise<YoloDetection[]> {
    // TODO: replace with ONNX Runtime Web inference on real YOLO model
    const count = rng.int(1, 4);
    const detections: YoloDetection[] = [];
    for (let i = 0; i < count; i++) {
        const cls = rng.choice(DEFECT_CLASSES);
        const x1 = rng.float(0.02, 0.45);
        const y1 = rng.float(0.02, 0.45);
        detections.push({
            defect_type: cls.name,
            bbox: [
                parseFloat(x1.toFixed(3)),
                parseFloat(y1.toFixed(3)),
                parseFloat((x1 + rng.float(0.1, 0.5)).toFixed(3)),
                parseFloat((y1 + rng.float(0.1, 0.5)).toFixed(3)),
            ],
            confidence: parseFloat(rng.float(0.35, 0.92).toFixed(3)),
            slot,
        });
    }
    return detections;
}

async function _runMask2Former(
    yoloDetections: YoloDetection[],
    slot: PremiumSlot,
    rng: SeededRng,
): Promise<Mask2FormerSummary[]> {
    // TODO: replace with Mask2Former ONNX inference
    return yoloDetections.map((det) => ({
        defect_type: det.defect_type,
        mask_present: rng.next() > 0.2,
        mask_iou: parseFloat(rng.float(0.52, 0.91).toFixed(3)),
        confidence: parseFloat((det.confidence * rng.float(0.9, 1.1)).toFixed(3)),
        slot,
    }));
}

function _deriveFinalDefects(
    yolo: YoloDetection[],
    m2f: Mask2FormerSummary[],
    rng: SeededRng,
): DerivedDefect[] {
    return yolo.map((det, i) => {
        const m = m2f[i];
        const cls = DEFECT_CLASSES.find((c) => c.name === det.defect_type) ??
            { name: det.defect_type, pressable: false };
        const conf = m ? (det.confidence + m.confidence) / 2 : det.confidence;
        return {
            id: `${det.slot}_${i}_${det.defect_type}`,
            defect_type: det.defect_type,
            severity: rng.choice(SEVERITY_BANDS as unknown as string[]) as DerivedDefect['severity'],
            confidence: parseFloat(conf.toFixed(3)),
            bbox: det.bbox,
            slot: det.slot,
            pressable: cls.pressable,
            source: m ? 'yolo_m2f' : 'yolo',
        };
    });
}

function _estimateGrade(defects: DerivedDefect[]): { current: number; potential: number } {
    const severity_weights: Record<string, number> = {
        negligible: 0.05,
        minor: 0.15,
        moderate: 0.4,
        major: 0.8,
        severe: 1.5,
    };
    const totalPenalty = defects.reduce(
        (acc, d) => acc + (severity_weights[d.severity] ?? 0.2),
        0,
    );
    const current = Math.max(1.0, Math.min(9.8, 9.8 - totalPenalty));
    const pressableReduction = defects
        .filter((d) => d.pressable)
        .reduce((acc, d) => acc + (severity_weights[d.severity] ?? 0.2), 0);
    const potential = Math.min(9.8, current + pressableReduction * 0.7);
    // Snap to nearest 0.5
    const snap = (v: number) => Math.round(v * 2) / 2;
    return { current: snap(current), potential: snap(potential) };
}

// ---------------------------------------------------------------------------
// Main entry point
// ---------------------------------------------------------------------------

/**
 * Run the local (on-device) premium inference pipeline.
 *
 * @param jobId     - Used to seed deterministic stub output.
 * @param images    - Map of slot → raw image ArrayBuffer (from captureBuffer).
 * @param callbacks - Optional stage progress callbacks for UI updates.
 * @returns         LocalPremiumResult schema.
 */
export async function runLocalPremiumInference(
    jobId: string,
    images: Partial<Record<PremiumSlot, ArrayBuffer>>,
    callbacks: InferenceStageCallbacks = {},
): Promise<LocalPremiumResult> {
    // Step 1: fingerprint each image to seed deterministic output
    callbacks.onPreprocessing?.();
    const slotHashes: Record<string, string> = {};
    for (const [slot, buf] of Object.entries(images)) {
        if (buf) {
            slotHashes[slot] = await sha256(buf);
        }
    }
    // Combined seed across all slots
    const combinedSeed = Object.values(slotHashes)
        .reduce((acc, h) => acc ^ seedFromHash(h), seedFromHash(jobId));
    const rng = new SeededRng(combinedSeed);

    const allYolo: YoloDetection[] = [];
    const allM2f: Mask2FormerSummary[] = [];
    const slots = Object.keys(images) as PremiumSlot[];

    // Step 2: YOLO pass per slot
    for (let i = 0; i < slots.length; i++) {
        const slot = slots[i];
        callbacks.onYoloInference?.(i / slots.length, slot);
        const buf = images[slot];
        if (!buf) continue;
        const hash = slotHashes[slot] ?? 'deadbeef';
        const slotRng = new SeededRng(seedFromHash(hash));
        const detections = await _runYolo(buf, slot, slotRng);
        allYolo.push(...detections);
        // Small async yield to keep UI responsive
        await new Promise((r) => setTimeout(r, 120));
    }

    // Step 3: Mask2Former refinement per slot
    const yoloBySlot = slots.reduce<Partial<Record<PremiumSlot, YoloDetection[]>>>(
        (acc, s) => ({ ...acc, [s]: allYolo.filter((d) => d.slot === s) }),
        {},
    );
    for (let i = 0; i < slots.length; i++) {
        const slot = slots[i];
        callbacks.onMask2FormerInference?.(i / slots.length, slot);
        const slotDetections = yoloBySlot[slot] ?? [];
        const slotRng = new SeededRng(seedFromHash(slotHashes[slot] ?? 'cafe') + 1);
        const m2f = await _runMask2Former(slotDetections, slot, slotRng);
        allM2f.push(...m2f);
        await new Promise((r) => setTimeout(r, 80));
    }

    // Step 4: derive final defects + grade
    callbacks.onPostprocess?.();
    const derivedDefects = _deriveFinalDefects(allYolo, allM2f, rng);
    const { current, potential } = _estimateGrade(derivedDefects);

    const result: LocalPremiumResult = {
        schema_version: '1.0',
        job_id: jobId,
        pipeline: 'yolo_mask2former_local',
        pipeline_version: 'stub_1.0',
        generated_at: Date.now(),
        slots_processed: slots,
        yolo_detections: allYolo,
        mask2former_summaries: allM2f,
        derived_defects: derivedDefects,
        current_grade_estimate: current,
        potential_grade_estimate: potential,
        confidence: parseFloat(rng.float(0.6, 0.82).toFixed(3)),
        is_stub: true,
    };
    return result;
}
