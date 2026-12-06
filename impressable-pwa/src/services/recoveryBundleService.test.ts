import { beforeEach, describe, expect, it } from 'vitest';

import {
  clearAuditWorkspace,
  getAuditEventEntries,
  getAuditSyncQueueEntries,
  getAuditSyncSummary,
  getAuditWorkspace,
} from '../db/auditDB';
import type { AuditCase, AuditEvent, AuditProposal, AuditSyncQueueEntry } from '../types/audit';
import {
  buildRecoveryBundle,
  parseRecoveryBundle,
  restoreRecoveryBundle,
  type RecoveryBundle,
} from './recoveryBundleService';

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
  vlmNotes: 'Reviewed note.',
  originalVlmNotes: 'Original note.',
  reviewerNote: '',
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
  created_at_client: '2026-06-04T14:30:00.000Z',
  created_at_server: null,
  reviewer_id: 'reviewer-1',
  online_state: 'online',
  source_models: sourceModels,
  before: { bbox: proposal.originalBbox, family: proposal.family, status: 'pending', proposal_exists: true },
  after: { bbox: proposal.bbox, family: proposal.family, status: 'accepted', proposal_exists: true },
  page_color: 'unknown',
  display: { action: 'Proposal Accepted', details: 'Surface Wear set to Accepted' },
  sync_status: 'syncing',
};

function makeWorkspace(): { cases: AuditCase[]; undoStack: [] } {
  return {
    cases: [
      {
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
      },
    ],
    undoStack: [],
  };
}

function makeBundle(syncQueue: AuditSyncQueueEntry[]): RecoveryBundle {
  return {
    schema_version: 'comic_grader_recovery_bundle.v1',
    exported_at: '2026-06-04T15:00:00.000Z',
    app: {
      source: 'impressable-pwa',
      api_base_url: 'http://localhost:5031',
      online: true,
    },
    backend_readiness: null,
    local_storage: {
      usage: {
        scans: 0,
        batchStates: 0,
        collection: 0,
        listingDrafts: 0,
        premiumJobs: 0,
        catalogCache: 0,
        auditWorkspace: 0,
        auditSyncQueue: 0,
        total: 0,
      },
      counts: {
        scans: 0,
        batchStates: 0,
        collection: 0,
        listingDrafts: 0,
        premiumJobs: 0,
        catalogCache: 0,
        auditSessions: 0,
        auditProposals: 0,
        auditEvents: 0,
        auditSyncQueue: 0,
      },
    },
    audit: {
      workspace: makeWorkspace(),
      events: [event],
      sync_summary: { queued: 0, syncing: 1, failed: 0, synced: 0, total: 1 },
      sync_queue: syncQueue,
      training_candidates: null,
    },
  };
}

describe('recoveryBundleService', () => {
  beforeEach(async () => {
    await clearAuditWorkspace();
  });

  it('rejects unsupported bundle versions', () => {
    expect(() => parseRecoveryBundle({ schema_version: 'wrong' })).toThrow(
      'Unsupported recovery bundle version',
    );
  });

  it('builds and restores an audit recovery bundle', async () => {
    const bundle = makeBundle([
      {
        id: event.client_event_id,
        event_id: event.event_id,
        client_event_id: event.client_event_id,
        audit_session_id: event.audit_session_id,
        created_at: event.created_at_client,
        retry_count: 2,
        status: 'syncing',
      },
    ]);

    const result = await restoreRecoveryBundle(bundle);
    const events = await getAuditEventEntries();
    const workspace = await getAuditWorkspace();
    const queue = await getAuditSyncQueueEntries();
    const summary = await getAuditSyncSummary();

    expect(result).toEqual({ restored_cases: 1, restored_queue_entries: 1 });
    expect(events).toHaveLength(1);
    expect(events[0].event_id).toBe(event.event_id);
    expect(workspace?.cases[0].id).toBe('session-1');
    expect(queue[0]).toMatchObject({ status: 'queued', retry_count: 2 });
    expect(summary).toMatchObject({ total: 1, queued: 1, syncing: 0 });
  });

  it('exports the current audit workspace into the recovery bundle shape', async () => {
    await restoreRecoveryBundle(makeBundle([]));

    const bundle = await buildRecoveryBundle({
      apiBaseUrl: 'http://localhost:5031',
      exportedAt: '2026-06-04T15:00:00.000Z',
    });

    expect(bundle.schema_version).toBe('comic_grader_recovery_bundle.v1');
    expect(bundle.audit.workspace?.cases).toHaveLength(1);
    expect(bundle.audit.events).toHaveLength(1);
    expect(bundle.audit.events?.[0].event_id).toBe(event.event_id);
    expect(bundle.audit.training_candidates?.case_count).toBe(1);
  });
});
