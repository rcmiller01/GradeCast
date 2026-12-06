import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { PremiumUploadPage } from './PremiumUploadPage';
import { PREMIUM_SLOTS, SLOT_HINTS } from '../types/premiumJob';

const mocks = vi.hoisted(() => ({
    checkImageQualityFile: vi.fn(),
    storeImage: vi.fn(),
    runLocalPremiumInference: vi.fn(),
}));

vi.mock('../api/nodeApi', () => ({
    checkImageQualityFile: mocks.checkImageQualityFile,
}));

vi.mock('../services/captureBuffer', () => ({
    storeImage: mocks.storeImage,
}));

vi.mock('../services/localPremiumInference', () => ({
    runLocalPremiumInference: mocks.runLocalPremiumInference,
}));

vi.mock('../db/premiumJobDB', () => ({
    savePremiumJob: vi.fn(),
}));

vi.mock('../services/premiumSyncWorker', () => ({
    default: { start: vi.fn() },
}));

vi.mock('../components/ComicID/ComicSearchTypeahead', () => ({
    ComicSearchTypeahead: () => null,
}));

function qualityReport(verdict: 'warn' | 'block') {
    const severity = verdict === 'warn' ? 'moderate' : 'severe';
    return {
        overall_score: verdict === 'warn' ? 65 : 20,
        passed: false,
        issues: [{
            issue: 'glare',
            severity,
            score: 20,
            message: 'Adjust the light.',
            details: {},
        }],
        recommendations: ['Retake without direct glare.'],
        metadata: { width: 1200, height: 1800 },
        verdict,
        allowed: false,
        requires_acknowledgment: verdict === 'warn',
        acknowledged: false,
    };
}

function passingQualityReport() {
    return {
        overall_score: 100,
        passed: true,
        issues: [],
        recommendations: [],
        metadata: { width: 1200, height: 1800 },
        verdict: 'pass',
        allowed: true,
        requires_acknowledgment: false,
        acknowledged: false,
    };
}

function imageFile(): File {
    const file = new File(['cover'], 'front.jpg', { type: 'image/jpeg' });
    Object.defineProperty(file, 'arrayBuffer', {
        configurable: true,
        value: async () => new Uint8Array([1, 2, 3]).buffer,
    });
    return file;
}

function renderPage() {
    return render(
        <MemoryRouter>
            <PremiumUploadPage />
        </MemoryRouter>,
    );
}

describe('PremiumUploadPage quality gate', () => {
    beforeEach(() => {
        mocks.storeImage.mockResolvedValue({
            opfs_filename: 'front.jpg',
            hash: 'abc123',
            size_bytes: 3,
        });
    });

    it('blocks a severe slot with no proceed affordance', async () => {
        mocks.checkImageQualityFile.mockResolvedValue(qualityReport('block'));
        const { container } = renderPage();
        fireEvent.click(
            screen.getByTitle('Square-on, flat. Primary defect detection.'),
        );
        fireEvent.change(container.querySelector('input[type="file"]')!, {
            target: { files: [imageFile()] },
        });

        await screen.findByText('Image Quality Issues Detected');
        expect(screen.queryByText('Proceed Anyway')).not.toBeInTheDocument();
        expect(mocks.storeImage).not.toHaveBeenCalled();
    });

    it('persists a warned slot only after acknowledgment', async () => {
        mocks.checkImageQualityFile.mockResolvedValue(qualityReport('warn'));
        const { container } = renderPage();
        fireEvent.click(
            screen.getByTitle('Square-on, flat. Primary defect detection.'),
        );
        fireEvent.change(container.querySelector('input[type="file"]')!, {
            target: { files: [imageFile()] },
        });

        fireEvent.click(await screen.findByText('Acknowledge & Continue'));
        await waitFor(() => expect(mocks.storeImage).toHaveBeenCalledOnce());
        expect(await screen.findByText('warn')).toBeInTheDocument();
    });

    it('revokes the preview of a captured view when the page closes', async () => {
        // The unmount cleanup used to read slotPreviews from the first render ({}), so no preview
        // URL was ever revoked; an eslint-disable on its dependency list hid that.
        mocks.checkImageQualityFile.mockResolvedValue(passingQualityReport());
        const created = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:front-preview');
        const revoked = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
        try {
            const { container, unmount } = renderPage();
            fireEvent.click(screen.getByTitle(SLOT_HINTS[PREMIUM_SLOTS[0]]));
            fireEvent.change(container.querySelector('input[type="file"]')!, {
                target: { files: [imageFile()] },
            });
            await waitFor(() => expect(mocks.storeImage).toHaveBeenCalledOnce());
            await waitFor(() => expect(created).toHaveBeenCalled());
            expect(revoked).not.toHaveBeenCalledWith('blob:front-preview');
            unmount();
            expect(revoked).toHaveBeenCalledWith('blob:front-preview');
        } finally {
            created.mockRestore();
            revoked.mockRestore();
        }
    });

    it('submits captured views without exposing the synthetic local grade', async () => {
        mocks.checkImageQualityFile.mockResolvedValue(passingQualityReport());
        const { container } = renderPage();
        const input = container.querySelector('input[type="file"]')!;
        for (const [index, slot] of PREMIUM_SLOTS.entries()) {
            fireEvent.click(screen.getByTitle(SLOT_HINTS[slot]));
            fireEvent.change(input, {
                target: { files: [imageFile()] },
            });
            await waitFor(() =>
                expect(mocks.storeImage).toHaveBeenCalledTimes(index + 1),
            );
        }

        expect(
            screen.queryByRole('button', { name: /synthetic local analysis/i }),
        ).not.toBeInTheDocument();
        expect(mocks.runLocalPremiumInference).not.toHaveBeenCalled();
        expect(
            await screen.findByRole('button', { name: 'Upload & Finalize' }),
        ).toBeInTheDocument();
    });
});
