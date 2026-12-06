import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { AnalyzeResult } from './AnalyzeResult';
import { AnalyzeResponse } from '../../types/nodeTypes';
import { toast } from 'sonner';

// Mock sonner
vi.mock('sonner', () => ({
    toast: {
        success: vi.fn(),
        error: vi.fn(),
        info: vi.fn()
    }
}));

// Mock useCollection
const mockAddToCollection = vi.fn();
vi.mock('../../hooks/useCollection', () => ({
    useCollection: () => ({
        addToCollection: mockAddToCollection,
        isAdding: false
    })
}));

describe('AnalyzeResult', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    const mockResult: AnalyzeResponse = {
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

    // Prices are off for the alpha (M2.8): an old scan is shown without its value, profit or costs.
    it('shows no value, profit or cost from an old scan', () => {
        const { container } = render(<AnalyzeResult result={{ ...mockResult, fmv_current: 120, fmv_potential: 300, fmv_source: 'composite' } as AnalyzeResponse} />);
        expect(container.textContent).not.toMatch(/\$/);
        expect(screen.queryByText('Fair Market Value')).toBeNull();
        expect(screen.queryByText(/Est\. Profit|Current Value|Potential Value/)).toBeNull();
        expect(screen.getByText('9.0')).toBeDefined();                    // the grade is still shown
    });

    it('should call addToCollection when save button is clicked', async () => {
        mockAddToCollection.mockResolvedValue({ success: true });

        render(<AnalyzeResult result={mockResult} image="data:image/png;base64,fake" />);

        const saveButton = screen.getByText('Save to Collection');
        fireEvent.click(saveButton);

        await waitFor(() => {
            expect(mockAddToCollection).toHaveBeenCalled();
            expect(screen.getByText('Saved')).toBeDefined();
            expect(toast.success).toHaveBeenCalledWith('Added to collection');
        });
    });

    it('should handle duplicate items', async () => {
        mockAddToCollection.mockResolvedValue({ success: false, message: 'Item already in collection' });

        render(<AnalyzeResult result={mockResult} image="data:image/png;base64,fake" />);

        const saveButton = screen.getByText('Save to Collection');
        fireEvent.click(saveButton);

        await waitFor(() => {
            expect(mockAddToCollection).toHaveBeenCalled();
            expect(screen.getByText('Saved')).toBeDefined(); // Should still show Saved
            expect(toast.info).toHaveBeenCalledWith('Item already in collection');
        });
    });
    it('should open feedback modal when report button is clicked', async () => {
        render(<AnalyzeResult result={mockResult} image="data:image/png;base64,fake" isPro />);

        const reportButton = screen.getByText('Report Press Result');
        fireEvent.click(reportButton);

        expect(screen.getByText('Did you press this book?')).toBeDefined();
        expect(screen.getByText('Improved')).toBeDefined();
    });
});
