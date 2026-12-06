import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { authFetchJson } from '../api/apiClient';
import { CapturePhotoProvenance } from './CapturePhotoProvenance';
vi.mock('../api/apiClient', () => ({ authFetchJson: vi.fn() }));
describe('assessment source and time display', () => {
  it.each([
    ['web_photo_library', 'Selected in web browser'],
    ['android_photo_library', 'Selected in Android app'],
    ['ios_photo_library', 'Selected in iOS app'],
    ['authenticated_live', 'Source unknown'],
  ])('shows unknown capture time separately from %s selection and upload', async (captureSource, label) => {
    vi.mocked(authFetchJson).mockResolvedValue({ assets: [{ asset_id: 'a', state: 'current', slot: 'front_flat', capture_source: captureSource, captured_at: null, selected_at: '2026-09-12T12:00:00Z', uploaded_at: '2026-09-12T12:30:00Z' }, { asset_id: 'b', state: 'superseded', slot: 'back_flat' }] });
    render(<CapturePhotoProvenance submissionId="sub" />);
    const source = await screen.findByText(new RegExp(label));
    expect(source).toHaveTextContent('Reported capture time: Unknown'); expect(source).toHaveTextContent('Selected:'); expect(source).toHaveTextContent('Uploaded:'); expect(screen.queryByText('back flat')).not.toBeInTheDocument();
  });
  it('keeps photo-evidence limits visible when supplementary metadata is unavailable', async () => {
    vi.mocked(authFetchJson).mockRejectedValue(new Error('Offline'));
    render(<CapturePhotoProvenance submissionId="sub" />);
    expect(await screen.findByText(/Photo source and time details are unavailable/)).toBeInTheDocument();
    expect(screen.getByText(/Estimated grade and defect assessment/)).toBeInTheDocument();
  });
});
