import { describe, it, expect } from 'vitest';
import { calculateRoi } from './roiCalc';
import { RoiInput } from '../types/roi';
import { PriceData } from '../types/pricing';

describe('calculateRoi', () => {
    const baseInput: RoiInput = {
        issue: 'Test Issue',
        costs: {
            pressing: 10,
            grading: 20,
            shipping: 5,
            other: 0
        },
        currentGrade: '9.0',
        potentialGrade: '9.8'
    };

    it('returns unknown when no live prices are provided', () => {
        const result = calculateRoi(baseInput);

        expect(result.currentValue).toBe(0);
        expect(result.potentialValue).toBe(0);
        expect(result.priceSource).toBe('none');
        expect(result.estimatedProfit).toBe(0);
        expect(result.recommendation).toBe('unknown');
    });

    it('uses live prices when provided', () => {
        const livePrice: PriceData = {
            issue: 'Test Issue',
            grade: '9.0',
            currentPrice: 150,
            source: 'live',
            lastUpdated: Date.now(),
            stale: false
        };
        const potentialLivePrice: PriceData = {
            issue: 'Test Issue',
            grade: '9.8',
            currentPrice: 400,
            source: 'live',
            lastUpdated: Date.now(),
            stale: false
        };

        const result = calculateRoi({
            ...baseInput,
            livePrice,
            potentialLivePrice
        });

        expect(result.currentValue).toBe(150);
        expect(result.potentialValue).toBe(400);
        expect(result.priceSource).toBe('live');
        // Profit = 400 - 150 - 35 = 215
        expect(result.estimatedProfit).toBe(215);
    });

    it('does not make an ROI recommendation from a partial live quote', () => {
        const livePrice: PriceData = {
            issue: 'Test Issue',
            grade: '9.0',
            currentPrice: 150,
            source: 'live',
            lastUpdated: Date.now(),
            stale: false
        };

        const result = calculateRoi({
            ...baseInput,
            livePrice
        });

        expect(result.currentValue).toBe(150);
        expect(result.potentialValue).toBe(0);
        expect(result.priceSource).toBe('mixed');
        expect(result.estimatedProfit).toBe(0);
        expect(result.recommendation).toBe('unknown');
    });

    it('handles missing prices (none)', () => {
        const result = calculateRoi({
            ...baseInput,
            currentGrade: '0.1', // No static price
            potentialGrade: '0.2' // No static price
        });

        expect(result.currentValue).toBe(0);
        expect(result.potentialValue).toBe(0);
        expect(result.priceSource).toBe('none');
        expect(result.estimatedProfit).toBe(0);
        expect(result.recommendation).toBe('unknown');
    });

    it('recommends list_raw for low profit', () => {
        const result = calculateRoi({
            ...baseInput,
            livePrice: {
                issue: 'Test Issue', grade: '9.0', currentPrice: 100,
                source: 'live', lastUpdated: Date.now(), stale: false
            },
            potentialLivePrice: {
                issue: 'Test Issue', grade: '9.4', currentPrice: 150,
                source: 'live', lastUpdated: Date.now(), stale: false
            }
        });

        expect(result.estimatedProfit).toBe(15);
        expect(result.recommendation).toBe('list_raw');
    });

    it('recommends bulk_bin for negative profit', () => {
        const result = calculateRoi({
            ...baseInput,
            livePrice: {
                issue: 'Test Issue', grade: '9.0', currentPrice: 100,
                source: 'live', lastUpdated: Date.now(), stale: false
            },
            potentialLivePrice: {
                issue: 'Test Issue', grade: '9.2', currentPrice: 120,
                source: 'live', lastUpdated: Date.now(), stale: false
            }
        });

        expect(result.estimatedProfit).toBe(-15);
        expect(result.recommendation).toBe('bulk_bin');
    });

    it('propagates stale status and lastUpdated', () => {
        const lastUpdated = Date.now() - 10000;
        const livePrice: PriceData = {
            issue: 'Test Issue',
            grade: '9.0',
            currentPrice: 150,
            source: 'live',
            lastUpdated,
            stale: true
        };

        const result = calculateRoi({
            ...baseInput,
            livePrice
        });

        expect(result.isStale).toBe(true);
        expect(result.lastUpdated).toBe(lastUpdated);
    });

    describe('Grading Integration', () => {
        it('overrides grades from grading info', () => {
            const result = calculateRoi(baseInput, {
                finalGrade: '8.0',
                finalPotentialGrade: '9.0',
                deductionBreakdown: {},
                capsApplied: []
            });

            expect(result.currentGrade).toBe('8.0');
            expect(result.potentialGrade).toBe('9.0');
        });

        it('adds cap_page_quality tag', () => {
            const result = calculateRoi(baseInput, {
                finalGrade: '9.0',
                finalPotentialGrade: '9.0',
                deductionBreakdown: {},
                capsApplied: ['page_quality:cream']
            });

            expect(result.reasoningTags).toContain('cap_page_quality');
        });

        it('adds cap_staples tag', () => {
            const result = calculateRoi(baseInput, {
                finalGrade: '9.0',
                finalPotentialGrade: '9.0',
                deductionBreakdown: {},
                capsApplied: ['staple_rust']
            });

            expect(result.reasoningTags).toContain('cap_staples');
        });

        it('adds non_pressable_dominant tag when pressable share is low', () => {
            const result = calculateRoi(baseInput, {
                finalGrade: '9.0',
                finalPotentialGrade: '9.2',
                deductionBreakdown: {
                    'spine': 0.1, // pressable
                    'tears': 0.5, // non-pressable
                    'stains': 0.2 // non-pressable
                },
                capsApplied: []
            });

            // Total = 0.8, Pressable = 0.1, Share = 0.125 < 0.4
            expect(result.reasoningTags).toContain('non_pressable_dominant');
        });

        it('does not add non_pressable_dominant tag when pressable share is high', () => {
            const result = calculateRoi(baseInput, {
                finalGrade: '9.0',
                finalPotentialGrade: '9.6',
                deductionBreakdown: {
                    'spine': 0.5, // pressable
                    'corner': 0.2, // pressable
                    'tears': 0.1 // non-pressable
                },
                capsApplied: []
            });

            // Total = 0.8, Pressable = 0.7, Share = 0.875 > 0.4
            expect(result.reasoningTags).not.toContain('non_pressable_dominant');
        });

        it('surfaces backend defect risk tags', () => {
            const result = calculateRoi(baseInput, {
                finalGrade: '9.0',
                finalPotentialGrade: '9.6',
                deductionBreakdown: {
                    spine: 0.3,
                    corner: 0.3
                },
                capsApplied: [],
                defectRiskTags: ['high_defect_count', 'non_pressable_dominant']
            });

            expect(result.reasoningTags.filter(tag => tag === 'non_pressable_dominant')).toHaveLength(1);
            expect(result.reasoningTags).toContain('high_defect_count');
        });

        it('falls back to defect counts when risk tags missing', () => {
            const result = calculateRoi(baseInput, {
                finalGrade: '9.0',
                finalPotentialGrade: '9.4',
                deductionBreakdown: {
                    spine: 0.2,
                    corner: 0.2,
                    surface: 0.1
                },
                capsApplied: [],
                defectCountTotal: 7
            });

            expect(result.reasoningTags).toContain('high_defect_count');
        });
    });
});
