import { beforeEach, describe, expect, it } from 'vitest';

import { clearAuditWorkspace, getAuditWorkspace, replayAuditCaseEvents, saveAuditWorkspace } from './auditDB';
import { initDB } from './db';
import type { AuditCase, AuditEvent, AuditProposal, AuditUndoStep } from '../types/audit';

const sourceModels = {
  detector: 'dino_focus_zone',
  dino: 'facebook/dinov3-vits16-pretrain-lvd1689m',
  vlm: 'gemini-3.1-flash-image-preview',
  policy_version: 'dino-vlm-cover-audit-v1',
  pipeline: 'dino_vlm_human_audit',
};

const proposal: AuditProposal = {
  id: 'proposal-1',
  family: 'surface_wear',
  originalFamily: 'surface_wear',
  bbox: [10, 20, 80, 120],
  originalBbox: [10, 20, 80, 120],
  status: 'accepted',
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
  reviewerNote: 'QA accepted.',
  updatedAt: '2026-06-04T14:30:00.000Z',
};

const event: AuditEvent = {
  event_id: 'event-1',
  client_event_id: 'client-event-1',
  audit_session_id: 'session-1',
  collection_item_id: null,
  gcd_issue_id: 123,
  view: 'front_flat',
  proposal_id: proposal.id,
  event_type: 'proposal_accepted',
  created_at_client: '2026-06-04T14:30:01.000Z',
  created_at_server: null,
  reviewer_id: 'reviewer-1',
  online_state: 'offline',
  source_models: sourceModels,
  before: {
    bbox: proposal.originalBbox,
    family: proposal.family,
    status: 'pending',
    vlm_notes: proposal.originalVlmNotes,
    vlm_review_reasons: proposal.originalVlmReviewReasons,
    reviewer_note: '',
    proposal_exists: true,
  },
  after: {
    bbox: proposal.bbox,
    family: proposal.family,
    status: 'accepted',
    vlm_notes: proposal.vlmNotes,
    vlm_review_reasons: proposal.vlmReviewReasons,
    reviewer_note: proposal.reviewerNote,
    proposal_exists: true,
  },
  page_color: 'unknown',
  display: {
    action: 'Proposal Accepted',
    details: 'Surface Wear set to Accepted',
  },
  sync_status: 'queued',
};

const auditCase: AuditCase = {
  id: 'session-1',
  title: 'Batman',
  issue: '118',
  view: 'front_flat',
  imageUrl: '/front.jpg',
  referenceLabel: 'Clean reference matched',
  pipelineVersion: 'dino-vlm-cover-audit-v1',
  sourceModels,
  pageColor: 'unknown',
  createdAt: '2026-06-04T14:29:00.000Z',
  updatedAt: '2026-06-04T14:30:01.000Z',
  collectionItemId: null,
  gcdIssueId: 123,
  submittedCoverImageUri: '/front.jpg',
  cleanReferenceImageUri: '/clean-front.jpg',
  reviewerId: 'reviewer-1',
  proposals: [proposal],
  auditLog: [event],
};

const undoStep: AuditUndoStep = {
  id: 'undo-1',
  label: 'Change status to Accepted',
  cases: [{ ...auditCase, auditLog: [] }],
  selectedCaseIndex: 0,
  selectedProposalId: proposal.id,
  createdAt: '2026-06-04T14:30:00.500Z',
};

describe('auditDB', () => {
  beforeEach(async () => {
    await clearAuditWorkspace();
  });

  it('round-trips audit workspace through normalized IndexedDB stores', async () => {
    await saveAuditWorkspace([auditCase], [undoStep]);

    const workspace = await getAuditWorkspace();
    expect(workspace?.cases).toHaveLength(1);
    expect(workspace?.cases[0].proposals).toHaveLength(1);
    expect(workspace?.cases[0].auditLog[0]).toMatchObject({
      event_type: 'proposal_accepted',
      client_event_id: 'client-event-1',
      before: { status: 'pending' },
      after: { status: 'accepted' },
      source_models: sourceModels,
    });
    expect(workspace?.cases[0].proposals[0].vlmReviewReasons).toEqual([
      'vlm_required_missing',
    ]);
    expect(workspace?.undoStack[0]).toMatchObject({
      id: 'undo-1',
      selectedProposalId: proposal.id,
    });

    const db = await initDB();
    expect(await db.count('auditSessions')).toBe(1);
    expect(await db.count('auditProposals')).toBe(1);
    expect(await db.count('auditEvents')).toBe(1);
    expect(await db.count('auditUndoStacks')).toBe(1);
    expect(await db.count('auditSyncQueue')).toBe(1);
    const queueEntries = await db.getAll('auditSyncQueue');
    expect(queueEntries[0]).toMatchObject({
      id: 'client-event-1',
      event_id: 'event-1',
      status: 'queued',
      retry_count: 0,
    });
    db.close();
  });

  it('retains rejection reason and custom exclusion on local workspace reload', async () => {
    const current={...auditCase, auditLog:[], proposals:[{...proposal,status:'rejected' as const,rejectionReason:'artwork' as const,trainingExcluded:true}]};
    await saveAuditWorkspace([current], []);
    const saved=(await getAuditWorkspace())!.cases[0].proposals[0];
    expect(saved.rejectionReason).toBe('artwork');
    expect(saved.trainingExcluded).toBe(true);
  });

  it('round-trips rejected-duplicate canonical linkage through IndexedDB', async () => {
    const duplicate = {
      ...proposal,
      status: 'rejected' as const,
      rejectionReason: 'rejected_duplicate' as const,
      duplicateResolution: 'linked' as const,
      canonicalDuplicateAuditSessionId: auditCase.id,
      canonicalDuplicateProposalId: 'canonical-proposal',
    };
    await saveAuditWorkspace([{ ...auditCase, auditLog: [], proposals: [duplicate] }], []);

    expect((await getAuditWorkspace())?.cases[0].proposals[0]).toMatchObject({
      rejectionReason: 'rejected_duplicate',
      duplicateResolution: 'linked',
      canonicalDuplicateAuditSessionId: auditCase.id,
      canonicalDuplicateProposalId: 'canonical-proposal',
    });
  });

  it('round-trips comic identity metadata and the edit ledger through IndexedDB', async () => {
    const caseWithMetadata: AuditCase = {
      ...auditCase,
      metadata: {
        seriesTitle: 'Batman',
        issueNumber: '118',
        publisher: 'DC Comics',
        year: 1958,
        labelGrade: '9.4',
        certNo: '1234567890',
        pageQuality: 'OW/W',
        identitySource: 'label_ocr',
        identityMatchVerdict: 'same_issue',
      },
      metadataEdits: [
        {
          field: 'identity.series_name',
          original_value: 'batman',
          original_source: 'filename',
          new_value: 'Batman',
          edited_by: 'user',
          edited_at: '2026-06-04T14:29:30.000Z',
        },
      ],
    };

    await saveAuditWorkspace([caseWithMetadata], []);
    const workspace = await getAuditWorkspace();

    expect(workspace?.cases[0].metadata).toMatchObject({
      seriesTitle: 'Batman',
      issueNumber: '118',
      identityMatchVerdict: 'same_issue',
    });
    expect(workspace?.cases[0].metadataEdits).toEqual(caseWithMetadata.metadataEdits);
    expect(workspace?.cases[0].pageColor).toBe('off_white_to_white');
  });

  it('loads pre-existing audit sessions saved before comic metadata support with metadata left undefined', async () => {
    const db = await initDB();
    const legacySessionRecord = {
      id: auditCase.id,
      title: auditCase.title,
      issue: auditCase.issue,
      view: auditCase.view,
      imageUrl: auditCase.imageUrl,
      referenceLabel: auditCase.referenceLabel,
      pipelineVersion: auditCase.pipelineVersion,
      sourceModels: auditCase.sourceModels,
      pageColor: auditCase.pageColor,
      createdAt: auditCase.createdAt,
      updatedAt: auditCase.updatedAt,
      submittedCoverImageUri: auditCase.submittedCoverImageUri,
      cleanReferenceImageUri: auditCase.cleanReferenceImageUri,
      collectionItemId: auditCase.collectionItemId,
      gcdIssueId: auditCase.gcdIssueId,
      syncState: 'local' as const,
      // Intentionally no `metadata` / `metadataEdits` keys — simulates a
      // session record persisted before WO-2026-07-17-B shipped.
    };
    await db.put('auditSessions', legacySessionRecord);
    db.close();

    const workspace = await getAuditWorkspace();
    expect(workspace?.cases).toHaveLength(1);
    expect(workspace?.cases[0].id).toBe(auditCase.id);
    expect(workspace?.cases[0].metadata).toBeUndefined();
    expect(workspace?.cases[0].metadataEdits).toBeUndefined();
  });

  it('retains queued audit events after a saved case leaves the workspace', async () => {
    await saveAuditWorkspace([auditCase], []);
    await saveAuditWorkspace([], []);

    expect(await getAuditWorkspace()).toBeUndefined();

    const db = await initDB();
    expect(await db.count('auditSessions')).toBe(0);
    expect(await db.count('auditProposals')).toBe(0);
    expect(await db.count('auditEvents')).toBe(1);
    expect(await db.count('auditSyncQueue')).toBe(1);

    const retainedEvent = await db.get('auditEvents', event.event_id);
    expect(retainedEvent).toMatchObject({
      event_id: event.event_id,
      client_event_id: event.client_event_id,
      sync_status: 'queued',
    });
    db.close();
  });

  it('skips malformed audit events that cannot be keyed in IndexedDB', async () => {
    const malformedEvent = {
      at: '2026-06-10T14:24:00.000Z',
      action: 'proposal_removed',
      proposalIds: ['proposal-removed'],
    } as unknown as AuditEvent;

    await saveAuditWorkspace([{ ...auditCase, auditLog: [malformedEvent] }], []);

    const workspace = await getAuditWorkspace();
    expect(workspace?.cases[0].auditLog).toEqual([]);

    const db = await initDB();
    expect(await db.count('auditEvents')).toBe(0);
    expect(await db.count('auditSyncQueue')).toBe(0);
    db.close();
  });

  it('replays audit events to restore current proposal and page-color state', () => {
    const staleProposal: AuditProposal = {
      ...proposal,
      status: 'pending',
      vlmNotes: proposal.originalVlmNotes,
      reviewerNote: '',
      updatedAt: '2026-06-04T14:29:00.000Z',
    };
    const staleCase: AuditCase = {
      ...auditCase,
      pageColor: 'unknown',
      updatedAt: '2026-06-04T14:29:00.000Z',
      proposals: [staleProposal],
      auditLog: [
        {
          ...event,
          event_id: 'event-2',
          client_event_id: 'client-event-2',
          event_type: 'page_color_changed',
          proposal_id: null,
          created_at_client: '2026-06-04T14:31:00.000Z',
          before: { page_color: 'unknown' },
          after: { page_color: 'cream' },
          page_color: 'cream',
          display: { action: 'Page Color Changed', details: 'Cream' },
        },
        event,
      ],
    };

    const replayed = replayAuditCaseEvents(staleCase);

    expect(replayed.pageColor).toBe('cream');
    expect(replayed.proposals[0]).toMatchObject({
      status: 'accepted',
      vlmNotes: proposal.vlmNotes,
      vlmReviewReasons: proposal.vlmReviewReasons,
      reviewerNote: proposal.reviewerNote,
      updatedAt: '2026-06-04T14:30:01.000Z',
    });
    expect(replayed.updatedAt).toBe('2026-06-04T14:31:00.000Z');
  });

  it('replays deleted boxes as removed proposals', () => {
    const deleteEvent: AuditEvent = {
      ...event,
      event_id: 'event-delete',
      client_event_id: 'client-event-delete',
      event_type: 'box_deleted',
      created_at_client: '2026-06-04T14:32:00.000Z',
      before: event.after,
      after: { proposal_exists: false },
      display: { action: 'Box Deleted', details: 'Surface Wear removed from audit case' },
    };

    const replayed = replayAuditCaseEvents({
      ...auditCase,
      proposals: [proposal],
      auditLog: [deleteEvent, event],
    });

    expect(replayed.proposals).toHaveLength(0);
  });

  it('replays equal-timestamp events by client sequence', () => {
    const rejected: AuditEvent = {
      ...event,
      event_id: 'event-equal-1',
      client_event_id: 'client-equal-1',
      client_sequence: 1,
      event_type: 'proposal_rejected',
      created_at_client: '2026-06-04T14:32:00.000Z',
      after: { ...event.after, status: 'rejected' },
    };
    const accepted: AuditEvent = {
      ...event,
      event_id: 'event-equal-2',
      client_event_id: 'client-equal-2',
      client_sequence: 2,
      created_at_client: rejected.created_at_client,
    };

    const replayed = replayAuditCaseEvents({
      ...auditCase,
      proposals: [{ ...proposal, status: 'pending' }],
      auditLog: [accepted, rejected],
    });

    expect(replayed.proposals[0].status).toBe('accepted');
  });

  it('replays collection save events as collection links', () => {
    const collectionEvent: AuditEvent = {
      ...event,
      event_id: 'event-collection-save',
      client_event_id: 'client-event-collection-save',
      collection_item_id: 'collection-copy-1',
      event_type: 'collection_saved',
      proposal_id: null,
      created_at_client: '2026-06-04T14:33:00.000Z',
      before: { collection_item_id: null },
      after: { collection_item_id: 'collection-copy-1' },
      display: { action: 'Collection Saved', details: 'Batman #118 linked to collection' },
    };

    const replayed = replayAuditCaseEvents({
      ...auditCase,
      collectionItemId: null,
      auditLog: [collectionEvent],
    });

    expect(replayed.collectionItemId).toBe('collection-copy-1');
  });

  it('replays severity-band changes and clears', () => {
    const severityEvent: AuditEvent = {
      ...event,
      event_id: 'event-severity',
      client_event_id: 'client-event-severity',
      event_type: 'severity_changed',
      created_at_client: '2026-06-04T14:32:00.000Z',
      before: { ...event.after, severity_band: 2 },
      after: { ...event.after, severity_band: 4 },
      display: { action: 'Severity Changed', details: 'minor (2) to major (4)' },
    };
    const clearSeverityEvent: AuditEvent = {
      ...severityEvent,
      event_id: 'event-severity-clear',
      client_event_id: 'client-event-severity-clear',
      created_at_client: '2026-06-04T14:33:00.000Z',
      before: { ...event.after, severity_band: 4 },
      after: { ...event.after, severity_band: null },
      display: { action: 'Severity Changed', details: 'major (4) to Unset' },
    };

    const replayed = replayAuditCaseEvents({
      ...auditCase,
      proposals: [{ ...proposal, severityBand: 2, originalSeverityBand: 2 }],
      auditLog: [clearSeverityEvent, severityEvent],
    });

    expect(replayed.proposals[0].severityBand).toBeUndefined();
    expect(replayed.proposals[0].originalSeverityBand).toBe(2);
  });
});

it('saves outlines, reloads them, and clears them on a rectangle reset event', async () => {
  const polygon: [number,number][] = [[10,20],[80,60],[10,120]];
  const outlined = {...proposal, polygon, originalPolygon:polygon};
  const base = {...auditCase, proposals:[outlined], auditLog:[]};
  await saveAuditWorkspace([base],[]);
  expect((await getAuditWorkspace()).cases[0].proposals[0].polygon).toEqual(polygon);
  const reset = {...event, event_type:'bbox_reset' as const, after:{bbox:proposal.originalBbox,polygon:null}};
  expect(replayAuditCaseEvents({...base,auditLog:[reset]}).proposals[0].polygon).toBeUndefined();
  expect(replayAuditCaseEvents({...base,auditLog:[{...reset,after:{family:'foxing'}}]}).proposals[0].polygon).toEqual(polygon);
});
