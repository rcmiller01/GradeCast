import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ImageUpload } from './ImageUpload';

const apiMocks = vi.hoisted(() => ({
    checkImageQuality: vi.fn(),
}));

vi.mock('../../api/nodeApi', () => ({
    checkImageQuality: apiMocks.checkImageQuality,
}));

function report(verdict: 'warn' | 'block') {
    const severity = verdict === 'block' ? 'severe' : 'moderate';
    return {
        overall_score: verdict === 'block' ? 25 : 65,
        passed: false,
        issues: [{
            issue: 'blur',
            severity,
            score: 25,
            message: 'Hold the camera steady.',
            details: {},
        }],
        recommendations: ['Retake the photo.'],
        metadata: { width: 1200, height: 1800 },
        verdict,
        allowed: false,
        requires_acknowledgment: verdict === 'warn',
        acknowledged: false,
    };
}

describe('ImageUpload premium quality gate', () => {
    beforeEach(() => vi.clearAllMocks());

    it('does not offer a proceed action for a severe block', async () => {
        apiMocks.checkImageQuality.mockResolvedValue(report('block'));
        const onImageSelected = vi.fn();
        const { container } = render(
            <ImageUpload
                onImageSelected={onImageSelected}
                qualityMode="premium"
            />,
        );

        fireEvent.change(container.querySelector('input[type="file"]')!, {
            target: {
                files: [new File(['cover'], 'cover.jpg', { type: 'image/jpeg' })],
            },
        });

        await screen.findByText('Image Quality Issues Detected');
        expect(screen.queryByText('Proceed Anyway')).not.toBeInTheDocument();
        expect(onImageSelected).not.toHaveBeenCalled();
    });

    it('records explicit acknowledgment for a moderate warning', async () => {
        apiMocks.checkImageQuality.mockResolvedValue(report('warn'));
        const onImageSelected = vi.fn();
        const { container } = render(
            <ImageUpload
                onImageSelected={onImageSelected}
                qualityMode="premium"
            />,
        );

        fireEvent.change(container.querySelector('input[type="file"]')!, {
            target: {
                files: [new File(['cover'], 'cover.jpg', { type: 'image/jpeg' })],
            },
        });
        fireEvent.click(await screen.findByText('Acknowledge & Continue'));

        await waitFor(() => {
            expect(onImageSelected).toHaveBeenCalledWith(
                expect.any(String),
                expect.any(File),
                expect.objectContaining({
                    acknowledged: true,
                    qualityGate: expect.objectContaining({
                        verdict: 'warn',
                        acknowledged: true,
                        acknowledgment_source: 'premium_upload_warning',
                    }),
                }),
            );
        });
    });
});
