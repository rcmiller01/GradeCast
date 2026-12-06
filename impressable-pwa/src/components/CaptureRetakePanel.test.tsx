import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { CaptureRetakePanel } from './CaptureRetakePanel';
import { beginRetakePlan, readRetakePlan, relaunchCurrentPhotos, type RetakePlan } from '../services/captureRetakeService';

vi.mock('../services/captureRetakeService', async original => ({
  ...await original<typeof import('../services/captureRetakeService')>(),
  beginRetakePlan: vi.fn(), readRetakePlan: vi.fn(), relaunchCurrentPhotos: vi.fn(),
}));
const plan = (block = true): RetakePlan => ({
  plan_id: 'plan', plan_hash: 'a'.repeat(64), status: 'available', submission_id: 'comic', source_job_id: 'job',
  current_policy_version: 'current', required_block_slots: block ? ['front_angled'] : [], warning_slots: ['back_flat'],
  selected_slots: [], kept_slots: ['front_flat', 'back_flat'],
  issues: [...(block ? [{ slot: 'front_angled', verdict: 'block' as const, reasons: ['blur'], asset_id: 'a', sha256: 'b'.repeat(64) }] : []),
    { slot: 'back_flat', verdict: 'warn', reasons: ['blur'], asset_id: 'b', sha256: 'c'.repeat(64) }],
  slot_plan: { slots: [{ id: 'front_flat' }, { id: 'front_angled' }, { id: 'back_flat' }] },
});

describe('targeted retake recovery', () => {
  beforeEach(() => vi.clearAllMocks());

  it('names the blocked view and keeps other photos without automatically starting anything', async () => {
    vi.mocked(readRetakePlan).mockResolvedValue(plan());
    vi.mocked(beginRetakePlan).mockResolvedValue({ ...plan(), status: 'started', selected_slots: ['front_angled'] });
    render(<CaptureRetakePanel submissionId="comic" jobId="job" onRelaunched={vi.fn()} />);
    await screen.findByRole('heading', { name: 'Views to review' });
    expect(screen.getByText(/Retake required/)).toBeInTheDocument();
    expect(beginRetakePlan).not.toHaveBeenCalled();
    expect(relaunchCurrentPhotos).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: 'Relaunch set with saved photos' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retake these views on phone' }));
    await screen.findByRole('heading', { name: 'Ready to retake on your phone' });
    expect(beginRetakePlan).toHaveBeenCalledWith(plan(), []);
    expect(relaunchCurrentPhotos).not.toHaveBeenCalled();
  });

  it('requires explicit warning acceptance before relaunching saved photos', async () => {
    vi.mocked(readRetakePlan).mockResolvedValue(plan(false));
    vi.mocked(relaunchCurrentPhotos).mockResolvedValue({});
    const done = vi.fn();
    render(<CaptureRetakePanel submissionId="comic" jobId="job" onRelaunched={done} />);
    const button = await screen.findByRole('button', { name: 'Relaunch set with saved photos' });
    expect(button).toBeDisabled();
    fireEvent.click(screen.getByRole('checkbox', { name: /I reviewed these warnings/ }));
    fireEvent.click(button);
    await waitFor(() => expect(done).toHaveBeenCalledOnce());
    expect(relaunchCurrentPhotos).toHaveBeenCalledWith(plan(false), true);
  });

  it('reports a failed check without creating a retake plan', async () => {
    vi.mocked(readRetakePlan).mockRejectedValue(new Error('The source job changed.'));
    render(<CaptureRetakePanel submissionId="comic" jobId="job" onRelaunched={vi.fn()} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('source job changed');
    expect(beginRetakePlan).not.toHaveBeenCalled();
    expect(relaunchCurrentPhotos).not.toHaveBeenCalled();
  });
});
