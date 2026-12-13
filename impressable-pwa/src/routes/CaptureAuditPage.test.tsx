import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { CaptureAuditPage } from './CaptureAuditPage';
import { CaptureReviewWriter, listCaptureQueue, type CaptureReview, type ReviewMutation } from '../services/captureQueueService';
import { refreshAuditCaseImageUrls } from '../services/coverImportAuditService';
import type { CaptureAuditAdapter } from './AuditPage';
import type { AuditCase } from '../types/audit';
import { buildCollectionItemFromAuditCases } from './AuditPage';
import { getAllCollectionItems } from '../storage/collectionDB';
import type { CollectionItem } from '../types/collection';

vi.mock('../api/collectionApi', () => ({ collectionApi: {
  isOnline: vi.fn(async () => true), list: vi.fn(async () => []), add: vi.fn(),
} }));

vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'owner' } }) }));
vi.mock('../services/captureQueueService', async original => ({ ...await original<typeof import('../services/captureQueueService')>(), listCaptureQueue: vi.fn() }));
vi.mock('../services/coverImportAuditService', () => ({ refreshAuditCaseImageUrls: vi.fn() }));
const Fixture = ({ capture, name }: { capture: CaptureAuditAdapter; name: string }) => <div>
  <p>{name}</p>
  {capture.comicNamedAbove && <p>Comic named above</p>}
  <button onClick={() => capture.onChange(capture.initialCases.map(c => ({ ...c, title: 'Edited' })), capture.selectedCaseId, false)}>Edit fixture</button>
  <button onClick={() => void capture.onComplete(capture.initialCases, false).catch(() => {})}>Finish fixture</button>
  <button onClick={() => void capture.onComplete(capture.initialCases, false, 'grade').catch(() => {})}>See grade fixture</button>
</div>;
vi.mock('./AuditPage', () => ({
  AuditPage: ({ capture }: { capture: CaptureAuditAdapter }) => <Fixture capture={capture} name="Full editor" />,
  buildCollectionItemFromAuditCases: vi.fn(),
}));
vi.mock('./GuidedAudit', () => ({
  GuidedAudit: ({ capture, guide }: { capture: CaptureAuditAdapter; guide?: { version: string } }) =>
    <Fixture capture={capture} name={`Guided audit, guide ${guide?.version ?? 'absent'}`} />,
}));

const cases = [{ id: 'capture:one:front_flat', title: 'Synthetic comic', view: 'front_flat',
  imageUrl: 'capture_asset:one:photo', submittedCoverImageUri: 'capture_asset:one:photo', proposals: [], auditLog: [] }] as unknown as AuditCase[];
const ack = (body: ReviewMutation): CaptureReview => ({ ...body, submission_id: 'one', version: body.version + 1 });

function installWriter(send = vi.fn(async (_id: string, body: ReviewMutation) => ack(body))) {
  const writer = new CaptureReviewWriter('owner:one', 'one', { version: 0, job_id: 'job',
    draft: { cases, selected_case_id: cases[0].id, state: 'in_review', review_everything: false }, pending: null, dirty: false },
  send, vi.fn(async () => {}));
  vi.spyOn(CaptureReviewWriter, 'open').mockResolvedValue(writer);
  return { writer, send };
}
function openEditor() {
  return render(<MemoryRouter initialEntries={['/audit-queue/one']}><Routes>
    <Route path="/audit-queue/:submissionId" element={<CaptureAuditPage />} />
    <Route path="/audit-queue" element={<h1>Remaining queue</h1>} />
    <Route path="/results/one" element={<h1>Grade for one</h1>} />
    <Route path="/collection/list" element={<h1>My collection</h1>} />
  </Routes></MemoryRouter>);
}

describe('capture review save lifecycle', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.localStorage.clear();
    vi.mocked(listCaptureQueue).mockResolvedValue({ items: [], counts: {}, next_cursor: null });
    vi.mocked(refreshAuditCaseImageUrls).mockImplementation(async current => current.map(c => ({ ...c, imageUrl: 'blob:fixture' })));
  });

  it('flushes durable edits when leaving before the autosave debounce', async () => {
    const { send } = installWriter(); const page = openEditor();
    fireEvent.click(await screen.findByRole('button', { name: 'Edit fixture' }));
    expect(send).not.toHaveBeenCalled();
    page.unmount();
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    expect(send.mock.calls[0][1].cases[0].title).toBe('Edited');
  });

  it('opens this grade directly after one confirmed save without waiting on the queue', async () => {
    vi.mocked(listCaptureQueue).mockClear();
    const { send } = installWriter();
    openEditor();
    const finish = await screen.findByRole('button', { name: 'See grade fixture' });
    fireEvent.click(finish); fireEvent.click(finish);
    expect(await screen.findByText('Grade for one')).toBeInTheDocument();
    expect(send).toHaveBeenCalledTimes(1);
    expect(listCaptureQueue).not.toHaveBeenCalled();
  });

  it('keeps a confirmed save when the next book lookup fails', async () => {
    vi.mocked(listCaptureQueue).mockRejectedValueOnce(new Error('Offline'));
    installWriter(); openEditor();
    fireEvent.click(await screen.findByRole('button', { name: 'Finish fixture' }));
    expect(await screen.findByRole('link', { name: 'See your grade' })).toHaveAttribute('href', '/results/one');
    expect(await screen.findByRole('alert')).toHaveTextContent('Review saved');
  });

  it('stays on the comic after a lost completion response and safely retries', async () => {
    const send = vi.fn(async (_id: string, body: ReviewMutation) => ack(body));
    send.mockRejectedValueOnce(new Error('Connection lost'));
    installWriter(send); openEditor();
    fireEvent.click(await screen.findByRole('button', { name: 'Finish fixture' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Connection lost');
    expect(screen.queryByText('Remaining queue')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Edit fixture' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Retry save' }));
    expect(await screen.findByRole('heading', { name: 'Audit completed' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'See your grade' })).toHaveAttribute('href', '/results/one');
    expect(send.mock.calls[1][1]).toEqual(send.mock.calls[0][1]);
  });

  it('says what comic the audit is of', async () => {
    const { writer } = installWriter();
    writer.identity = { title: 'Synthetic comic', issue_number: '4', publisher: null, year: null, gcd_issue_id: null,
      name: 'Synthetic comic #4', source: 'cover', read: null };
    openEditor();
    const card = await screen.findByRole('region', { name: 'This comic' });
    expect(card).toHaveTextContent('Synthetic comic #4');
    expect(card).toHaveTextContent('Read from the cover');
    expect(screen.getByText('Comic named above')).toBeInTheDocument();       // the editor is told its own name boxes are not the place
  });

  it('does not point the editor at a card that is not there', async () => {
    installWriter(); openEditor();                                              // an older server sends no name
    await screen.findByRole('button', { name: 'Edit fixture' });
    expect(screen.queryByRole('region', { name: 'This comic' })).toBeNull();
    expect(screen.queryByText('Comic named above')).toBeNull();
  });

  it('opens the guided audit by default and hands it the guide the server sent', async () => {
    const { writer } = installWriter();
    writer.guide = { version: 'g1', bands: [], check_by_eye: [], offered: [], kinds: {} };
    openEditor();
    expect(await screen.findByText('Guided audit, guide g1')).toBeInTheDocument();
    expect(screen.queryByText('Full editor')).not.toBeInTheDocument();
  });

  it('switches to the full editor, saves first, and remembers the choice', async () => {
    const { send } = installWriter(); openEditor();
    fireEvent.click(await screen.findByRole('button', { name: 'Edit fixture' }));
    fireEvent.click(screen.getByRole('button', { name: 'Open the full editor' }));
    expect(await screen.findByText('Full editor')).toBeInTheDocument();
    expect(send).toHaveBeenCalledTimes(1);                                   // the guided edit went to the account before the switch
    expect(send.mock.calls[0][1].cases[0].title).toBe('Edited');
    expect(window.localStorage.getItem('capture-audit-editor')).toBe('full');
    fireEvent.click(screen.getByRole('button', { name: 'Use the guided audit' }));
    expect(await screen.findByText(/^Guided audit/)).toBeInTheDocument();
    expect(window.localStorage.getItem('capture-audit-editor')).toBe('guided');
  });

  it('sends the time spent at work and the editor used with each save', async () => {
    const { writer, send } = installWriter();
    await writer.stage({ ...writer.draft, active_seconds: 120 }); await writer.flush();        // two minutes already on the account
    send.mockClear();
    const page = openEditor();
    const edit = await screen.findByRole('button', { name: 'Edit fixture' });
    fireEvent.pointerDown(window); fireEvent.keyDown(window, { key: 'a' });
    fireEvent.click(edit);
    page.unmount();
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    const sent = send.mock.calls[0][1];
    expect(sent.editor).toBe('guided');
    expect(sent.active_seconds).toBeGreaterThanOrEqual(120);
    expect(sent.active_seconds).toBeLessThan(125);
  });

  it('navigates only after the server acknowledges completion', async () => {
    installWriter(); openEditor();
    fireEvent.click(await screen.findByRole('button', { name: 'Finish fixture' }));
    expect(await screen.findByRole('heading', { name: 'Remaining queue' })).toBeInTheDocument();
  });

  it('blocks review when captured images cannot be loaded', async () => {
    installWriter(); vi.mocked(refreshAuditCaseImageUrls).mockResolvedValue(cases); openEditor();
    expect(await screen.findByRole('alert')).toHaveTextContent('capture photos could not be loaded');
    expect(screen.queryByRole('button', { name: 'Finish fixture' })).not.toBeInTheDocument();
  });

  it('links a completed capture to its account collection without creating a browser-only duplicate', async () => {
    const { writer } = installWriter();
    await writer.stage({ ...writer.draft, state: 'completed' }); await writer.flush();
    vi.mocked(buildCollectionItemFromAuditCases).mockReturnValue({ id: 'temporary', issue: 'Synthetic #1', dateAdded: 1 } as CollectionItem);
    openEditor();
    fireEvent.click(await screen.findByRole('link', { name: 'View in your collection' }));
    expect(await screen.findByRole('heading', { name: 'My collection' })).toBeInTheDocument();
    expect(await getAllCollectionItems('owner')).toEqual([]); // No duplicate browser-only copy.
    expect(await getAllCollectionItems('different-owner')).toEqual([]);
  });
});
