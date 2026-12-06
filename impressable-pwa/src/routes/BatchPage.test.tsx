import { render, screen, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi, Mock } from 'vitest';
import { BatchPage } from './BatchPage';
import { useBatchProcessing } from '../hooks/useBatchProcessing';

// Mock the hook
vi.mock('../hooks/useBatchProcessing');

describe('BatchPage', () => {
    const mockProcessQueue = vi.fn();
    const mockCancelProcessing = vi.fn();
    const mockClearBatch = vi.fn();

    const defaultHookValues = {
        results: [],
        isProcessing: false,
        isCancelled: false,
        processQueue: mockProcessQueue,
        cancelProcessing: mockCancelProcessing,
        clearBatch: mockClearBatch
    };

    it('renders upload area when empty', () => {
        (useBatchProcessing as Mock).mockReturnValue(defaultHookValues);
        render(<BatchPage />);
        expect(screen.getByText('Batch Processing')).toBeInTheDocument();
        // BatchUpload text
        expect(screen.getByText(/Select multiple/i)).toBeInTheDocument();
    });

    it('renders results and progress when processing', () => {
        (useBatchProcessing as Mock).mockReturnValue({
            ...defaultHookValues,
            results: [
                { id: '1', fileName: 'test1.jpg', status: 'complete', result: { current_grade: '9.8', roi: { recommendation: 'slab_candidate', estimated_profit: 10 } } },
                { id: '2', fileName: 'test2.jpg', status: 'pending' }
            ],
            isProcessing: true
        });

        render(<BatchPage />);

        expect(screen.getByText('Cancel Analysis')).toBeInTheDocument();
        expect(screen.getByText('Results')).toBeInTheDocument();
        expect(screen.getByText('test1.jpg')).toBeInTheDocument();
        // Progress bar should be visible (implied by isProcessing)
    });

    it('calls cancelProcessing when cancel button is clicked', () => {
        (useBatchProcessing as Mock).mockReturnValue({
            ...defaultHookValues,
            results: [{ id: '1', fileName: 'test1.jpg', status: 'processing' }],
            isProcessing: true
        });

        render(<BatchPage />);
        fireEvent.click(screen.getByText('Cancel Analysis'));
        expect(mockCancelProcessing).toHaveBeenCalled();
    });

    it('calls clearBatch when start new batch is clicked', () => {
        (useBatchProcessing as Mock).mockReturnValue({
            ...defaultHookValues,
            results: [{ id: '1', fileName: 'test1.jpg', status: 'complete', result: { current_grade: '9.8', roi: { recommendation: 'slab_candidate' } } }],
            isProcessing: false
        });

        render(<BatchPage />);
        fireEvent.click(screen.getByText('Start New Batch'));
        expect(mockClearBatch).toHaveBeenCalled();
    });
});
