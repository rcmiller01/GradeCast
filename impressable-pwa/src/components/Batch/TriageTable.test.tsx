import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { TriageTable } from './TriageTable';
import { BatchResult } from '../../types/batch';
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

describe('TriageTable', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    const mockResults: BatchResult[] = [
        {
            id: '1',
            fileName: 'test.jpg',
            status: 'complete',
            thumbnailUrl: 'data:image/png;base64,fake',
            result: {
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
            }
        }
    ];

    it('should call addToCollection when save button is clicked', async () => {
        mockAddToCollection.mockResolvedValue({ success: true });

        render(<TriageTable results={mockResults} />);

        const saveButton = screen.getByText('Save');
        fireEvent.click(saveButton);

        await waitFor(() => {
            expect(mockAddToCollection).toHaveBeenCalled();
            expect(screen.getByText('Saved')).toBeDefined();
            expect(toast.success).toHaveBeenCalledWith('Added to collection');
        });
    });

    it('should handle duplicate items', async () => {
        mockAddToCollection.mockResolvedValue({ success: false, message: 'Item already in collection' });

        render(<TriageTable results={mockResults} />);

        const saveButton = screen.getByText('Save');
        fireEvent.click(saveButton);

        await waitFor(() => {
            expect(mockAddToCollection).toHaveBeenCalled();
            expect(screen.getByText('Saved')).toBeDefined();
            expect(toast.info).toHaveBeenCalledWith('Item already in collection');
        });
    });
});
