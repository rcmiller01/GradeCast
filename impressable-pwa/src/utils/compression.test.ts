import { describe, it, expect, vi } from 'vitest';
import { compressImage } from './compression';

describe('compressImage', () => {
    it('compresses an image successfully', async () => {
        const file = new File(['content'], 'test.jpg', { type: 'image/jpeg' });
        const result = await compressImage(file);
        expect(result).toBe('data:image/jpeg;base64,mock-compressed');
    });

    it('fails gracefully if canvas context is missing', async () => {
        const file = new File(['content'], 'test.jpg', { type: 'image/jpeg' });

        // Mock context failure
        const originalGetContext = HTMLCanvasElement.prototype.getContext;
        HTMLCanvasElement.prototype.getContext = vi.fn(() => null);

        await expect(compressImage(file)).rejects.toThrow('Failed to get canvas context');

        // Restore
        HTMLCanvasElement.prototype.getContext = originalGetContext;
    });
});
