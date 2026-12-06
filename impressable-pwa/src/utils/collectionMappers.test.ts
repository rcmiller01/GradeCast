import { describe, it, expect, vi } from 'vitest';
import { createCollectionItemFromAnalysis } from './collectionMappers';
import type { AnalyzeResponse } from '../types/nodeTypes';
import type { RoiResult } from '../types/roi';

describe('createCollectionItemFromAnalysis', () => {
    it('should map analysis and ROI to CollectionItem correctly', () => {
        const mockAnalysis: AnalyzeResponse = {
            issue_id: 'internal-catalog-id',
            comic_name: 'Test Issue #1',
            current_grade: '8.0',
            potential_grade: '9.0',
            defects: [{
                id: 'd1', type: 'crease', confidence: 0.9,
                color_break: false,
                pressability: 'high',
                fix_method_category: 'press',
                safety_level: 'high',
                expected_grade_delta_min: 0,
                expected_grade_delta_max: 0,
                bbox: [0, 0, 0, 0]
            }],
            roi: {
                current_value: 50,
                potential_value: 100,
                press_cost: 15,
                grading_fee: 25,
                estimated_profit: 10,
                recommendation: 'list_raw'
            },
            mode: 'fast',
            model_version: '1.0'
        };

        const mockRoi: RoiResult = {
            currentValue: 50,
            potentialValue: 100,
            estimatedProfit: 10,
            priceSource: 'static',
            recommendation: 'list_raw',
            isStale: false,
            currentGrade: '8.0',
            potentialGrade: '9.0',
            reasoningTags: []
        };

        const images = ['img1', 'img2'];

        // Mock randomUUID
        const uuid = '1234-5678';
        vi.stubGlobal('crypto', { randomUUID: () => uuid });

        const item = createCollectionItemFromAnalysis(mockAnalysis, mockRoi, images);

        expect(item.id).toBe(uuid);
        expect(item.issue).toBe('Test Issue #1');
        expect(item.currentGrade).toBe('8.0');
        expect(item.potentialGrade).toBe('9.0');
        expect(item.defects).toHaveLength(1);
        expect(item.roi).toEqual(mockRoi);
        expect(item.estimatedProfit).toBe(10);
        expect(item.recommendation).toBe('list_raw');
        expect(item.images).toEqual(images);
        expect(item.pressabilityScore).toBe(90); // 100 - 10*1
        expect(item.dateAdded).toBeDefined();
        expect(item.lastAnalyzed).toBeDefined();
    });
});
