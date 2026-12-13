import { createElement } from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { AuditPage, auditCasesForJsonExport, auditProposalsForOverlay, buildCollectionItemFromAuditCases, severityRequiredForAuditFamily, unresolvedDefectsForSave } from './AuditPage';
import { clearAuditWorkspace, getAuditSyncQueueEntries, getAuditWorkspace, saveAuditWorkspace } from '../db/auditDB';
import { clearPhysicalDefectData } from '../db/physicalDefectDB';
import type { TrainingCandidateExport } from '../services/auditTrainingExportService';
import type { AuditCase, AuditProposal, AuditStatus } from '../types/audit';

vi.stubGlobal('ResizeObserver', class {
  observe() {}
  unobserve() {}
  disconnect() {}
});

const sourceModels = {
  detector: 'dino_focus_zone',
  dino: 'facebook/dinov3-vits16-pretrain-lvd1689m',
  vlm: 'gemini-3.1-flash-image-preview',
  policy_version: 'dino-vlm-cover-audit-v1',
  pipeline: 'dino_vlm_human_audit',
};

function makeProposal(id: string, status: AuditStatus, overrides: Partial<AuditProposal> = {}): AuditProposal {
  return {
    id,
    family: 'surface_wear',
    originalFamily: 'surface_wear',
    bbox: [10, 20, 80, 120],
    originalBbox: [10, 20, 80, 120],
    status,
    originalStatus: 'pending',
    source: 'dino_vlm',
    pressability: 'none',
    colorBreak: true,
    dino: { rank: 1, score: 0.91, percentile: 97, componentPad: 0.02 },
    vlm: { mode: 'combined', model: sourceModels.vlm, confidence: 0.88, parsed: true },
    vlmNotes: 'Human reviewed VLM note.',
    originalVlmNotes: 'Original VLM note.',
    vlmReviewReasons: ['vlm_required_missing'],
    originalVlmReviewReasons: ['vlm_required_missing'],
    reviewerNote: '',
    updatedAt: '2026-06-08T12:00:00.000Z',
    ...overrides,
  };
}

function makeAutoResolvedProposal(id: string, qaSample = false): AuditProposal {
  return makeProposal(id, 'accepted', {
    family: 'corner_wear',
    originalFamily: 'corner_wear',
    severityBand: 2,
    originalSeverityBand: 2,
    vlm: {
      mode: 'combined',
      model: 'codex-first-pass',
      confidence: null,
      parsed: true,
      evidence: {
        audit_auto_resolved: true,
        audit_auto_accept: true,
        auto_resolve_decision: 'accepted',
        auto_resolve_policy_version: 'first-pass-approved-2026-07-19-v1',
        auto_resolve_agreement: 0.986111,
        auto_resolve_wilson_lower_95: 0.925434,
        qa_sample: qaSample,
        human_verified: false,
      },
    },
  });
}

function makeAuditCase(proposals: AuditProposal[], overrides: Partial<AuditCase> = {}): AuditCase {
  return {
    id: 'audit:premium_job_1:front_flat',
    title: 'Batman',
    issue: '118',
    view: 'front_flat',
    imageUrl: '/front.jpg',
    referenceLabel: 'Clean reference matched',
    pipelineVersion: 'dino-vlm-cover-audit-v1',
    sourceModels,
    pageColor: 'unknown',
    createdAt: '2026-06-08T12:00:00.000Z',
    updatedAt: '2026-06-08T12:00:00.000Z',
    gcdIssueId: 123,
    proposals,
    auditLog: [],
    ...overrides,
  };
}

function makeSavedAuditCase(id: string, title: string, issue: string, proposal: AuditProposal): AuditCase {
  return makeAuditCase([proposal], {
    id,
    title,
    issue,
    gcdIssueId: id === 'audit:premium_job_2:front_flat' ? 456 : 123,
    collectionItemId: `collection-${id}`,
    updatedAt: '2026-06-08T12:05:00.000Z',
  });
}

async function seedCompletedAuditQueue(): Promise<void> {
  const firstBook = makeSavedAuditCase(
    'audit:premium_job_1:front_flat',
    'Batman',
    '118',
    makeProposal('book-1-accepted', 'accepted', {
      severityBand: 3,
      originalSeverityBand: 2,
    }),
  );
  const finalBook = makeSavedAuditCase(
    'audit:premium_job_2:front_flat',
    'Action Comics',
    '94',
    makeProposal('book-2-accepted', 'accepted', {
      severityBand: 5,
      originalSeverityBand: 4,
    }),
  );

  await saveAuditWorkspace([firstBook, finalBook], []);
  await saveAuditWorkspace([], []);
}

function captureDownloadBlobs(): Blob[] {
  const blobs: Blob[] = [];
  vi.spyOn(URL, 'createObjectURL').mockImplementation((blob) => {
    blobs.push(blob as Blob);
    return `blob:audit-export-${blobs.length}`;
  });
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
  return blobs;
}

async function readJsonBlob<T>(blob: Blob): Promise<T> {
  const readableBlob = blob as Blob & { text?: () => Promise<string> };
  if (typeof readableBlob.text === 'function') {
    return JSON.parse(await readableBlob.text()) as T;
  }

  const jsdomBlob = blob as unknown as Record<symbol, { _buffer?: Uint8Array } | undefined>;
  for (const symbol of Object.getOwnPropertySymbols(blob)) {
    const buffer = jsdomBlob[symbol]?._buffer;
    if (buffer) {
      return JSON.parse(Buffer.from(buffer).toString('utf8')) as T;
    }
  }

  throw new Error('Unable to read captured Blob text.');
}

beforeEach(async () => {
  window.localStorage.clear();
  await clearAuditWorkspace();
  await clearPhysicalDefectData();
});

async function expandComicMetadata(): Promise<void> {
  const toggle = await screen.findByRole('button', { name: 'Show comic metadata' });
  fireEvent.click(toggle);
}

describe('AuditPage helpers and exports', () => {
  it('keeps rejected and manually hidden boxes out of the image overlay without deleting their proposals', () => {
    const visible = makeProposal('visible', 'accepted');
    const rejected = makeProposal('rejected', 'rejected');
    const hidden = makeProposal('hidden', 'pending');
    const proposals = [visible, rejected, hidden];

    expect(auditProposalsForOverlay(proposals, new Set(['hidden']), true)).toEqual([visible]);
    expect(proposals).toHaveLength(3);
  });

  it('requires pending and review defects to be accepted or rejected before Save Book persists them', () => {
    const auditCase = makeAuditCase([
      makeProposal('pending-1', 'pending'),
      makeProposal('review-1', 'needs_review'),
      makeProposal('rejected-1', 'rejected'),
      makeProposal('accepted-1', 'accepted', { severityBand: 3 }),
    ]);

    const unresolved = unresolvedDefectsForSave([auditCase]);

    expect(unresolved.map(({ proposal }) => proposal.id)).toEqual([
      'pending-1',
      'review-1',
    ]);
    expect(auditCase.proposals.map((proposal) => proposal.status)).toEqual([
      'pending',
      'needs_review',
      'rejected',
      'accepted',
    ]);
    expect(auditCase.auditLog).toEqual([]);
  });

  it('allows Save Book when every defect already has an explicit decision', () => {
    const auditCase = makeAuditCase([
      makeProposal('rejected-1', 'rejected'),
      makeProposal('accepted-1', 'accepted', { severityBand: 3 }),
    ]);

    expect(unresolvedDefectsForSave([auditCase])).toEqual([]);
  });

  it('requires an explicit severity on accepted defects before Save Book', () => {
    const auditCase = makeAuditCase([
      makeProposal('accepted-unset', 'accepted'),
      makeProposal('accepted-set', 'accepted', { severityBand: 2 }),
      makeProposal('rejected-1', 'rejected'),
    ]);

    expect(unresolvedDefectsForSave([auditCase]).map(({ proposal }) => proposal.id)).toEqual([
      'accepted-unset',
    ]);
  });

  it('requires an attachment answer in place of generic severity', () => {
    const auditCase = makeAuditCase([
      makeProposal('detached-unset', 'accepted', {
        family: 'detached_cover',
        originalFamily: 'detached_cover',
      }),
      makeProposal('one-staple', 'accepted', { family: 'detached_cover', attachmentState: 'one_staple' }),
      makeProposal('surface-unset', 'accepted'),
    ]);

    expect(severityRequiredForAuditFamily('detached_cover')).toBe(false);
    expect(severityRequiredForAuditFamily('surface_wear')).toBe(true);
    expect(unresolvedDefectsForSave([auditCase]).map(({ proposal }) => proposal.id)).toEqual([
      'detached-unset', 'surface-unset',
    ]);
  });

  it('serializes severity bands for Export JSON without inventing unset values', () => {
    const withSeverity = {
      ...makeProposal('accepted-1', 'accepted'),
      severityBand: 5 as const,
      originalSeverityBand: 3 as const,
    };
    const withoutSeverity = makeProposal('accepted-2', 'accepted');

    const exported = auditCasesForJsonExport([makeAuditCase([withSeverity, withoutSeverity])]);
    const proposals = exported[0].proposals as Array<AuditProposal & {
      severity_band?: number;
      original_severity_band?: number;
    }>;

    expect(proposals[0].severity_band).toBe(5);
    expect(proposals[0].original_severity_band).toBe(3);
    expect(proposals[1].severity_band).toBeUndefined();
  });

  it('carries severity bands into locally saved collection defects', () => {
    const proposal = {
      ...makeProposal('accepted-1', 'accepted'),
      severityBand: 4 as const,
    };

    const item = buildCollectionItemFromAuditCases([makeAuditCase([proposal])]);

    expect(item.defects[0]).toMatchObject({
      id: 'accepted-1',
      severity_band: 4,
    });
  });

  it('renders export buttons when the audit queue is complete', async () => {
    render(createElement(AuditPage));

    expect(await screen.findByRole('heading', { name: 'Audit Queue Empty' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Export JSON' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Export Training' })).toBeInTheDocument();
  });

  it('shows VLM notes and review reasons separately from editable QA notes', async () => {
    await saveAuditWorkspace([
      makeAuditCase([
        makeProposal('proposal-split-notes', 'needs_review', {
          vlmNotes: 'Machine judge note.',
          vlmReviewReasons: ['vlm_required_missing'],
          reviewerNote: 'Human reviewer note.',
        }),
      ]),
    ], []);

    render(createElement(AuditPage));

    expect(await screen.findByTestId('audit-vlm-notes')).toHaveTextContent('Machine judge note.');
    expect(screen.getByTestId('audit-vlm-review-reasons')).toHaveTextContent('vlm_required_missing');
    expect(screen.getByLabelText('QA note')).toHaveValue('Human reviewer note.');
  });

  it('renders needs-decision, spot-check, and collapsed auto-resolved buckets with review-all escape hatch', async () => {
    await saveAuditWorkspace([
      makeAuditCase([
        makeProposal('needs-decision', 'needs_review'),
        makeAutoResolvedProposal('spot-check', true),
        makeAutoResolvedProposal('auto-resolved'),
      ]),
    ], []);

    render(createElement(AuditPage));

    expect(await screen.findByText('Needs decision')).toBeInTheDocument();
    expect(screen.getByText('Spot check')).toBeInTheDocument();
    expect(screen.getAllByText('Auto-resolved')).toHaveLength(2);
    expect(screen.getByText(/Corner Wear: 1 auto-accepted/)).toBeInTheDocument();
    expect(document.querySelectorAll('[data-triage-bucket="needs-decision"]')).toHaveLength(1);
    expect(document.querySelectorAll('[data-triage-bucket="spot-check"]')).toHaveLength(1);

    fireEvent.click(screen.getByRole('button', { name: 'Review everything' }));

    expect(document.querySelectorAll('[data-triage-bucket="needs-decision"]')).toHaveLength(3);
    expect(screen.getByText('Review everything is active.')).toBeInTheDocument();
  });

  it('keeps capture review isolated from the local workspace and finishes all five views together', async () => {
    const views = ['front_flat', 'back_flat', 'front_angled', 'back_angled', 'centerfold'] as const;
    const cases = views.map(view => makeAuditCase([], { id: `capture:phone:${view}`, view }));
    const onChange = vi.fn(); const onComplete = vi.fn(async () => {});
    render(createElement(AuditPage, { capture: { initialCases: cases, selectedCaseId: cases[4].id,
      reviewEverything: true, onChange, onComplete } }));
    expect(screen.getByRole('button', { name: 'Review everything: On' })).toBeInTheDocument();
    expect(onChange).toHaveBeenLastCalledWith(cases, cases[4].id, true);
    expect(screen.queryByRole('button', { name: 'Import phone captures' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Finish and see grade' })).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Finish & next' }));
    await waitFor(() => expect(onComplete).toHaveBeenCalledWith(cases, true));
    expect((await getAuditWorkspace())?.cases ?? []).toEqual([]);
  });

  it('shows physical-defect identity controls only for accepted observations', async () => {
    const accepted = makeAuditCase([makeProposal('accepted-link', 'accepted', { severityBand: 3 })]);
    const capture = {
      initialCases: [accepted], selectedCaseId: accepted.id, physicalComicId: 'submission-1',
      reviewEverything: false, onChange: vi.fn(), onComplete: vi.fn(async () => {}),
    };
    const rendered = render(createElement(AuditPage, { capture }));

    const selector = await screen.findByRole('combobox', { name: 'Physical defect' });
    expect(selector).toHaveTextContent('Create new physical defect');
    expect(selector).toHaveTextContent('Needs link review');
    expect(screen.getByText(/does not change the grade/)).toBeInTheDocument();

    rendered.unmount();
    const pending = makeAuditCase([makeProposal('pending-link', 'pending')]);
    render(createElement(AuditPage, { capture: { ...capture, initialCases: [pending], selectedCaseId: pending.id } }));
    expect(screen.queryByRole('combobox', { name: 'Physical defect' })).not.toBeInTheDocument();
  });

  it('does not complete a capture while another view has an unresolved proposal', async () => {
    const front = makeAuditCase([], { id: 'capture:phone:front_flat' });
    const back = makeAuditCase([makeProposal('unresolved-back', 'pending')], { id: 'capture:phone:back_flat', view: 'back_flat' });
    const onComplete = vi.fn(async () => {});
    render(createElement(AuditPage, { capture: { initialCases: [front, back], selectedCaseId: front.id,
      reviewEverything: false, onChange: vi.fn(), onComplete } }));
    fireEvent.click(screen.getByRole('button', { name: 'Finish & next' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('before finishing this review');
    expect(onComplete).not.toHaveBeenCalled();
  });

  it('simplifies capture controls, requires reject reasons, and keeps undo/reset all', async () => {
    const c=makeAuditCase([makeProposal('test-reject','pending')]);
    const onComplete=vi.fn(async()=>{}); const onChange=vi.fn();
    render(createElement(AuditPage,{capture:{initialCases:[c],selectedCaseId:c.id,reviewEverything:false,onChange,onComplete}}));
    for(const name of ['Pending','Reset Box','Reset Defect','Delete']) expect(screen.queryByRole('button',{name,exact:true})).not.toBeInTheDocument();
    expect(screen.getByRole('button',{name:'Reset all'})).toBeInTheDocument();
    expect(screen.getByRole('button',{name:'Review later'})).toHaveAttribute('title',expect.stringContaining('undecided'));
    fireEvent.click(screen.getByRole('button',{name:'Reject',exact:true}));
    expect(screen.getByText(/Box hidden/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button',{name:'Finish & next'}));
    expect(await screen.findByRole('alert')).toHaveTextContent('Choose a reason');
    expect(onComplete).not.toHaveBeenCalled();
    fireEvent.change(screen.getByRole('combobox',{name:'Reason for rejection'}),{target:{value:'artwork'}});
    fireEvent.click(screen.getByRole('button',{name:'Finish & next'}));
    await waitFor(()=>expect(onComplete).toHaveBeenCalled());
    expect(onComplete.mock.calls[0][0][0].proposals[0].rejectionReason).toBe('artwork');
  });

  it('requires a rejected duplicate to select an accepted canonical box before completion', async () => {
    const duplicate = makeProposal('duplicate-box', 'pending');
    const canonical = makeProposal('canonical-box', 'accepted', { severityBand: 3 });
    const c = makeAuditCase([duplicate, canonical]);
    const onComplete = vi.fn(async () => {});
    render(createElement(AuditPage, { capture: {
      initialCases: [c], selectedCaseId: c.id, reviewEverything: false,
      onChange: vi.fn(), onComplete,
    } }));

    fireEvent.click(screen.getByRole('button', { name: 'Reject', exact: true }));
    fireEvent.change(screen.getByRole('combobox', { name: 'Reason for rejection' }), {
      target: { value: 'rejected_duplicate' },
    });
    const canonicalSelector = await screen.findByRole('combobox', { name: 'Accepted canonical defect' });
    expect(screen.getByText(/never exported as detector background/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Finish & next' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('link rejected duplicates');
    expect(onComplete).not.toHaveBeenCalled();

    fireEvent.change(canonicalSelector, { target: { value: canonical.id } });
    fireEvent.click(screen.getByRole('button', { name: 'Finish & next' }));
    await waitFor(() => expect(onComplete).toHaveBeenCalled());
    expect(onComplete.mock.calls[0][0][0].proposals[0]).toMatchObject({
      rejectionReason: 'rejected_duplicate',
      duplicateResolution: 'linked',
      canonicalDuplicateAuditSessionId: c.id,
      canonicalDuplicateProposalId: canonical.id,
    });
  });

  it('hides a box without changing its decision and lets the reviewer show it again', () => {
    const c = makeAuditCase([makeProposal('test-hide', 'pending')]);
    render(createElement(AuditPage, { capture: { initialCases: [c], selectedCaseId: c.id,
      reviewEverything: false, onChange: vi.fn(), onComplete: vi.fn(async () => {}) } }));

    fireEvent.click(screen.getByRole('button', { name: 'Hide box' }));
    expect(screen.getByRole('button', { name: 'Show hidden (1)' })).toBeInTheDocument();
    expect(screen.getByText(/Box hidden/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Surface WearPendingBox hidden/ })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Show hidden (1)' }));
    expect(screen.queryByRole('button', { name: 'Show hidden (1)' })).not.toBeInTheDocument();
  });

  it('remembers collapsed audit panels and metadata preference for the next book', () => {
    const c = makeAuditCase([makeProposal('test-layout', 'pending')]);
    const capture = { initialCases: [c], selectedCaseId: c.id, reviewEverything: false,
      onChange: vi.fn(), onComplete: vi.fn(async () => {}) };
    const first = render(createElement(AuditPage, { capture }));

    fireEvent.click(screen.getByRole('button', { name: 'Hide views panel' }));
    fireEvent.click(screen.getByRole('button', { name: 'Hide evidence panel' }));
    fireEvent.click(screen.getByRole('button', { name: 'Hide comic metadata' }));
    first.unmount();

    render(createElement(AuditPage, { capture }));
    expect(screen.getByRole('button', { name: 'Show views' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Show evidence' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Show comic metadata' })).toBeInTheDocument();
  });

  it('requires custom notes, excludes custom from collection defects, and can undo reset all', async () => {
    const c=makeAuditCase([makeProposal('test-custom','pending')]);
    const onComplete=vi.fn(async()=>{}); const onChange=vi.fn();
    render(createElement(AuditPage,{capture:{initialCases:[c],selectedCaseId:c.id,reviewEverything:false,onChange,onComplete}}));
    fireEvent.change(screen.getByRole('combobox',{name:'Family'}),{target:{value:'custom'}});
    fireEvent.click(screen.getByRole('button',{name:'Accept',exact:true}));
    fireEvent.click(screen.getByRole('button',{name:'Finish & next'}));
    expect(await screen.findByRole('alert')).toHaveTextContent('Custom');
    fireEvent.change(screen.getByRole('textbox',{name:'QA note'}),{target:{value:'Unknown surface defect for investigation'}});
    vi.spyOn(window,'confirm').mockReturnValue(true);
    fireEvent.click(screen.getByRole('button',{name:'Reset all'}));
    expect(screen.getByRole('combobox',{name:'Family'})).toHaveValue('surface_wear');
    fireEvent.click(screen.getAllByRole('button',{name:'Undo',exact:true})[0]);
    expect(screen.getByRole('combobox',{name:'Family'})).toHaveValue('custom');
    fireEvent.click(screen.getByRole('button',{name:'Finish & next'}));
    await waitFor(()=>expect(onComplete).toHaveBeenCalled());
    const saved=onComplete.mock.calls[0][0];
    expect(saved[0].proposals[0].trainingExcluded).toBe(true);
    expect(buildCollectionItemFromAuditCases(saved).defects).toEqual([]);
    expect(buildCollectionItemFromAuditCases(saved).notes).toContain('Unknown surface defect');
    vi.mocked(window.confirm).mockRestore();
  });

  it('confirms a prefilled spot check with the A key and persists an explicit human event', async () => {
    await saveAuditWorkspace([
      makeAuditCase([makeAutoResolvedProposal('spot-check-keyboard', true)]),
    ], []);

    render(createElement(AuditPage));
    expect(await screen.findByText(/Press A to confirm/)).toBeInTheDocument();

    fireEvent.keyDown(window, { key: 'a' });

    await waitFor(async () => {
      const workspace = await getAuditWorkspace();
      const savedCase = workspace?.cases[0];
      expect(savedCase?.proposals[0].vlm.evidence?.human_verified).toBe(true);
      expect(savedCase?.auditLog.some((event) =>
        event.proposal_id === 'spot-check-keyboard'
        && event.event_type === 'proposal_accepted'
        && !event.reason,
      )).toBe(true);
    });
  });

  it('exports all saved books from the completion state after the final save', async () => {
    await seedCompletedAuditQueue();
    const blobs = captureDownloadBlobs();

    render(createElement(AuditPage));

    const exportTraining = await screen.findByRole('button', { name: 'Export Training' });
    await waitFor(() => expect(exportTraining).not.toBeDisabled());
    fireEvent.click(exportTraining);

    await waitFor(() => expect(blobs).toHaveLength(1));
    const payload = await readJsonBlob<TrainingCandidateExport>(blobs[0]);

    expect(payload.case_count).toBe(2);
    expect(payload.candidates.map((candidate) => candidate.audit_session_id).sort()).toEqual([
      'audit:premium_job_1:front_flat',
      'audit:premium_job_2:front_flat',
    ]);

    const finalBookCandidate = payload.candidates.find(
      (candidate) => candidate.audit_session_id === 'audit:premium_job_2:front_flat',
    );
    expect(finalBookCandidate?.proposal_id).toBe('book-2-accepted');
    expect(finalBookCandidate?.final.severity_band).toBe(5);
    expect(finalBookCandidate?.original.severity_band).toBe(4);
  });

  it('exports JSON for all saved books from the completion state with severity bands', async () => {
    await seedCompletedAuditQueue();
    const blobs = captureDownloadBlobs();

    render(createElement(AuditPage));

    const exportJson = await screen.findByRole('button', { name: 'Export JSON' });
    await waitFor(() => expect(exportJson).not.toBeDisabled());
    fireEvent.click(exportJson);

    await waitFor(() => expect(blobs).toHaveLength(1));
    const payload = await readJsonBlob<{ cases: Array<AuditCase & { proposals: Array<AuditProposal & { severity_band?: number }> }> }>(
      blobs[0],
    );

    expect(payload.cases.map((auditCase) => auditCase.id).sort()).toEqual([
      'audit:premium_job_1:front_flat',
      'audit:premium_job_2:front_flat',
    ]);
    expect(payload.cases.find((auditCase) => auditCase.id === 'audit:premium_job_2:front_flat')?.proposals[0]).toMatchObject({
      id: 'book-2-accepted',
      severity_band: 5,
    });
  });
});

describe('AuditPage comic metadata panel (WO-2026-07-17-C)', () => {
  it('renders the metadata panel prefilled from case.metadata with a source badge and corroboration indicator', async () => {
    await saveAuditWorkspace([
      makeAuditCase([makeProposal('proposal-metadata-1', 'pending')], {
        metadata: {
          seriesTitle: 'Batman',
          issueNumber: '118',
          publisher: 'DC Comics',
          year: 1958,
          labelGrade: '9.8',
          certNo: '1234567890',
          pageQuality: 'white',
          identitySource: 'label_ocr',
          identityMatchVerdict: 'same_issue',
        },
      }),
    ], []);

    render(createElement(AuditPage));

    const metadataToggle = await screen.findByRole('button', { name: 'Show comic metadata' });
    expect(metadataToggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByLabelText('Series title')).not.toBeInTheDocument();
    fireEvent.click(metadataToggle);
    expect(screen.getByRole('button', { name: 'Hide comic metadata' })).toHaveAttribute('aria-expanded', 'true');
    expect(await screen.findByLabelText('Series title')).toHaveValue('Batman');
    expect(screen.getByLabelText('Issue number')).toHaveValue('118');
    expect(screen.getByLabelText('Publisher')).toHaveValue('DC Comics');
    expect(screen.getByLabelText('Year')).toHaveValue(1958);
    expect(screen.getByLabelText('Label grade')).toHaveValue('9.8');
    expect(screen.getByLabelText('Cert number')).toHaveValue('1234567890');
    expect(screen.getByLabelText('Page quality')).toHaveValue('white');
    expect(screen.getByTestId('audit-metadata-source')).toHaveTextContent('Label OCR');
    expect(screen.getByTestId('audit-metadata-corroboration')).toHaveTextContent('Matched');
  });

  it('renders an editable empty metadata panel when the case has no metadata block, without requiring OCR to have run', async () => {
    await saveAuditWorkspace([
      makeAuditCase([makeProposal('proposal-metadata-empty', 'pending')]),
    ], []);

    render(createElement(AuditPage));

    await expandComicMetadata();
    expect(await screen.findByLabelText('Series title')).toHaveValue('');
    expect(screen.getByLabelText('Issue number')).toHaveValue('');
    expect(screen.getByLabelText('Year')).toHaveValue(null);
    expect(screen.getByTestId('audit-metadata-source')).toHaveTextContent('No source');
    expect(screen.queryByTestId('audit-metadata-corroboration')).not.toBeInTheDocument();
  });

  it('committing a metadata field edit on blur updates metadata, appends a ledger entry, marks source human, persists to auditDB, and enqueues a metadata_field_edited audit event', async () => {
    await saveAuditWorkspace([
      makeAuditCase([makeProposal('proposal-metadata-edit', 'pending')], {
        metadata: { seriesTitle: 'Actoin Comics', identitySource: 'label_ocr' },
      }),
    ], []);

    render(createElement(AuditPage));

    await expandComicMetadata();
    const seriesTitleInput = await screen.findByLabelText('Series title');
    fireEvent.focus(seriesTitleInput);
    fireEvent.change(seriesTitleInput, { target: { value: 'Action Comics' } });
    fireEvent.blur(seriesTitleInput);

    await waitFor(() => expect(screen.getByTestId('audit-metadata-source')).toHaveTextContent('Human edited'));

    await waitFor(async () => {
      const workspace = await getAuditWorkspace();
      const auditCase = workspace?.cases[0];
      expect(auditCase?.metadata?.seriesTitle).toBe('Action Comics');
      expect(auditCase?.metadata?.identitySource).toBe('human');
      expect(auditCase?.metadataEdits).toHaveLength(1);
      expect(auditCase?.metadataEdits?.[0]).toMatchObject({
        field: 'series_title',
        original_value: 'Actoin Comics',
        original_source: 'label_ocr',
        new_value: 'Action Comics',
        edited_by: 'human_qa',
      });

      const metadataEvent = auditCase?.auditLog.find((event) => event.event_type === 'metadata_field_edited');
      expect(metadataEvent).toBeDefined();
      expect(metadataEvent?.after).toMatchObject({
        metadata_field: 'series_title',
        metadata_value: 'Action Comics',
        metadata_source: 'human',
      });
      expect(metadataEvent?.before).toMatchObject({
        metadata_field: 'series_title',
        metadata_value: 'Actoin Comics',
        metadata_source: 'label_ocr',
      });

      const queueEntries = await getAuditSyncQueueEntries();
      expect(queueEntries.some((entry) => entry.event_id === metadataEvent?.event_id)).toBe(true);
    }, { timeout: 2000 });
  });

  it('propagates a committed metadata field edit to same-book sibling cases and records the edit on both', async () => {
    const frontCase = makeAuditCase([makeProposal('front-metadata-proposal', 'pending')], {
      id: 'audit:job-metadata-sibling:front_flat',
      view: 'front_flat',
      metadata: { seriesTitle: 'Actoin Comics', identitySource: 'label_ocr' },
    });
    const backCase = makeAuditCase([makeProposal('back-metadata-proposal', 'pending')], {
      id: 'audit:job-metadata-sibling:back_flat',
      view: 'back_flat',
      metadata: { seriesTitle: 'Actoin Comics', identitySource: 'label_ocr' },
    });

    await saveAuditWorkspace([frontCase, backCase], []);

    render(createElement(AuditPage));

    await expandComicMetadata();
    const seriesTitleInput = await screen.findByLabelText('Series title');
    fireEvent.focus(seriesTitleInput);
    fireEvent.change(seriesTitleInput, { target: { value: 'Action Comics' } });
    fireEvent.blur(seriesTitleInput);

    await waitFor(async () => {
      const workspace = await getAuditWorkspace();
      const front = workspace?.cases.find((auditCase) => auditCase.id === frontCase.id);
      const back = workspace?.cases.find((auditCase) => auditCase.id === backCase.id);

      expect(front?.metadata?.seriesTitle).toBe('Action Comics');
      expect(back?.metadata?.seriesTitle).toBe('Action Comics');
      expect(front?.metadata?.identitySource).toBe('human');
      expect(back?.metadata?.identitySource).toBe('human');

      expect(front?.metadataEdits).toHaveLength(1);
      expect(back?.metadataEdits).toHaveLength(1);

      expect(front?.auditLog.some((event) => event.event_type === 'metadata_field_edited')).toBe(true);
      expect(back?.auditLog.some((event) => event.event_type === 'metadata_field_edited')).toBe(true);
    }, { timeout: 2000 });
  });

  it('syncs edited slab page quality into the page-color dropdown for both cover cases', async () => {
    const frontCase = makeAuditCase([makeProposal('front-page-quality', 'pending')], {
      id: 'audit:job-page-quality:front_flat',
      view: 'front_flat',
      metadata: {
        labelGrade: '9.8',
        certNo: '1234567890',
        pageQuality: null,
        identitySource: 'label_ocr',
      },
    });
    const backCase = makeAuditCase([makeProposal('back-page-quality', 'pending')], {
      id: 'audit:job-page-quality:back_flat',
      view: 'back_flat',
      metadata: {
        labelGrade: '9.8',
        certNo: '1234567890',
        pageQuality: null,
        identitySource: 'label_ocr',
      },
    });
    await saveAuditWorkspace([frontCase, backCase], []);

    render(createElement(AuditPage));

    await expandComicMetadata();
    const pageQualityInput = await screen.findByLabelText('Page quality');
    fireEvent.focus(pageQualityInput);
    fireEvent.change(pageQualityInput, { target: { value: 'WHITE Pages' } });
    fireEvent.blur(pageQualityInput);

    await waitFor(() => expect(screen.getByLabelText('Page color')).toHaveValue('white'));
    await waitFor(async () => {
      const workspace = await getAuditWorkspace();
      expect(workspace?.cases.map((auditCase) => auditCase.pageColor)).toEqual(['white', 'white']);
      for (const auditCase of workspace?.cases ?? []) {
        expect(auditCase.metadata?.pageQuality).toBe('WHITE Pages');
        const pageColorEvent = auditCase.auditLog.find((event) => event.event_type === 'page_color_changed');
        expect(pageColorEvent).toMatchObject({
          reason: 'slab_page_quality_sync',
          after: { page_color: 'white' },
          page_color: 'white',
        });
      }
    }, { timeout: 2000 });
  });

  it('keeps raw-book audit page color independent when page-quality text is edited', async () => {
    await saveAuditWorkspace([
      makeAuditCase([makeProposal('raw-page-quality', 'pending')], {
        metadata: { pageQuality: null, identitySource: 'cover_ocr' },
      }),
    ], []);

    render(createElement(AuditPage));

    await expandComicMetadata();
    const pageQualityInput = await screen.findByLabelText('Page quality');
    fireEvent.focus(pageQualityInput);
    fireEvent.change(pageQualityInput, { target: { value: 'WHITE Pages' } });
    fireEvent.blur(pageQualityInput);

    await waitFor(async () => {
      const workspace = await getAuditWorkspace();
      expect(workspace?.cases[0].metadata?.pageQuality).toBe('WHITE Pages');
      expect(workspace?.cases[0].pageColor).toBe('unknown');
      expect(workspace?.cases[0].auditLog.some((event) => event.event_type === 'page_color_changed')).toBe(false);
    }, { timeout: 2000 });
  });
});
