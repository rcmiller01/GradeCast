import { renderHook, act, waitFor } from '@testing-library/react';
import { useBatchProcessing } from './useBatchProcessing';
import { vi, describe, it, expect, beforeEach, Mock } from 'vitest';
import { nodeApi } from '../api/nodeApi';
import { compressImage } from '../utils/compression';
import * as db from '../db/db';

// Mock dependencies
vi.mock('../api/nodeApi');
vi.mock('../utils/compression');
vi.mock('../utils/perf', () => ({
    measureAsync: async (_: string, fn: () => Promise<unknown>) => fn(),
}));
vi.mock('../api/pricing', () => ({
    fetchPrice: vi.fn().mockResolvedValue({
        currentPrice: 100,
        source: 'live'
    })
}));

// Mock db module
vi.mock('../db/db', () => ({
    saveScan: vi.fn(),
    saveBatchState: vi.fn().mockImplementation(async () => { }),
    getBatchState: vi.fn().mockImplementation(async () => ({ results: [] })),
    clearBatchState: vi.fn().mockImplementation(async () => { }),
}));

describe('useBatchProcessing', () => {
    beforeEach(() => {
        vi.resetAllMocks();
        (compressImage as Mock).mockResolvedValue('data:image/jpeg;base64,compressed');
        (nodeApi.analyzeImage as Mock).mockResolvedValue({
            current_grade: '9.8',
            potential_grade: '9.8',
            defects: [],
            roi: { estimated_profit: 10, recommendation: 'slab_candidate' }
        });

        // Reset db mocks to default behavior
        (db.saveBatchState as Mock).mockImplementation(async () => { });
        (db.getBatchState as Mock).mockImplementation(async () => ({ results: [] }));
    });

    const createMockFile = (name: string) => new File(['content'], name, { type: 'image/jpeg' });

    it('initializes with empty state', () => {
        const { result } = renderHook(() => useBatchProcessing());
        expect(result.current.results).toEqual([]);
        expect(result.current.isProcessing).toBe(false);
        expect(result.current.isCancelled).toBe(false);
    });

    it('processes files successfully', async () => {
        const { result } = renderHook(() => useBatchProcessing());
        const files = [createMockFile('test1.jpg')];

        await act(async () => {
            await result.current.processQueue(files);
        });

        await waitFor(() => {
            expect(result.current.results).toHaveLength(1);
            expect(result.current.results[0].status).toBe('complete');
        });

        expect(result.current.results[0].result?.current_grade).toBe('9.8');
        expect(db.saveScan).toHaveBeenCalled();
    });

    it('handles cancellation', async () => {
        const { result } = renderHook(() => useBatchProcessing());
        const files = [createMockFile('test1.jpg'), createMockFile('test2.jpg')];

        // Mock analyzeImage to hang so we can cancel it
        (nodeApi.analyzeImage as Mock).mockImplementation(async () => {
            return new Promise(() => { }); // Never resolves
        });

        await act(async () => {
            void result.current.processQueue(files);
        });

        // Wait for processing to start
        await waitFor(() => expect(result.current.isProcessing).toBe(true));

        // Cancel
        act(() => {
            result.current.cancelProcessing();
        });

        // Since the promise hangs, we can't await it easily without abort logic working perfectly.
        // But we can check if isCancelled is set.
        expect(result.current.isCancelled).toBe(true);

        // In a real scenario, the abort signal would cause the fetch to reject.
        // Here we just verify the state update.
    });

    it('restores interrupted state on mount', async () => {
        (db.getBatchState as Mock).mockResolvedValue({
            results: [
                { id: '1', fileName: 'test1.jpg', status: 'processing' },
                { id: '2', fileName: 'test2.jpg', status: 'pending' },
                { id: '3', fileName: 'test3.jpg', status: 'complete' }
            ]
        });

        const { result } = renderHook(() => useBatchProcessing());

        await waitFor(() => {
            expect(result.current.results).toHaveLength(3);
        });

        const processingItem = result.current.results.find(r => r.fileName === 'test1.jpg');
        const pendingItem = result.current.results.find(r => r.fileName === 'test2.jpg');
        const completeItem = result.current.results.find(r => r.fileName === 'test3.jpg');

        expect(processingItem?.status).toBe('cancelled');
        expect(processingItem?.error).toBe('Interrupted by reload');
        expect(pendingItem?.status).toBe('cancelled');
        expect(pendingItem?.error).toBe('Interrupted by reload');
        expect(completeItem?.status).toBe('complete');
    });

    it('saves state on change', async () => {
        const { result } = renderHook(() => useBatchProcessing());
        const files = [createMockFile('test1.jpg')];

        await act(async () => {
            await result.current.processQueue(files);
        });

        expect(db.saveBatchState).toHaveBeenCalled();
    });

    it('handles pricing failure gracefully', async () => {
        // Mock pricing failure
        const { fetchPrice } = await import('../api/pricing');
        (fetchPrice as Mock).mockRejectedValueOnce(new Error('Pricing failed'));

        const { result } = renderHook(() => useBatchProcessing());
        const files = [createMockFile('test1.jpg')];

        await act(async () => {
            await result.current.processQueue(files);
        });

        await waitFor(() => {
            expect(result.current.results[0].status).toBe('complete');
        });

        // Should still complete, just without ROI or with partial ROI
        expect(result.current.results[0].result).toBeDefined();
        // Since calculateRoi handles missing prices, we might still get a result but with 'none' or 'static' source
        // depending on how we implemented the catch block in useBatchProcessing.
        // In useBatchProcessing, we catch the error and log it, so roiResult remains undefined.
        expect(result.current.results[0].roi).toBeUndefined();
    });

    it('prevents race conditions on unmount', async () => {
        const { result, unmount } = renderHook(() => useBatchProcessing());
        const files = [createMockFile('test1.jpg')];

        // Mock slow pricing
        const { fetchPrice } = await import('../api/pricing');
        (fetchPrice as Mock).mockImplementation(async () => {
            await new Promise(resolve => setTimeout(resolve, 100));
            return null;
        });

        let promise: Promise<void>;
        await act(async () => {
            promise = result.current.processQueue(files);
        });

        unmount();

        // Should not throw
        await act(async () => {
            await promise;
        });
    });
});

vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'synthetic-owner' } }) }));
vi.mock('../auth/session', () => ({ sessionGeneration: () => 0, assertSession: vi.fn() }));
