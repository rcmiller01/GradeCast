import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { CollectionPage } from './CollectionPage';
import { BrowserRouter } from 'react-router-dom';
import { CollectionItem } from '../types/collection';
import { downloadTextFile } from '../utils/download';

// Mock useCollection
const mockUseCollection = vi.fn();
vi.mock('../components/CompletedCaptureReviews', () => ({ CompletedCaptureReviews: () => null }));
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'collection-test' } }) }));
vi.mock('../hooks/useCollection', () => ({
    useCollection: () => mockUseCollection()
}));

// Mock download utility
vi.mock('../utils/download', () => ({
    downloadTextFile: vi.fn()
}));

describe('CollectionPage', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('should show loading state', () => {
        mockUseCollection.mockReturnValue({
            items: [],
            loading: true,
            error: null,
            refresh: vi.fn()
        });

        render(<CollectionPage />);
        expect(screen.getByText('Loading collection...')).toBeDefined();
    });

    it('should show error state', () => {
        mockUseCollection.mockReturnValue({
            items: [],
            loading: false,
            error: 'Test Error',
            refresh: vi.fn()
        });

        render(<CollectionPage />);
        expect(screen.getByText('Error: Test Error')).toBeDefined();
        expect(screen.getByText('Retry')).toBeDefined();
    });

    it('should show empty state', () => {
        mockUseCollection.mockReturnValue({
            items: [],
            loading: false,
            error: null,
            refresh: vi.fn()
        });

        render(
            <BrowserRouter>
                <CollectionPage />
            </BrowserRouter>
        );
        expect(screen.getByText('No collection copies saved.')).toBeDefined();
        expect(screen.getByRole('link', {name: 'Open audit queue'})).toHaveAttribute('href', '/audit-queue');
    });

    it('should render collection items and summary', () => {
        const mockItems: CollectionItem[] = [
            {
                id: '1',
                issue: 'Amazing Fantasy #15',
                currentGrade: '4.0',
                potentialGrade: '6.0',
                defects: [],
                pressabilityScore: 80,
                roi: {
                    currentValue: 1000,
                    potentialValue: 2000,
                    estimatedProfit: 800,
                    priceSource: 'static',
                    recommendation: 'slab_candidate',
                    isStale: false,
                    currentGrade: '4.0',
                    potentialGrade: '6.0',
                    reasoningTags: []
                },
                currentPriceSource: null,
                potentialPriceSource: null,
                estimatedProfit: 800,
                recommendation: 'slab_candidate',
                dateAdded: Date.now(),
                lastAnalyzed: Date.now(),
                images: ['img1.jpg'],
                notes: ''
            },
            {
                id: '2',
                issue: 'X-Men #1',
                currentGrade: '8.0',
                potentialGrade: '9.0',
                defects: [],
                pressabilityScore: 90,
                roi: {
                    currentValue: 500,
                    potentialValue: 800,
                    estimatedProfit: 200,
                    priceSource: 'static',
                    recommendation: 'slab_candidate',
                    isStale: false,
                    currentGrade: '8.0',
                    potentialGrade: '9.0',
                    reasoningTags: []
                },
                currentPriceSource: null,
                potentialPriceSource: null,
                estimatedProfit: 200,
                recommendation: 'press',
                dateAdded: Date.now(),
                lastAnalyzed: Date.now(),
                images: ['img2.jpg'],
                notes: ''
            }
        ];

        mockUseCollection.mockReturnValue({
            items: mockItems,
            loading: false,
            error: null,
            refresh: vi.fn()
        });

        render(
            <BrowserRouter>
                <CollectionPage />
            </BrowserRouter>
        );

        // Check Summary
        expect(screen.getByText('Total Books')).toBeDefined();
        expect(screen.getByText('2')).toBeDefined();
        expect(screen.getByText('$1500.00')).toBeDefined(); // Total Current Value
        expect(screen.getByText('$2800.00')).toBeDefined(); // Total Potential Value

        // Check Table
        expect(screen.getByText('Amazing Fantasy #15')).toBeDefined();
        expect(screen.getByText('X-Men #1')).toBeDefined();
        expect(screen.getByText('$1000.00')).toBeDefined(); // Item 1 FMV (currentValue)
        expect(screen.getByText('slab candidate')).toBeDefined();
        expect(screen.getByText('press')).toBeDefined();
    });

    // Export functionality tests
    describe('Export functionality', () => {
        it('should render export buttons when items exist', () => {
            const mockItems: CollectionItem[] = [
                {
                    id: '1',
                    issue: 'Amazing Fantasy #15',
                    currentGrade: '4.0',
                    potentialGrade: '6.0',
                    defects: [],
                    pressabilityScore: 80,
                    roi: {
                        currentValue: 1000,
                        potentialValue: 2000,
                        estimatedProfit: 800,
                        priceSource: 'static',
                        recommendation: 'slab_candidate',
                        isStale: false,
                        currentGrade: '4.0',
                        potentialGrade: '6.0',
                        reasoningTags: []
                    },
                    currentPriceSource: null,
                    potentialPriceSource: null,
                    estimatedProfit: 800,
                    recommendation: 'slab_candidate',
                    dateAdded: Date.now(),
                    lastAnalyzed: Date.now(),
                    images: ['img1.jpg'],
                    notes: ''
                }
            ];

            mockUseCollection.mockReturnValue({
                items: mockItems,
                loading: false,
                error: null,
                refresh: vi.fn()
            });

            render(
                <BrowserRouter>
                    <CollectionPage />
                </BrowserRouter>
            );

            expect(screen.getByText('Export CSV')).toBeDefined();
            expect(screen.getByText('Export JSON')).toBeDefined();
        });

        it('should export CSV when Export CSV button is clicked', async () => {
            const mockItems: CollectionItem[] = [
                {
                    id: 'test-1',
                    issue: 'X-Men #1',
                    currentGrade: '8.0',
                    potentialGrade: '9.0',
                    defects: [],
                    pressabilityScore: 90,
                    roi: {
                        currentValue: 500,
                        potentialValue: 800,
                        estimatedProfit: 200,
                        priceSource: 'static',
                        recommendation: 'list_raw',
                        isStale: false,
                        currentGrade: '8.0',
                        potentialGrade: '9.0',
                        reasoningTags: []
                    },
                    currentPriceSource: null,
                    potentialPriceSource: null,
                    estimatedProfit: 200,
                    recommendation: 'press',
                    dateAdded: 1638316800000,
                    lastAnalyzed: 1638403200000,
                    images: [],
                    notes: '',
                    filename: 'xmen1.jpg'
                }
            ];

            mockUseCollection.mockReturnValue({
                items: mockItems,
                loading: false,
                error: null,
                refresh: vi.fn()
            });

            const { getByText } = render(
                <BrowserRouter>
                    <CollectionPage />
                </BrowserRouter>
            );

            const exportButton = getByText('Export CSV');
            exportButton.click();

            // Verify downloadTextFile was called
            expect(downloadTextFile).toHaveBeenCalledWith(
                'collection.csv',
                expect.stringContaining('id,issue,currentGrade'), // Should contain header
                'text/csv'
            );

            // Verify CSV content includes test data
            const csvContent = (downloadTextFile as ReturnType<typeof vi.fn>).mock.calls[0][1];
            expect(csvContent).toContain('test-1');
            expect(csvContent).toContain('X-Men #1');
        });

        it('should export JSON when Export JSON button is clicked', async () => {
            const mockItems: CollectionItem[] = [
                {
                    id: 'test-2',
                    issue: 'Hulk #181',
                    currentGrade: '7.0',
                    potentialGrade: '8.5',
                    defects: [],
                    pressabilityScore: 75,
                    roi: {
                        currentValue: 300,
                        potentialValue: 600,
                        estimatedProfit: 200,
                        priceSource: 'static',
                        recommendation: 'slab_candidate',
                        isStale: false,
                        currentGrade: '7.0',
                        potentialGrade: '8.5',
                        reasoningTags: []
                    },
                    currentPriceSource: null,
                    potentialPriceSource: null,
                    estimatedProfit: 200,
                    recommendation: 'slab_candidate',
                    dateAdded: 1638316800000,
                    lastAnalyzed: 1638403200000,
                    images: [],
                    notes: 'First Wolverine'
                }
            ];

            mockUseCollection.mockReturnValue({
                items: mockItems,
                loading: false,
                error: null,
                refresh: vi.fn()
            });

            const { getByText } = render(
                <BrowserRouter>
                    <CollectionPage />
                </BrowserRouter>
            );

            const exportButton = getByText('Export JSON');
            exportButton.click();

            // Verify downloadTextFile was called
            expect(downloadTextFile).toHaveBeenCalledWith(
                'collection.json',
                expect.any(String),
                'application/json'
            );

            // Verify JSON content is valid and contains test data
            const jsonContent = (downloadTextFile as ReturnType<typeof vi.fn>).mock.calls[0][1];
            const parsed = JSON.parse(jsonContent);
            expect(parsed).toHaveLength(1);
            expect(parsed[0].id).toBe('test-2');
            expect(parsed[0].issue).toBe('Hulk #181');
            expect(parsed[0].notes).toBe('First Wolverine');
        });

        it('should allow export with empty collection', () => {
            mockUseCollection.mockReturnValue({
                items: [],
                loading: false,
                error: null,
                refresh: vi.fn()
            });

            render(
                <BrowserRouter>
                    <CollectionPage />
                </BrowserRouter>
            );

            // Export buttons should exist even with empty collection
            expect(screen.getByText('Export CSV')).toBeDefined();
            expect(screen.getByText('Export JSON')).toBeDefined();

            // Click CSV export
            const csvButton = screen.getByText('Export CSV');
            csvButton.click();

            // Should export header-only CSV
            expect(downloadTextFile).toHaveBeenCalledWith(
                'collection.csv',
                'id,issue,currentGrade,potentialGrade,estimatedProfit,recommendation,currentValue,potentialValue,dateAdded,lastAnalyzed,filename,defects,pressabilityScore,notes',
                'text/csv'
            );

            // Click JSON export
            const jsonButton = screen.getByText('Export JSON');
            jsonButton.click();

            // Should export empty JSON array
            expect(downloadTextFile).toHaveBeenCalledWith(
                'collection.json',
                '[]',
                'application/json'
            );
        });
    });

    describe('Manual Grade Entry', () => {
        it('should allow editing grade', async () => {
            const mockUpdateGrade = vi.fn().mockResolvedValue({ success: true });
            mockUseCollection.mockReturnValue({
                items: [{
                    id: '1',
                    issue: 'Test Issue',
                    currentGrade: '9.0',
                    potentialGrade: '9.8',
                    roi: {
                        estimatedProfit: 100,
                        currentValue: 0,
                        potentialValue: 0,
                        priceSource: 'static',
                        recommendation: 'slab_candidate',
                        isStale: false,
                        currentGrade: '9.0',
                        potentialGrade: '9.8',
                        reasoningTags: []
                    },
                    estimatedProfit: 100,
                    images: [],
                    dateAdded: Date.now(),
                    defects: [],
                    recommendation: 'slab_candidate'
                }],
                loading: false,
                error: null,
                refresh: vi.fn(),
                updateGrade: mockUpdateGrade
            });

            render(
                <BrowserRouter>
                    <CollectionPage />
                </BrowserRouter>
            );

            // Click edit button
            const editButton = screen.getByTitle('Edit Grade');
            fireEvent.click(editButton);

            // Change grade
            const inputs = screen.getAllByRole('textbox');
            fireEvent.change(inputs[0], { target: { value: '9.2' } });

            // Save
            const saveButton = screen.getByText('Save');
            fireEvent.click(saveButton);

            expect(mockUpdateGrade).toHaveBeenCalledWith('1', '9.2', '9.8');
        });
    });
});
