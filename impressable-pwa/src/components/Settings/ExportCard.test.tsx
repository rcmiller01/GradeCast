// Export from Settings (alpha plan M2.9). The file is the server's whole export of the account's
// collection (M2.4), the same one the collection list offers.
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ExportCard } from './ExportCard';
import { collectionApi } from '../../api/collectionApi';
import { downloadBlob } from '../../utils/download';

vi.mock('../../api/collectionApi', () => ({ collectionApi: { exportFile: vi.fn() } }));
vi.mock('../../utils/download', () => ({ downloadBlob: vi.fn() }));

beforeEach(() => vi.clearAllMocks());

describe('export my collection', () => {
    it.each([['Export as CSV', 'csv'], ['Export as JSON', 'json']] as const)('%s saves the file the server made', async (button, format) => {
        const blob = new Blob(['x']);
        vi.mocked(collectionApi.exportFile).mockResolvedValue({ blob, filename: `gradecast-collection.${format}` });
        render(<ExportCard />);
        fireEvent.click(screen.getByRole('button', { name: button }));
        await waitFor(() => expect(downloadBlob).toHaveBeenCalledWith(`gradecast-collection.${format}`, blob));
        expect(collectionApi.exportFile).toHaveBeenCalledWith(format);
    });

    it('says what is in the file', () => {
        render(<ExportCard />);
        const card = screen.getByRole('region', { name: 'Export' });
        expect(card).toHaveTextContent('every comic in your collection and your wantlist');
        expect(card).toHaveTextContent('what you paid');
    });

    it('says so when the export could not be made, and lets the person try again', async () => {
        vi.mocked(collectionApi.exportFile).mockRejectedValue(new Error('The server answered 503.'));
        render(<ExportCard />);
        fireEvent.click(screen.getByRole('button', { name: 'Export as CSV' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('could not be made');
        expect(downloadBlob).not.toHaveBeenCalled();
        expect(screen.getByRole('button', { name: 'Export as CSV' })).toBeEnabled();
    });
});
