import { beforeEach, describe, expect, it, vi } from 'vitest';

import { clearAuditWorkspace, getAuditSyncSummary, saveAuditWorkspace } from '../db/auditDB';
import { processAuditSyncQueue } from './auditSyncService';
import type { AuditCase, AuditEvent, AuditProposal } from '../types/audit';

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
  reviewerNote: 'QA accepted.',
  updatedAt: '2026-06-04T14:30:00.000Z',
};

function makeEvent(id: string, createdAt: string): AuditEvent {
  return {
    event_id: id,
    client_event_id: `client-${id}`,
    audit_session_id: 'session-1',
    collection_item_id: null,
    gcd_issue_id: 123,
    view: 'front_flat',
    proposal_id: proposal.id,
    event_type: 'proposal_accepted',
    created_at_client: createdAt,
    created_at_server: null,
    reviewer_id: 'reviewer-1',
    online_state: 'online',
    source_models: sourceModels,
    before: { bbox: proposal.originalBbox, family: proposal.family, status: 'pending', proposal_exists: true },
    after: { bbox: proposal.bbox, family: proposal.family, status: 'accepted', proposal_exists: true },
    page_color: 'unknown',
    display: { action: 'Proposal Accepted', details: 'Surface Wear set to Accepted' },
    sync_status: 'queued',
  };
}

function makeAuditCase(auditLog: AuditEvent[]): AuditCase {
  return {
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
    auditLog,
  };
}

describe('auditSyncService', () => {
  beforeEach(async () => {
    vi.restoreAllMocks();
    await clearAuditWorkspace();
  });

  it('posts queued audit events oldest-first and removes synced queue entries', async () => {
    const newerEvent = makeEvent('event-newer', '2026-06-04T14:31:00.000Z');
    const olderEvent = makeEvent('event-older', '2026-06-04T14:30:00.000Z');
    await saveAuditWorkspace([makeAuditCase([newerEvent, olderEvent])], []);

    const fetchMock = vi.fn(async () =>
      new Response(JSON.stringify({ created_at_server: '2026-06-04T14:32:00.000Z' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
    vi.stubGlobal('fetch', fetchMock);

    const summary = await processAuditSyncQueue({ force: true });

    expect(fetchMock).toHaveBeenCalledTimes(2);
    const firstBody = JSON.parse(fetchMock.mock.calls[0][1]?.body as string) as AuditEvent;
    const secondBody = JSON.parse(fetchMock.mock.calls[1][1]?.body as string) as AuditEvent;
    expect(firstBody.event_id).toBe('event-older');
    expect(secondBody.event_id).toBe('event-newer');
    expect(summary.total).toBe(0);
    expect(await getAuditSyncSummary()).toMatchObject({ total: 0, queued: 0, failed: 0 });
  });

  it('posts equal-timestamp events by client sequence', async () => {
    const secondEvent = { ...makeEvent('event-second', '2026-06-04T14:30:00.000Z'), client_sequence: 2 };
    const firstEvent = { ...makeEvent('event-first', secondEvent.created_at_client), client_sequence: 1 };
    await saveAuditWorkspace([makeAuditCase([secondEvent, firstEvent])], []);

    const fetchMock = vi.fn(async () => new Response('{}', {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    }));
    vi.stubGlobal('fetch', fetchMock);

    await processAuditSyncQueue({ force: true });

    const posted = fetchMock.mock.calls.map((call) =>
      JSON.parse(call[1]?.body as string) as AuditEvent);
    expect(posted.map((row) => row.client_sequence)).toEqual([1, 2]);
  });

  it('keeps failed entries queued for retry metadata', async () => {
    const event = makeEvent('event-failed', '2026-06-04T14:30:00.000Z');
    await saveAuditWorkspace([makeAuditCase([event])], []);

    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(JSON.stringify({ detail: 'Backend unavailable' }), {
          status: 503,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    );

    const summary = await processAuditSyncQueue({ force: true });

    expect(summary).toMatchObject({ total: 1, failed: 1 });
  });

  it('force-retries failed audit events before their deferred retry time', async () => {
    const event = makeEvent('event-force-retry', '2026-06-04T14:30:00.000Z');
    await saveAuditWorkspace([makeAuditCase([event])], []);

    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(JSON.stringify({ detail: 'Backend unavailable' }), {
          status: 503,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    );

    await processAuditSyncQueue({ force: true });
    expect(await getAuditSyncSummary()).toMatchObject({ total: 1, failed: 1 });

    const fetchMock = vi.fn(async () =>
      new Response(JSON.stringify({ created_at_server: '2026-06-04T14:32:00.000Z' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
    vi.stubGlobal('fetch', fetchMock);

    const summary = await processAuditSyncQueue({ force: true });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(summary).toMatchObject({ total: 0, queued: 0, failed: 0 });
  });
});
