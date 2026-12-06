import { describe, expect, it } from 'vitest';

import {
  auditFamilyDriftRows,
  auditThroughput,
  markProposalHumanVerified,
  partitionAuditCase,
  proposalIsHumanVerified,
  saveBlockersForAuditBook,
} from './auditTriageService';
import type { AuditCase, AuditEvent, AuditProposal } from '../types/audit';


const sourceModels = {
  detector: 'legacy_gold',
  dino: 'none',
  vlm: 'codex-first-pass',
  policy_version: 'first-pass-approved-2026-07-19-v1',
};


function proposal(
  id: string,
  overrides: Partial<AuditProposal> = {},
): AuditProposal {
  return {
    id,
    family: 'corner_wear',
    originalFamily: 'corner_wear',
    bbox: [10, 20, 80, 120],
    originalBbox: [10, 20, 80, 120],
    status: 'accepted',
    originalStatus: 'needs_review',
    severityBand: 2,
    originalSeverityBand: 2,
    source: 'legacy_gold',
    pressability: 'none',
    colorBreak: true,
    vlm: {
      mode: 'combined',
      model: 'codex-first-pass',
      confidence: null,
      parsed: true,
      evidence: {
        audit_auto_resolved: true,
        auto_resolve_decision: 'accepted',
        auto_resolve_policy_version: 'first-pass-approved-2026-07-19-v1',
        auto_resolve_agreement: 0.986111,
        auto_resolve_wilson_lower_95: 0.925434,
        qa_sample: false,
        human_verified: false,
      },
    },
    vlmNotes: 'First-pass accepted.',
    originalVlmNotes: 'First-pass accepted.',
    reviewerNote: '',
    updatedAt: '2026-07-19T12:00:00Z',
    ...overrides,
  };
}


function humanEvent(
  selected: AuditProposal,
  type: AuditEvent['event_type'] = 'proposal_accepted',
  overrides: Partial<AuditEvent> = {},
): AuditEvent {
  return {
    event_id: `event-${selected.id}-${type}`,
    client_event_id: `client-${selected.id}-${type}`,
    client_sequence: 2,
    audit_session_id: 'audit:fixture-wave:front_flat',
    collection_item_id: null,
    gcd_issue_id: null,
    view: 'front_flat',
    proposal_id: selected.id,
    event_type: type,
    created_at_client: '2026-07-19T12:01:00Z',
    created_at_server: null,
    reviewer_id: 'robert',
    online_state: 'offline',
    source_models: sourceModels,
    before: { status: 'accepted' },
    after: { status: type === 'proposal_rejected' ? 'rejected' : 'accepted' },
    page_color: 'unknown',
    display: { action: type, details: type },
    sync_status: 'queued',
    ...overrides,
  };
}


function auditCase(proposals: AuditProposal[], auditLog: AuditEvent[] = []): AuditCase {
  return {
    id: 'audit:fixture-wave:front_flat',
    title: 'Fixture Book',
    issue: '1',
    view: 'front_flat',
    imageUrl: '/fixture.jpg',
    referenceLabel: 'Fixture',
    pipelineVersion: 'legacy_gold_codex_first_pass.v1',
    sourceModels,
    createdAt: '2026-07-19T12:00:00Z',
    updatedAt: '2026-07-19T12:00:00Z',
    proposals,
    auditLog,
  };
}


const severityRequired = () => true;


describe('audit triage', () => {
  it('partitions needs-decision, spot-check, and family-collapsed auto-resolved items', () => {
    const manual = proposal('manual', {
      status: 'needs_review',
      vlm: { mode: 'combined', model: 'human', confidence: null, parsed: true },
    });
    const spot = proposal('spot', {
      vlm: {
        ...proposal('spot-base').vlm,
        evidence: { ...(proposal('spot-base').vlm.evidence ?? {}), qa_sample: true },
      },
    });
    const auto = proposal('auto');

    const buckets = partitionAuditCase(auditCase([auto, manual, spot]));

    expect(buckets.needsDecision.map((row) => row.id)).toEqual(['manual']);
    expect(buckets.spotCheck.map((row) => row.id)).toEqual(['spot']);
    expect(buckets.autoResolvedByFamily.get('corner_wear')?.map((row) => row.id)).toEqual(['auto']);
  });

  it('leaves untouched auto-resolved proposals unverified and out of Save Book blockers', () => {
    const auto = proposal('auto');
    const selectedCase = auditCase([auto]);

    expect(proposalIsHumanVerified(auto, selectedCase.auditLog)).toBe(false);
    expect(saveBlockersForAuditBook([selectedCase], severityRequired)).toEqual([]);
    expect(selectedCase.auditLog).toEqual([]);
    expect(auto.vlm.evidence?.human_verified).toBe(false);
  });

  it('blocks an unresolved spot check and releases it after an explicit accept event', () => {
    const spot = proposal('spot', {
      vlm: {
        ...proposal('spot-base').vlm,
        evidence: { ...(proposal('spot-base').vlm.evidence ?? {}), qa_sample: true },
      },
    });
    const unresolved = auditCase([spot]);
    const confirmed = auditCase([spot], [humanEvent(spot)]);

    expect(saveBlockersForAuditBook([unresolved], severityRequired)[0].reason).toBe('spot_check');
    expect(proposalIsHumanVerified(spot, confirmed.auditLog)).toBe(true);
    expect(saveBlockersForAuditBook([confirmed], severityRequired)).toEqual([]);
  });

  it('requires a human confirmation for a non-auto first-pass projection', () => {
    const projected = proposal('projected', {
      vlm: { mode: 'combined', model: 'codex-first-pass', confidence: null, parsed: true },
    });
    const modelEvent = humanEvent(projected, 'proposal_accepted', {
      reason: 'audit_first_pass_projection',
      client_sequence: 1,
    });
    const beforeReview = auditCase([projected], [modelEvent]);
    const afterReview = auditCase([projected], [humanEvent(projected), modelEvent]);

    expect(saveBlockersForAuditBook([beforeReview], severityRequired)[0].reason).toBe('decision');
    expect(saveBlockersForAuditBook([afterReview], severityRequired)).toEqual([]);
  });

  it('marks any durable edit as human verified and review-everything requires that touch', () => {
    const auto = proposal('auto');
    const selectedCase = auditCase([auto]);

    expect(saveBlockersForAuditBook([selectedCase], severityRequired, true)[0].reason).toBe('decision');
    expect(partitionAuditCase(selectedCase, true).needsDecision).toEqual([auto]);
    expect(markProposalHumanVerified(auto).vlm.evidence?.human_verified).toBe(true);
  });

  it('blocks rejected duplicates until they have an accepted canonical proposal link', () => {
    const unresolved = proposal('duplicate', {
      status: 'rejected',
      rejectionReason: 'rejected_duplicate',
      duplicateResolution: 'needs_canonical',
    });
    const linked = {
      ...unresolved,
      duplicateResolution: 'linked' as const,
      canonicalDuplicateAuditSessionId: 'audit:fixture-wave:front_flat',
      canonicalDuplicateProposalId: 'canonical-1',
    };
    const canonical = proposal('canonical-1');

    expect(saveBlockersForAuditBook(
      [auditCase([unresolved], [humanEvent(unresolved, 'proposal_rejected')])],
      severityRequired,
    )[0].reason)
      .toBe('duplicate_canonical');
    expect(saveBlockersForAuditBook(
      [auditCase([linked, canonical], [humanEvent(linked, 'proposal_rejected')])],
      severityRequired,
    )).toEqual([]);

    expect(saveBlockersForAuditBook(
      [auditCase([linked, { ...canonical, status: 'rejected' }], [humanEvent(linked, 'proposal_rejected')])],
      severityRequired,
    )[0].reason).toBe('duplicate_canonical');
  });

  it('counts spot-check confirmations and disagreements and warns at two disagreements', () => {
    const confirmed = proposal('confirmed', {
      vlm: { ...proposal('confirmed-base').vlm, evidence: { ...(proposal('confirmed-base').vlm.evidence ?? {}), qa_sample: true } },
    });
    const disagreedOne = proposal('disagreed-1', {
      status: 'rejected',
      vlm: { ...proposal('d1-base').vlm, evidence: { ...(proposal('d1-base').vlm.evidence ?? {}), qa_sample: true } },
    });
    const disagreedTwo = proposal('disagreed-2', {
      status: 'rejected',
      vlm: { ...proposal('d2-base').vlm, evidence: { ...(proposal('d2-base').vlm.evidence ?? {}), qa_sample: true } },
    });
    const selectedCase = auditCase(
      [confirmed, disagreedOne, disagreedTwo],
      [
        humanEvent(confirmed),
        humanEvent(disagreedOne, 'proposal_rejected'),
        humanEvent(disagreedTwo, 'proposal_rejected'),
      ],
    );

    expect(auditFamilyDriftRows([selectedCase])).toMatchObject([{
      family: 'corner_wear',
      autoResolved: 3,
      spotCheckConfirmed: 1,
      spotCheckDisagreed: 2,
      agreement: 0.986111,
      wilsonLower95: 0.925434,
      warning: true,
    }]);
  });

  it('separates human, unattended auto, and spot-check throughput', () => {
    const auto = proposal('auto');
    const spot = proposal('spot', {
      vlm: { ...proposal('spot-base').vlm, evidence: { ...(proposal('spot-base').vlm.evidence ?? {}), qa_sample: true } },
    });
    const human = proposal('human', {
      vlm: { mode: 'combined', model: 'model', confidence: null, parsed: true },
    });
    const selectedCase = auditCase([auto, spot, human], [humanEvent(spot), humanEvent(human)]);

    expect(auditThroughput([selectedCase])).toEqual({
      humanDecisions: 1,
      autoResolvedUntouched: 1,
      spotChecked: 1,
    });
  });
});
