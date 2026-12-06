import { describe, expect, it } from 'vitest';
import type { AuditCase, AuditEvent } from '../types/audit';
import { restoreDuplicateLinkage } from './restoreDuplicateLinkage';

const event = (sequence: number, after: AuditEvent['after']) => ({ audit_session_id: 'case', proposal_id: 'duplicate',
  client_sequence: sequence, event_id: `event-${sequence}`, created_at_client: '2026-09-07T00:00:00Z', after }) as AuditEvent;
const linked = { status: 'rejected', rejection_reason: 'rejected_duplicate', duplicate_resolution: 'linked',
  canonical_duplicate_audit_session_id: 'case', canonical_duplicate_proposal_id: 'canonical' } as const;
const fixture = () => ({ id: 'case', proposals: [{ id: 'duplicate', status: 'rejected', rejectionReason: 'rejected_duplicate',
  bbox: [1, 2, 3, 4], reviewerNote: 'Keep my edits' }], auditLog: [event(2, linked)] }) as AuditCase;

describe('legacy duplicate linkage recovery', () => {
  it('restores the recorded canonical choice without changing edits or history', () => {
    const original = fixture(); const before = structuredClone(original);
    const result = restoreDuplicateLinkage(original);
    expect(result.proposals[0]).toEqual({ ...original.proposals[0], duplicateResolution: 'linked',
      canonicalDuplicateAuditSessionId: 'case', canonicalDuplicateProposalId: 'canonical' });
    expect(result.auditLog).toEqual(before.auditLog);
    expect(original).toEqual(before);
    expect(restoreDuplicateLinkage(result)).toEqual(result);
  });
  it('uses the latest explicit state and does not resurrect a cleared canonical choice', () => {
    const input = fixture(); input.auditLog.push(event(3, { ...linked, duplicate_resolution: 'needs_canonical',
      canonical_duplicate_audit_session_id: null, canonical_duplicate_proposal_id: null }));
    expect(restoreDuplicateLinkage(input).proposals[0]).toEqual({ ...input.proposals[0], duplicateResolution: 'needs_canonical' });
  });
  it('does not invent links without evidence or overwrite present fields', () => {
    const input = fixture(); input.auditLog = [];
    expect(restoreDuplicateLinkage(input)).toEqual(input);
    input.auditLog = fixture().auditLog; input.proposals[0].duplicateResolution = 'needs_canonical';
    expect(restoreDuplicateLinkage(input)).toEqual(input);
    input.proposals[0].duplicateResolution = undefined; input.proposals[0].status = 'accepted';
    expect(restoreDuplicateLinkage(input)).toEqual(input);
  });
  it('does not use an earlier link after a later cleared state', () => {
    const input = fixture(); input.auditLog.push(event(3, { status: 'accepted', rejection_reason: null, duplicate_resolution: null }));
    expect(restoreDuplicateLinkage(input)).toEqual(input);
  });
});
