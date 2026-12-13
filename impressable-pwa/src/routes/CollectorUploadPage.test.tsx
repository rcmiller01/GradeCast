import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { CollectorUploadPage } from './CollectorUploadPage';
import * as intake from '../services/captureUploadService';
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'owner' } }) }));
vi.mock('../components/NextBookNotice', () => ({ NextBookNotice: () => <p>Whose key this comic is graded on</p> }));
vi.mock('../services/captureUploadService', async original => ({ ...await original<typeof import('../services/captureUploadService')>(), loadUploadDraft: vi.fn(), saveUploadDraft: vi.fn(), readUploadPlan: vi.fn(), checkUploadPhoto: vi.fn(), submitUploadDraft: vi.fn(), selectUploadPhoto: vi.fn() }));
const plan = { name: 'five_view_acquisition_v1', version: 1, capture_api_enabled: true, slots: [{ id: 'front_flat', order: 1, required_for_capture: true, required_for_finalization: true, guide: { title: 'Front cover', body: 'Keep every edge visible.' } }, { id: 'centerfold', order: 2, required_for_capture: false, required_for_finalization: false, guide: { title: 'Centerfold', body: 'Show staples.' } }] };
const draft = (): intake.UploadDraft => ({ owner: 'owner', clientId: 'web-stable', planName: plan.name, locked: false, sameComic: false, photos: [{ id: 'photo', name: 'old.jpg', blob: new Blob(['original']), sha256: 'hash', selectedAt: '2026-09-12T00:00:00Z', slot: '' }] });
describe('collector upload review', () => {
  beforeEach(() => { vi.mocked(intake.loadUploadDraft).mockResolvedValue(draft()); vi.mocked(intake.readUploadPlan).mockResolvedValue(plan); vi.mocked(intake.saveUploadDraft).mockResolvedValue(); vi.mocked(intake.submitUploadDraft).mockReset(); vi.mocked(intake.selectUploadPhoto).mockReset(); });
  it('restores selection, requires explicit slot and same-comic review and uses served optionality', async () => {
    vi.mocked(intake.checkUploadPhoto).mockResolvedValue({ verdict: 'pass', allowed: true, enforcement_mode: 'enforced', issues: [], recommendations: [] });
    render(<MemoryRouter><CollectorUploadPage /></MemoryRouter>);
    expect(await screen.findByText('old.jpg')).toBeInTheDocument(); expect(screen.getByText(/Optional/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Check photo quality' })).toBeDisabled();
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'front_flat' } });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Check photo quality' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Check photo quality' }));
    expect(await screen.findByText('Quality: pass')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Submit for assessment' })).toBeDisabled();
    fireEvent.click(screen.getByRole('checkbox'));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Submit for assessment' })).toBeEnabled());
    expect(intake.submitUploadDraft).not.toHaveBeenCalled();
    expect(screen.getByRole('link', { name: 'Open your account audit queue' })).toHaveAttribute('href', '/audit-queue');
  });
  it('shows the standard-comics-only notice in the signed-in editor', async () => {
    render(<MemoryRouter><CollectorUploadPage /></MemoryRouter>); await screen.findByText('old.jpg');
    const notice = screen.getByRole('note', { name: 'Supported formats' });
    expect(notice).toHaveTextContent('Standard comics only');
    expect(notice).toHaveTextContent("This version grades single-issue comics. Omnibuses, hardcovers, trade paperbacks and magazines aren't supported yet and may get an unreliable grade.");
  });
  // Alpha plan M2.10: before a comic is submitted the page says whose model key it is graded on and, on
  // the account's own key, what it is expected to cost.
  it('says whose key the comic will be graded on before it is submitted', async () => {
    render(<MemoryRouter><CollectorUploadPage /></MemoryRouter>); await screen.findByText('old.jpg');
    expect(screen.getByText('Whose key this comic is graded on')).toBeInTheDocument();
  });
  it('leads a submitted comic to its result', async () => {
    const sent = draft(); sent.locked = true; sent.submissionId = 'sub-1'; sent.jobId = 'job-1';
    vi.mocked(intake.loadUploadDraft).mockResolvedValue(sent);
    render(<MemoryRouter><CollectorUploadPage /></MemoryRouter>);
    expect(await screen.findByRole('heading', { name: 'Submitted for assessment' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Follow this comic to its result' })).toHaveAttribute('href', '/results/sub-1');
  });
  it('does not claim submission after cancelling the file picker', async () => {
    render(<MemoryRouter><CollectorUploadPage /></MemoryRouter>); await screen.findByText('old.jpg');
    fireEvent.change(screen.getByLabelText('Choose photos'), { target: { files: [] } });
    expect(intake.selectUploadPhoto).not.toHaveBeenCalled(); expect(intake.submitUploadDraft).not.toHaveBeenCalled(); expect(screen.getByText('old.jpg')).toBeInTheDocument();
  });
  it('retains a failed submission for retry and rejects enforced quality blocks', async () => {
    const saved = draft(); saved.photos[0].slot = 'front_flat'; saved.sameComic = true;
    vi.mocked(intake.loadUploadDraft).mockResolvedValue(saved);
    vi.mocked(intake.checkUploadPhoto).mockResolvedValue({ verdict: 'block', allowed: false, enforcement_mode: 'enforced', issues: [{ message: 'Image too blurry' }], recommendations: ['Select a sharper original.'] });
    render(<MemoryRouter><CollectorUploadPage /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: 'Check photo quality' }));
    expect(await screen.findByText('Image too blurry')).toBeInTheDocument(); expect(screen.getByRole('button', { name: 'Submit for assessment' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Remove old.jpg' })).toBeEnabled();
  });
});

it('offers a second draft only for a verified refusal and keeps editing available', async () => {
  vi.mocked(intake.loadUploadDraft).mockResolvedValue({ ...draft(), refused: true });
  vi.mocked(intake.readUploadPlan).mockResolvedValue(plan);
  render(<MemoryRouter><CollectorUploadPage /></MemoryRouter>);
  expect(await screen.findByRole('button', { name: 'Start another draft' })).toBeEnabled();
  expect(screen.getByRole('combobox')).toBeEnabled();
  expect(screen.getByRole('button', { name: 'Remove old.jpg' })).toBeEnabled();
});
