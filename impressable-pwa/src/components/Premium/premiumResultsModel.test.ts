import { describe, expect, it } from 'vitest';

import fullFixture from '../../test/fixtures/premium-read-model-full.json';
import minimalFixture from '../../test/fixtures/premium-read-model-minimal.json';
import pressingFixture from '../../test/fixtures/premium-read-model-pressing.json';
import type { FinalPremiumResult } from '../../types/premiumJob';
import {
    buildGradingJourney,
    buildPageQuality,
    buildPressability,
    composeConditionSummary,
    composeDefectNote,
    normalizePremiumResult,
} from './premiumResultsModel';

const full = fullFixture as unknown as FinalPremiumResult;
const minimal = minimalFixture as unknown as FinalPremiumResult;
const pressing = pressingFixture as unknown as FinalPremiumResult;

describe('premium results model', () => {
    it('uses the confirmed grade without inventing a confidence reading', () => {
        const audited = { ...full, grade_report: { ...full.grade_report, grade_confidence: null, audit_locked: true } };
        const calculate = buildGradingJourney(audited).find(step => step.key === 'calculate');
        expect(calculate?.summary).toContain('Confirmed grade');
        expect(calculate?.summary).not.toContain('confidence');
    });
    it('marks every full-evidence journey step complete only from backing fields', () => {
        const steps = buildGradingJourney(full);

        expect(steps).toHaveLength(5);
        expect(steps.map((step) => [step.key, step.status])).toEqual([
            ['identify', 'complete'],
            ['compare', 'complete'],
            ['assess', 'complete'],
            ['calculate', 'complete'],
            ['confirm', 'complete'],
        ]);
        expect(steps[0].summary).toContain('Cover OCR + GCD');
        expect(steps[1].summary).toContain('Clean-reference or DINO');
    });

    it('degrades the minimal payload without implying evidence passed', () => {
        const steps = buildGradingJourney(minimal);

        expect(steps.map((step) => [step.key, step.status])).toEqual([
            ['identify', 'partial'],
            ['compare', 'unavailable'],
            ['assess', 'partial'],
            ['calculate', 'partial'],
            ['confirm', 'partial'],
        ]);
        expect(steps.every((step) => step.status !== 'complete')).toBe(true);
    });

    it('always exposes missing page-quality evidence as unavailable', () => {
        expect(buildPageQuality(full)).toMatchObject({
            status: 'complete',
            label: 'Off White',
        });
        expect(buildPageQuality(minimal)).toEqual({
            status: 'unavailable',
            label: 'Unavailable',
            summary: 'No page-quality capture modality was supplied; no page-quality conclusion was made.',
        });
        expect(buildPageQuality(pressing).status).toBe('unavailable');
    });

    it('composes grader notes exclusively from structured defect fields', () => {
        const defect = normalizePremiumResult(full).defects[0];
        const note = composeDefectNote(defect);

        expect(note).toBe(
            'Major Crease evidence at Bottom Right Corner. Localized horizontal geometry; aligned to recorded structural geometry; color break recorded.',
        );
        expect(note).not.toContain('IGNORE THIS MODEL PROSE');
        expect(note).not.toContain('FREE FORM VLM');
    });

    it('composes a deterministic whole-book condition summary', () => {
        expect(composeConditionSummary(full)).toBe(
            'The recorded 7.5 grade sits in the Fine range. The strongest structured drivers are Major Crease Bend (-1.1) and Moderate Spine Stress (-0.5). Grade confidence is high at 89%, with 1 proposal still pending review.',
        );
    });

    it('derives pressing candidates and a probability-weighted range from structured fields', () => {
        const model = buildPressability(pressing);

        expect(model.pressableDefects.map((defect) => defect.id)).toEqual(['press-01', 'press-02']);
        expect(model.upsideRange).toEqual([0.5, 1]);
        expect(model.economics).toBe(
            'Probability-weighted ROI is 167% against $90 in listed pressing and grading costs.',
        );
    });

    it('normalizes a pre-WO raw result without requiring the read-model projection', () => {
        const legacy: FinalPremiumResult = {
            comic_title: 'Legacy Comic',
            issue_number: '7',
            current_grade: 8,
            grade_confidence: 0.7,
            defects: [{
                id: 'legacy-1',
                defect_type: 'corner_wear',
                severity: 'minor',
                confidence: 0.75,
                bbox: [0.1, 0.1, 0.2, 0.2],
                slot: 'front_cover',
                pressable: false,
                source: 'legacy',
                vlm_verified: true,
            }],
        };

        const normalized = normalizePremiumResult(legacy);

        expect(normalized.isLegacy).toBe(true);
        expect(normalized.defects[0].bbox).toEqual([100, 100, 200, 200]);
        expect(() => buildGradingJourney(normalized)).not.toThrow();
    });
});
