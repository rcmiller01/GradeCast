import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { useCollection } from './useCollection';
import * as collectionDB from '../storage/collectionDB';
import { AnalyzeResponse } from '../types/nodeTypes';
import { RoiResult } from '../types/roi';

// Mock collectionDB
vi.mock('../storage/collectionDB', () => ({
    addCollectionItem: vi.fn().mockResolvedValue(undefined),
    getAllCollectionItems: vi.fn().mockResolvedValue([])
}));

describe('useCollection', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        vi.stubGlobal('crypto', { randomUUID: () => 'test-uuid' });
    });

    const mockAnalysis: AnalyzeResponse = {
        issue_id: 'Test Issue',
        current_grade: '9.0',
        potential_grade: '9.8',
        defects: [],
        roi: {
            current_value: 100,
            potential_value: 200,
            estimated_profit: 80,
            press_cost: 10,
            grading_fee: 10,
            recommendation: 'slab_candidate'
        },
        mode: 'fast',
        model_version: '1.0'
    };

    const mockRoi: RoiResult = {
        currentValue: 100,
        potentialValue: 200,
        estimatedProfit: 80,
        priceSource: 'static',
        recommendation: 'slab_candidate',
        isStale: false,
        currentGrade: '9.0',
        potentialGrade: '9.8',
        reasoningTags: []
    };

    it('should add item to collection successfully', async () => {
        const { result } = renderHook(() => useCollection());

        let resultObj: { success: boolean } = { success: false };
        await act(async () => {
            resultObj = await result.current.addToCollection(mockAnalysis, mockRoi, 'data:image/png;base64,fake');
        });

        expect(resultObj.success).toBe(true);
        expect(collectionDB.addCollectionItem).toHaveBeenCalled();
    });

    it('should handle DB errors', async () => {
        vi.mocked(collectionDB.addCollectionItem).mockRejectedValueOnce(new Error('DB Error'));
        const { result } = renderHook(() => useCollection());

        let resultObj: { success: boolean } = { success: false };
        await act(async () => {
            resultObj = await result.current.addToCollection(mockAnalysis, mockRoi, 'data:image/png;base64,fake');
        });

        expect(resultObj.success).toBe(false);
        expect(result.current.error).toBe('DB Error');
    });
});
