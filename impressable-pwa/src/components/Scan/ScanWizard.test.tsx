import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { ScanWizard } from './ScanWizard';
import type { PremiumGradeResult } from '../../api/premiumApi';

vi.mock('./ImageUpload', () => ({
    ImageUpload: ({ onImageSelected }: { onImageSelected: (base64: string, file: File) => void }) => (
        <button onClick={() => onImageSelected('base64data', new File(['cover'], 'test.png', { type: 'image/png' }))}>
            Upload Image
        </button>
    )
}));

vi.mock('./SaveToCollectionModal', () => ({
    SaveToCollectionModal: ({ onSave }: { onSave: (identity: { title: string; issueNumber: string }) => void }) => (
        <button onClick={() => onSave({ title: 'Test Comic', issueNumber: '1' })}>
            Confirm Save
        </button>
    )
}));

const apiMocks = vi.hoisted(() => ({
    uploadPremiumView: vi.fn(),
    submitGradingJob: vi.fn(),
    pollJobStatus: vi.fn(),
    base64ToBlob: vi.fn(),
}));

vi.mock('../../api/premiumApi', () => ({
    uploadPremiumView: apiMocks.uploadPremiumView,
    submitGradingJob: apiMocks.submitGradingJob,
    pollJobStatus: apiMocks.pollJobStatus,
    base64ToBlob: apiMocks.base64ToBlob,
}));

function readModelResult(): PremiumGradeResult {
    return {
        metadata: {
            comic_id: 'comic-1',
            title: 'Test Comic',
            issue_number: '1',
            views_captured: ['front_flat', 'back_flat'],
        },
        accepted_defects: {
            total_count: 1,
            items: [{
                id: 'def-1',
                defect_type: 'spine_stress',
                confidence: 0.86,
                view: 'front_flat',
                severity_label: 'Minor',
            }],
        },
        review_required: {
            total_count: 0,
            items: [],
        },
        grade_report: {
            current_grade: '9.0',
            potential_grade: '9.4',
            grade_confidence: 0.82,
            pressing_recommendation: 'possible',
            pressing_improvement: 0.4,
        },
        provenance: {
            model_refs: {
                pipeline: 'premium-harness-test',
                yolo_sha256: 'abcdef123456',
            },
            policy_version: 'test-policy',
        },
    };
}

describe('ScanWizard', () => {
    const mockOnSaveWithIdentity = vi.fn();
    const mockOnReset = vi.fn();

    beforeEach(() => {
        vi.clearAllMocks();
        apiMocks.base64ToBlob.mockReturnValue(new Blob(['cover'], { type: 'image/png' }));
        apiMocks.uploadPremiumView.mockResolvedValue({
            view: 'front_flat',
            uploaded: true,
            filename: 'front_flat.jpg',
        });
        apiMocks.submitGradingJob.mockResolvedValue({
            job_id: 'pjob-1',
            comic_id: 'comic-1',
            status: 'complete',
            progress: 1,
            result: readModelResult(),
        });
    });

    it('renders the first premium step correctly', () => {
        render(<ScanWizard onSaveWithIdentity={mockOnSaveWithIdentity} onReset={mockOnReset} />);

        expect(screen.getByRole('heading', { name: 'Front Cover (Flat)' })).toBeInTheDocument();
    });

    it('uploads a premium view and enables the next step', async () => {
        render(<ScanWizard onSaveWithIdentity={mockOnSaveWithIdentity} onReset={mockOnReset} />);

        fireEvent.click(screen.getByText('Upload Image'));

        expect(screen.getByText('Uploading...')).toBeInTheDocument();

        await waitFor(() => {
            expect(apiMocks.uploadPremiumView).toHaveBeenCalledWith(
                expect.any(String),
                'front_flat',
                expect.any(Blob),
                'front_flat.jpg',
                undefined,
                false,
            );
        });

        expect(screen.getByText('✓ Front Cover (Flat) uploaded')).toBeInTheDocument();
        expect(screen.getByText('Next Step')).toBeInTheDocument();
    });

    it('advances to the back cover step', async () => {
        render(<ScanWizard onSaveWithIdentity={mockOnSaveWithIdentity} onReset={mockOnReset} />);

        fireEvent.click(screen.getByText('Upload Image'));
        await waitFor(() => screen.getByText('Next Step'));
        fireEvent.click(screen.getByText('Next Step'));

        expect(screen.getAllByText('Back Cover (Flat)').length).toBeGreaterThan(0);
    });

    it('runs premium grading and saves the read-model result', async () => {
        render(<ScanWizard onSaveWithIdentity={mockOnSaveWithIdentity} onReset={mockOnReset} />);

        fireEvent.click(screen.getByText('Upload Image'));
        await waitFor(() => screen.getByText('Next Step'));
        fireEvent.click(screen.getByText('Next Step'));

        apiMocks.uploadPremiumView.mockResolvedValueOnce({
            view: 'back_flat',
            uploaded: true,
            filename: 'back_flat.jpg',
        });
        fireEvent.click(screen.getByText('Upload Image'));
        await waitFor(() => screen.getByText('Run Premium Grade'));
        fireEvent.click(screen.getByText('Run Premium Grade'));

        await waitFor(() => {
            expect(screen.getByText('Premium Grading Report')).toBeInTheDocument();
        });
        expect(screen.getByText('9.0')).toBeInTheDocument();
        expect(screen.getByText('premium-harness-test')).toBeInTheDocument();
        expect(screen.getByText('spine stress')).toBeInTheDocument();

        fireEvent.click(screen.getByText('Save to Collection'));
        fireEvent.click(screen.getByText('Confirm Save'));

        expect(mockOnSaveWithIdentity).toHaveBeenCalledWith(
            expect.objectContaining({
                final_grade: '9.0',
                final_potential_grade: '9.4',
                defect_count_total: 1,
            }),
            expect.objectContaining({
                front_cover: 'base64data',
                back_cover: 'base64data',
            }),
            expect.objectContaining({
                title: 'Test Comic',
                issueNumber: '1',
            }),
        );
    });
});
