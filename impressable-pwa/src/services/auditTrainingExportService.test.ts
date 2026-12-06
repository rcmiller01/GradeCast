import { describe, expect, it } from 'vitest';

import { buildTrainingCandidateExport } from './auditTrainingExportService';
import type { AuditCase, AuditEvent, AuditProposal } from '../types/audit';

const sourceModels = {
  detector: 'dino_focus_zone',
  dino: 'facebook/dinov3-vits16-pretrain-lvd1689m',
  vlm: 'gemini-3.1-flash-image-preview',
  policy_version: 'dino-vlm-cover-audit-v1',
  pipeline: 'grading_pipeline',
};

const proposal: AuditProposal = {
  id: 'proposal-1',
  family: 'foxing',
  originalFamily: 'stain',
  severityBand: 4,
  originalSeverityBand: 2,
  bbox: [20, 30, 100, 150],
  originalBbox: [10, 20, 90, 140],
  status: 'accepted',
  originalStatus: 'pending',
  source: 'dino_vlm',
  pressability: 'unknown',
  colorBreak: false,
  dino: { rank: 1, score: 0.91, percentile: 91, componentPad: 0.02 },
  vlm: {
    mode: 'combined',
    model: sourceModels.vlm,
    confidence: 0.91,
    parsed: true,
    evidence: {
      source: 'fused',
      detector_confidence: 0.72,
      pre_fusion_confidence: 0.68,
      post_fusion_confidence: 0.82,
      proposal_sources: ['rfdetr:foxing_v7', 'yolo_sahi'],
      proposal_source_count: 2,
      fused_group_size: 2,
      dino: { rank: 1, score: 0.91, percentile: 91, componentPad: 0.02 },
    },
  },
  vlmNotes: 'Corrected VLM explanation.',
  originalVlmNotes: 'Original VLM explanation.',
  vlmReviewReasons: ['vlm_required_missing'],
  originalVlmReviewReasons: ['vlm_required_missing'],
  reviewerNote: 'QA accepted after family correction.',
  updatedAt: '2026-06-04T14:04:00.000Z',
};

function makeEvent(event_id: string, event_type: AuditEvent['event_type'], after: AuditEvent['after']): AuditEvent {
  const minute = event_id === 'event-delete' ? '04' : `0${event_id.slice(-1)}`;
  return {
    event_id,
    client_event_id: `client-${event_id}`,
    audit_session_id: 'session-1',
    collection_item_id: 'copy-1',
    gcd_issue_id: 123,
    view: 'front_flat',
    proposal_id: proposal.id,
    event_type,
    created_at_client: `2026-06-04T14:${minute}:00.000Z`,
    created_at_server: null,
    reviewer_id: 'reviewer-1',
    online_state: 'offline',
    source_models: sourceModels,
    before: {
      bbox: proposal.originalBbox,
      family: proposal.originalFamily,
      status: 'pending',
      proposal_exists: true,
    },
    after,
    page_color: 'unknown',
    display: { action: event_type, details: event_type },
    sync_status: 'queued',
  };
}

const auditCase: AuditCase = {
  id: 'session-1',
  title: 'Batman',
  issue: '118',
  view: 'front_flat',
  imageUrl: '/covers/front.jpg',
  referenceLabel: 'Clean reference available',
  pipelineVersion: 'grading-v1',
  sourceModels,
  pageColor: 'unknown',
  createdAt: '2026-06-04T14:00:00.000Z',
  updatedAt: '2026-06-04T14:04:00.000Z',
  collectionItemId: 'copy-1',
  gcdIssueId: 123,
  rlGroupId: 'rl-job-1-00001',
  rlGroupIndex: 1,
  rlGroupSize: 100,
  submittedCoverImageUri: '/covers/front.jpg',
  cleanReferenceImageUri: '/covers/clean-front.jpg',
  reviewerId: 'reviewer-1',
  proposals: [proposal],
  auditLog: [
    makeEvent('event-3', 'proposal_accepted', { ...makeEvent('event-2', 'bbox_resized', null).before, status: 'accepted' }),
    makeEvent('event-2', 'bbox_resized', { bbox: proposal.bbox, family: proposal.originalFamily, status: 'pending', proposal_exists: true }),
    makeEvent('event-1', 'family_changed', { bbox: proposal.bbox, family: proposal.family, status: 'pending', proposal_exists: true }),
    {
      ...makeEvent('event-delete', 'box_deleted', { proposal_exists: false }),
      proposal_id: 'proposal-deleted',
      before: {
        bbox: [300, 300, 360, 390],
        family: 'surface_wear',
        status: 'pending',
        proposal_exists: true,
      },
    },
  ],
};

describe('auditTrainingExportService', () => {
  it('never exports custom findings, even after reclassification or deletion', () => {
    for (const p of [{...proposal, family:'custom' as const}, {...proposal, trainingExcluded:true}, {...proposal, originalFamily:'custom' as const}]) {
      expect(buildTrainingCandidateExport([{...auditCase, proposals:[p],auditLog:[]}]).candidates).toEqual([]);
    }
    const customEvent=makeEvent('event-1','family_changed',{family:'custom',proposal_exists:true});
    const changed={...auditCase,proposals:[proposal],auditLog:[customEvent]};
    expect(buildTrainingCandidateExport([changed]).candidates).toEqual([]);
    const deleted=makeEvent('event-delete','box_deleted',{proposal_exists:false});
    expect(buildTrainingCandidateExport([{...changed,proposals:[],auditLog:[deleted,customEvent]}]).candidates).toEqual([]);
  });

  it('retains the reason alongside a rejected negative signal', () => {
    const event={...makeEvent('event-1','proposal_rejected',{status:'rejected',rejection_reason:'artwork'}),reason:'artwork'};
    const result=buildTrainingCandidateExport([{...auditCase, proposals:[{...proposal,status:'rejected',rejectionReason:'artwork'}],auditLog:[event]}]);
    expect(result.candidates[0].final.rejection_reason).toBe('artwork');
    expect(JSON.stringify(result.candidates[0])).toContain('artwork');
  });

  it('exports a linked rejected duplicate without converting it to detector background', () => {
    const duplicate = {
      ...proposal,
      id: 'duplicate-1',
      status: 'rejected' as const,
      rejectionReason: 'rejected_duplicate' as const,
      duplicateResolution: 'linked' as const,
      canonicalDuplicateAuditSessionId: auditCase.id,
      canonicalDuplicateProposalId: proposal.id,
    };
    const result = buildTrainingCandidateExport([{ ...auditCase, proposals: [proposal, duplicate], auditLog: [] }]);
    const candidate = result.candidates.find((row) => row.proposal_id === duplicate.id);

    expect(candidate?.training_targets).toContain('rejected_duplicate');
    expect(candidate?.training_targets).not.toContain('rejected_negative');
    expect(candidate?.final).toMatchObject({
      bbox: duplicate.bbox,
      confidence: 0.72,
      rejection_reason: 'rejected_duplicate',
      duplicate_resolution: 'linked',
      canonical_duplicate_audit_session_id: auditCase.id,
      canonical_duplicate_proposal_id: proposal.id,
    });
  });

  it('quarantines an unresolved duplicate from ordinary negative targets', () => {
    const duplicate = {
      ...proposal,
      status: 'rejected' as const,
      rejectionReason: 'rejected_duplicate' as const,
      duplicateResolution: 'needs_canonical' as const,
    };
    const result = buildTrainingCandidateExport([{ ...auditCase, proposals: [duplicate], auditLog: [] }]);
    expect(result.candidates[0].training_targets).toContain('duplicate_unresolved');
    expect(result.candidates[0].training_targets).not.toContain('rejected_negative');
  });
  it('exports accepted edited proposals as multi-target training candidates', () => {
    const result = buildTrainingCandidateExport([auditCase], '2026-06-04T15:00:00.000Z');
    const current = result.candidates.find((candidate) => candidate.proposal_id === 'proposal-1');

    expect(result.schema_version).toBe('audit_training_candidates.v1');
    expect(current?.training_targets).toEqual(
      expect.arrayContaining([
        'accepted_positive',
        'localization_correction',
        'classification_correction',
        'explanation_feedback',
      ]),
    );
    expect(current).toMatchObject({
      image_uri: '/covers/front.jpg',
      clean_reference_image_uri: '/covers/clean-front.jpg',
      gcd_issue_id: 123,
      rl_group_id: 'rl-job-1-00001',
      rl_group_index: 1,
      rl_group_size: 100,
      original: {
        bbox: [10, 20, 90, 140],
        family: 'stain',
        severity_band: 2,
        vlm_review_reasons: ['vlm_required_missing'],
      },
      final: {
        bbox: [20, 30, 100, 150],
        family: 'foxing',
        severity_band: 4,
        status: 'accepted',
        vlm_review_reasons: ['vlm_required_missing'],
        confidence: 0.72,
        evidence: {
          detector_confidence: 0.72,
          post_fusion_confidence: 0.82,
        },
      },
    });
  });

  it('exports deleted boxes as negative candidates from delete events', () => {
    const result = buildTrainingCandidateExport([auditCase], '2026-06-04T15:00:00.000Z');
    const deleted = result.candidates.find((candidate) => candidate.proposal_id === 'proposal-deleted');

    expect(deleted?.training_targets).toEqual(['deleted_negative']);
    expect(deleted?.original).toMatchObject({
      proposal_exists: true,
      bbox: [300, 300, 360, 390],
      family: 'surface_wear',
    });
    expect(deleted?.final).toEqual({ proposal_exists: false });
  });
});

it('exports exact outlines alongside compatible boxes and marks shape-only edits', () => {
  const polygon: [number,number][] = [[20,30],[100,80],[20,150]];
  const data = buildTrainingCandidateExport([{...auditCase, auditLog:[], proposals:[{...proposal, polygon, originalBbox:proposal.bbox}]}]);
  const candidate = data.candidates[0];
  expect(candidate.final.polygon).toEqual(polygon);
  expect(candidate.original.polygon).toBeNull();
  expect(candidate.training_targets).toContain('localization_correction');
});
