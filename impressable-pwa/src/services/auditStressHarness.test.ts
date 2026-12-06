import { beforeEach, describe, expect, it, vi } from 'vitest';

import {
  clearAuditWorkspace,
  getAuditSyncSummary,
  getAuditWorkspace,
  saveAuditWorkspace,
} from '../db/auditDB';
import { processAuditSyncQueue } from './auditSyncService';
import { buildTrainingCandidateExport } from './auditTrainingExportService';
import type { AuditCase, AuditEvent, AuditProposal } from '../types/audit';

const sourceModels = {
  detector: 'dino_focus_zone',
  dino: 'facebook/dinov3-vits16-pretrain-lvd1689m',
  vlm: 'gemini-3.1-flash-image-preview',
  policy_version: 'dino-vlm-cover-audit-v1',
  pipeline: 'grading_pipeline',
};

function timestamp(index: number): string {
  return new Date(Date.UTC(2026, 5, 4, 14, 0, index)).toISOString();
}

function makeProposal(index: number): AuditProposal {
  const offset = index % 700;
  return {
    id: `proposal-${index}`,
    family: 'surface_wear',
    originalFamily: 'surface_wear',
    bbox: [10 + offset, 20 + offset, 70 + offset, 110 + offset],
    originalBbox: [10 + offset, 20 + offset, 70 + offset, 110 + offset],
    status: 'accepted',
    originalStatus: 'pending',
    source: 'dino_vlm',
    pressability: 'low',
    colorBreak: false,
    dino: { rank: 1, score: 0.8, percentile: 80, componentPad: 0.02 },
    vlm: { mode: 'combined', model: sourceModels.vlm, confidence: 0.8, parsed: true },
    vlmNotes: `Stress proposal ${index}`,
    originalVlmNotes: `Stress proposal ${index}`,
    reviewerNote: '',
    updatedAt: timestamp(index),
  };
}

function makeEvent(caseId: string, proposal: AuditProposal, index: number): AuditEvent {
  return {
    event_id: `event-${index}`,
    client_event_id: `client-event-${index}`,
    audit_session_id: caseId,
    collection_item_id: `copy-${index}`,
    gcd_issue_id: 1000 + index,
    view: index % 2 === 0 ? 'front_flat' : 'back_flat',
    proposal_id: proposal.id,
    event_type: 'proposal_accepted',
    created_at_client: timestamp(index),
    created_at_server: null,
    reviewer_id: 'stress-reviewer',
    online_state: 'offline',
    source_models: sourceModels,
    before: {
      bbox: proposal.originalBbox,
      family: proposal.originalFamily,
      status: 'pending',
      proposal_exists: true,
    },
    after: {
      bbox: proposal.bbox,
      family: proposal.family,
      status: 'accepted',
      proposal_exists: true,
    },
    page_color: 'unknown',
    display: { action: 'Proposal Accepted', details: proposal.id },
    sync_status: 'queued',
  };
}

function makeStressCases(count: number): AuditCase[] {
  return Array.from({ length: count }, (_, index) => {
    const proposal = makeProposal(index);
    const caseId = `stress-session-${index}`;
    return {
      id: caseId,
      title: `Stress Comic ${index + 1}`,
      issue: String(index + 1),
      view: index % 2 === 0 ? 'front_flat' : 'back_flat',
      imageUrl: `/stress/${index}.jpg`,
      referenceLabel: 'Stress reference',
      pipelineVersion: 'stress-v1',
      sourceModels,
      pageColor: 'unknown',
      createdAt: timestamp(index),
      updatedAt: timestamp(index),
      collectionItemId: `copy-${index}`,
      gcdIssueId: 1000 + index,
      submittedCoverImageUri: `/stress/${index}.jpg`,
      cleanReferenceImageUri: `/stress/clean-${index}.jpg`,
      reviewerId: 'stress-reviewer',
      proposals: [proposal],
      auditLog: [makeEvent(caseId, proposal, index)],
    };
  });
}

describe('audit stress harness', () => {
  beforeEach(async () => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    await clearAuditWorkspace();
  });

  it.each([25, 100, 500])('round-trips %i queued audit proposals through IndexedDB and training export', async (count) => {
    await saveAuditWorkspace(makeStressCases(count), []);

    const workspace = await getAuditWorkspace();
    const proposals = workspace?.cases.flatMap((auditCase) => auditCase.proposals) ?? [];
    const exportPayload = buildTrainingCandidateExport(workspace?.cases ?? [], '2026-06-04T15:00:00.000Z');
    const summary = await getAuditSyncSummary();

    expect(workspace?.cases).toHaveLength(count);
    expect(proposals).toHaveLength(count);
    expect(exportPayload.candidate_count).toBe(count);
    expect(summary).toMatchObject({ total: count, queued: count });
  });

  it('drains a 500-event offline queue in reconnect-sized batches', async () => {
    await saveAuditWorkspace(makeStressCases(500), []);
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(JSON.stringify({ created_at_server: '2026-06-04T15:30:00.000Z' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    );

    let summary = await getAuditSyncSummary();
    for (let attempt = 0; attempt < 25 && summary.total > 0; attempt += 1) {
      summary = await processAuditSyncQueue({ force: true });
    }

    expect(summary).toMatchObject({ total: 0, queued: 0, failed: 0 });
    expect(fetch).toHaveBeenCalledTimes(500);
    // 500 writes and sends take about 2.3 s alone and more than the default 5 s when the whole suite
    // runs beside them (three time-outs on 11 Nov 2026). The test checks that the queue drains, not how fast.
  }, 20_000);
});
