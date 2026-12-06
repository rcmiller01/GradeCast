import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useEffect } from 'react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { CaptureAuditPage } from './CaptureAuditPage';
import { listCaptureQueue } from '../services/captureQueueService';
import { refreshAuditCaseImageUrls } from '../services/coverImportAuditService';
import type { CaptureAuditAdapter } from './AuditPage';
import type { AuditCase } from '../types/audit';
import { authFetch, authFetchJson } from '../api/apiClient';

// Robert, 13 Nov 2026: moving from the guided audit to the full audit in the same browser locked him out with
// "Review changed in another browser". These tests drive the real writer, its real open() and the browser
// draft store against a server that checks versions the way the live API does.

vi.mock('../auth/session', () => ({ sessionGeneration: () => 0, assertSession: vi.fn() }));
vi.mock('../api/apiClient', () => ({ authFetch: vi.fn(), authFetchJson: vi.fn() }));
vi.mock('../api/collectionApi', () => ({ collectionApi: { isOnline: vi.fn(async () => true), list: vi.fn(async () => []), add: vi.fn() } }));
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'owner' } }) }));
vi.mock('../services/captureQueueService', async original => ({ ...await original<typeof import('../services/captureQueueService')>(), listCaptureQueue: vi.fn() }));
vi.mock('../services/coverImportAuditService', () => ({ refreshAuditCaseImageUrls: vi.fn() }));

const Guided = ({ capture }: { capture: CaptureAuditAdapter }) => <div>
  <p>Guided audit</p>
  <button onClick={() => capture.onChange(capture.initialCases.map(c => ({ ...c, title: 'Guided edit' })), capture.selectedCaseId, false)}>Guided edit</button>
</div>;
// Like the real AuditPage, the full editor reports its cases as soon as it opens (and whenever onChange changes).
const Full = ({ capture }: { capture: CaptureAuditAdapter }) => {
  useEffect(() => { capture.onChange(capture.initialCases.map(c => ({ ...c, title: `${c.title} (full)` })), capture.selectedCaseId, false); },
    [capture.onChange]); // eslint-disable-line react-hooks/exhaustive-deps -- mirrors the real editor: report again only when onChange changes
  return <div><p>Full editor</p>
    <button onClick={() => capture.onChange(capture.initialCases.map(c => ({ ...c, title: 'Full edit' })), capture.selectedCaseId, false)}>Full edit</button>
  </div>;
};
vi.mock('./AuditPage', () => ({ AuditPage: (props: { capture: CaptureAuditAdapter }) => <Full {...props} />, buildCollectionItemFromAuditCases: vi.fn() }));
vi.mock('./GuidedAudit', () => ({ GuidedAudit: (props: { capture: CaptureAuditAdapter }) => <Guided {...props} /> }));

const baseCases = [{ id: 'capture:one:front_flat', title: 'Synthetic comic', view: 'front_flat',
  imageUrl: 'capture_asset:one:photo', submittedCoverImageUri: 'capture_asset:one:photo', proposals: [], auditLog: [] }] as unknown as AuditCase[];

let server: { version: number; cases: AuditCase[]; conflicts: number };
function installServer() {
  server = { version: 0, cases: structuredClone(baseCases), conflicts: 0 };
  vi.mocked(authFetchJson).mockImplementation(async () => ({ submission_id: 'one', job_id: 'job', version: server.version,
    state: 'in_review', cases: structuredClone(server.cases), selected_case_id: baseCases[0].id, review_everything: false }) as never);
  vi.mocked(authFetch).mockImplementation(async (_url, init) => {
    const body = JSON.parse(String(init?.body));
    if (body.version !== server.version) {
      server.conflicts += 1;
      return new Response(JSON.stringify({ detail: 'Review changed in another browser; reload the saved version before continuing' }), { status: 409 });
    }
    server.version += 1; server.cases = body.cases;
    return new Response(JSON.stringify({ ...body, submission_id: 'one', version: server.version }), { status: 200 });
  });
}
function openPage() {
  return render(<MemoryRouter initialEntries={['/audit-queue/one']}><Routes>
    <Route path="/audit-queue/:submissionId" element={<CaptureAuditPage />} />
  </Routes></MemoryRouter>);
}

describe('switching from the guided audit to the full audit in one browser', () => {
  beforeEach(async () => {
    vi.restoreAllMocks(); window.localStorage.clear();
    indexedDB.deleteDatabase('capture-review-drafts');
    installServer();
    vi.mocked(listCaptureQueue).mockResolvedValue({ items: [], counts: {}, next_cursor: null });
    // The first open is quick; the second loads full-size phone photos and takes longer than the 750 ms autosave.
    let opens = 0;
    vi.mocked(refreshAuditCaseImageUrls).mockImplementation(async current => {
      opens += 1;
      if (opens > 1) await new Promise(resolve => setTimeout(resolve, 1200));
      return current.map(c => ({ ...c, imageUrl: 'blob:fixture' }));
    });
  });

  it('saves the full editor without a conflict when its photos load slowly', async () => {
    openPage();
    fireEvent.click(await screen.findByRole('button', { name: 'Guided edit' }));
    fireEvent.click(screen.getByRole('button', { name: 'Open the full editor' }));
    await new Promise(resolve => setTimeout(resolve, 1600));                 // the photos have loaded; the user starts work
    fireEvent.click(await screen.findByRole('button', { name: 'Full edit' }, { timeout: 4000 }));
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Saved to account'), { timeout: 4000 });
    expect(server.conflicts).toBe(0);
    expect(screen.queryByText(/another browser/i)).toBeNull();
    expect(server.cases[0].title).toBe('Full edit');
  }, 10000);
});

describe('a real conflict can be resolved either way', () => {
  beforeEach(() => {
    vi.restoreAllMocks(); window.localStorage.clear();
    installServer();
    vi.mocked(listCaptureQueue).mockResolvedValue({ items: [], counts: {}, next_cursor: null });
    vi.mocked(refreshAuditCaseImageUrls).mockImplementation(async current => current.map(c => ({ ...c, imageUrl: 'blob:fixture' })));
  });

  async function conflicted() {
    openPage();
    const edit = await screen.findByRole('button', { name: 'Guided edit' });
    server.version += 1; server.cases = server.cases.map(c => ({ ...c, title: 'Other device' }));   // another device saved
    fireEvent.click(edit);
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Conflicting changes'), { timeout: 3000 });
  }

  it('keeps this browser\'s changes over the saved version when asked', async () => {
    await conflicted();
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    fireEvent.click(screen.getByRole('button', { name: 'Keep my changes' }));
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Saved to account'));
    expect(server.cases[0].title).toBe('Guided edit');
    expect(screen.getByRole('button', { name: 'Guided edit' })).toBeEnabled();
  });

  it('can drop this browser\'s changes for the saved version instead', async () => {
    await conflicted();
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    fireEvent.click(screen.getByRole('button', { name: 'Use the saved version' }));
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Saved to account'));
    expect(server.cases[0].title).toBe('Other device');
  });
});
