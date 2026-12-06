import { describe, it, expect } from 'vitest';
import {
    bboxToNormalized,
    bboxFromNormalized,
    modelToNormalized,
    normalizedToModel,
    normalizedToCanvas,
    canvasToNormalized,
    snapToBounds,
    BBox
} from './bbox';

describe('bbox utilities', () => {
    it('round-trips between model and normalized spaces', () => {
        const bbox: BBox = [100, 50, 900, 950];
        const normalized = modelToNormalized(bbox, 1000, 1000);
        const restored = normalizedToModel(normalized, 1000, 1000);
        expect(restored).toEqual([100, 50, 900, 950]);
    });

    it('clamps and sorts during normalization', () => {
        const bbox: BBox = [800, 700, -50, -100];
        const normalized = bboxToNormalized(bbox, 640, 640);
        expect(normalized).toEqual([0, 0, 1, 1]);
    });

    it('respects clamp toggle', () => {
        const bbox: BBox = [700, 700, 800, 800];
        const normalized = bboxToNormalized(bbox, 640, 640, false);
        expect(normalized[0]).toBeGreaterThan(1);
    });

    it('converts between normalized and canvas coordinates', () => {
        const normalized: BBox = [0.1, 0.2, 0.3, 0.4];
        const canvas = normalizedToCanvas(normalized, 1200, 600);
        expect(canvas).toEqual([120, 120, 360, 240]);
        const back = canvasToNormalized(canvas, 1200, 600);
        expect(back).toEqual(normalized);
    });

    it('snaps to bounds and sorts', () => {
        const bbox: BBox = [1.5, -0.5, 0.25, 0.75];
        expect(snapToBounds(bbox)).toEqual([0.25, 0, 1, 0.75]);
    });

    it('throws on invalid dimensions', () => {
        expect(() => bboxToNormalized([0, 0, 1, 1], 0, 640)).toThrow();
        expect(() => bboxFromNormalized([0, 0, 1, 1], 640, 0)).toThrow();
    });
});
