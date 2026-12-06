import type { AuditCase } from '../types/audit';
import { compareAuditEvents } from './auditEventOrdering';

/** Repair fields dropped by the old importer using the reviewer's recorded state. */
export function restoreDuplicateLinkage(auditCase: AuditCase): AuditCase {
  const events = [...auditCase.auditLog].sort(compareAuditEvents).reverse();
  return { ...auditCase, proposals: auditCase.proposals.map(proposal => {
    if (proposal.status !== 'rejected' || proposal.rejectionReason !== 'rejected_duplicate'
      || proposal.duplicateResolution != null || proposal.canonicalDuplicateAuditSessionId != null
      || proposal.canonicalDuplicateProposalId != null) return proposal;
    const state = events.find(event => event.audit_session_id === auditCase.id
      && event.proposal_id === proposal.id && event.after
      && Object.prototype.hasOwnProperty.call(event.after, 'duplicate_resolution'))?.after;
    if (state?.status !== 'rejected' || state.rejection_reason !== 'rejected_duplicate') return proposal;
    if (state.duplicate_resolution === 'needs_canonical'
      && !state.canonical_duplicate_audit_session_id && !state.canonical_duplicate_proposal_id) {
      return { ...proposal, duplicateResolution: 'needs_canonical' as const };
    }
    if (state.duplicate_resolution !== 'linked' || !state.canonical_duplicate_audit_session_id
      || !state.canonical_duplicate_proposal_id) return proposal;
    return { ...proposal, duplicateResolution: 'linked' as const,
      canonicalDuplicateAuditSessionId: state.canonical_duplicate_audit_session_id,
      canonicalDuplicateProposalId: state.canonical_duplicate_proposal_id };
  }) };
}
