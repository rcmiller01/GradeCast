import { validMatch } from '../utils/viewMatch';
import { structuralKind, validSeverity } from '../utils/auditSeverity';
import type {
  AuditCase,
  AuditFamily,
  AuditEvent,
  AuditProposal,
} from '../types/audit';


const MODEL_ORIGIN_REASONS = new Set([
  'audit_first_pass_auto_resolve',
  'audit_first_pass_projection',
]);

const HUMAN_PROPOSAL_EVENT_TYPES = new Set<AuditEvent['event_type']>([
  'proposal_accepted',
  'proposal_rejected',
  'proposal_marked_pending',
  'proposal_marked_review',
  'bbox_moved',
  'bbox_resized',
  'bbox_reset',
  'family_changed',
  'severity_changed',
  'view_match_changed',
  'vlm_notes_edited',
  'qa_note_edited',
  'box_added',
  'box_deleted',
  'defect_reset',
]);

const DISAGREEMENT_EVENT_TYPES = new Set<AuditEvent['event_type']>([
  'proposal_rejected',
  'proposal_marked_pending',
  'proposal_marked_review',
  'bbox_moved',
  'bbox_resized',
  'bbox_reset',
  'family_changed',
  'severity_changed',
  'view_match_changed',
  'box_deleted',
  'defect_reset',
]);


export interface AuditTriageBuckets {
  needsDecision: AuditProposal[];
  spotCheck: AuditProposal[];
  autoResolvedByFamily: Map<AuditFamily, AuditProposal[]>;
}

export interface AuditSaveBlocker {
  auditCase: AuditCase;
  proposal: AuditProposal;
  reason: 'decision' | 'severity' | 'spot_check' | 'duplicate_canonical' | 'view_match';
}

export interface AuditFamilyDriftRow {
  family: AuditFamily;
  autoResolved: number;
  spotCheckConfirmed: number;
  spotCheckDisagreed: number;
  agreement: number | null;
  wilsonLower95: number | null;
  policyVersion: string | null;
  warning: boolean;
}

export interface AuditThroughput {
  humanDecisions: number;
  autoResolvedUntouched: number;
  spotChecked: number;
}


export function auditProposalEvidence(proposal: AuditProposal) {
  return proposal.vlm.evidence ?? {};
}

export function isAuditAutoResolved(proposal: AuditProposal): boolean {
  return auditProposalEvidence(proposal).audit_auto_resolved === true;
}

export function isAuditSpotCheck(proposal: AuditProposal): boolean {
  const evidence = auditProposalEvidence(proposal);
  return evidence.audit_auto_resolved === true
    && (evidence.qa_sample === true || (proposal.status === 'accepted'
      && (structuralKind(proposal.family) || proposal.family === 'spine_issue')));
}

function humanProposalEvents(proposal: AuditProposal, auditLog: AuditEvent[]): AuditEvent[] {
  return auditLog.filter((event) =>
    event.proposal_id === proposal.id
    && HUMAN_PROPOSAL_EVENT_TYPES.has(event.event_type)
    && !MODEL_ORIGIN_REASONS.has(event.reason ?? ''),
  );
}

export function proposalWasFirstPassProjected(proposal: AuditProposal, auditLog: AuditEvent[]): boolean {
  return auditLog.some((event) =>
    event.proposal_id === proposal.id
    && MODEL_ORIGIN_REASONS.has(event.reason ?? ''),
  );
}

export function proposalIsHumanVerified(
  proposal: AuditProposal,
  auditLog: AuditEvent[],
): boolean {
  return auditProposalEvidence(proposal).human_verified === true
    || humanProposalEvents(proposal, auditLog).length > 0;
}

export function markProposalHumanVerified(proposal: AuditProposal): AuditProposal {
  return {
    ...proposal,
    vlm: {
      ...proposal.vlm,
      evidence: {
        ...(proposal.vlm.evidence ?? {}),
        human_verified: true,
      },
    },
  };
}

export function partitionAuditCase(
  auditCase: AuditCase,
  reviewEverything = false,
): AuditTriageBuckets {
  const buckets: AuditTriageBuckets = {
    needsDecision: [],
    spotCheck: [],
    autoResolvedByFamily: new Map(),
  };
  for (const proposal of auditCase.proposals) {
    if (reviewEverything || !isAuditAutoResolved(proposal)) {
      buckets.needsDecision.push(proposal);
      continue;
    }
    if (isAuditSpotCheck(proposal)) {
      buckets.spotCheck.push(proposal);
      continue;
    }
    const familyRows = buckets.autoResolvedByFamily.get(proposal.family) ?? [];
    familyRows.push(proposal);
    buckets.autoResolvedByFamily.set(proposal.family, familyRows);
  }
  return buckets;
}

export function saveBlockersForAuditBook(
  bookCases: AuditCase[],
  severityRequired: (family: AuditFamily) => boolean,
  reviewEverything = false,
): AuditSaveBlocker[] {
  return bookCases.flatMap<AuditSaveBlocker>((auditCase) =>
    auditCase.proposals.flatMap<AuditSaveBlocker>((proposal) => {
    if (!validMatch(bookCases, auditCase, proposal)) return [{ auditCase, proposal, reason: 'view_match' }];
    const autoResolved = isAuditAutoResolved(proposal);
    const spotCheck = isAuditSpotCheck(proposal);
    const humanVerified = proposalIsHumanVerified(proposal, auditCase.auditLog);

    if (autoResolved && !spotCheck && !reviewEverything && !humanVerified) {
      return [];
    }
    if ((spotCheck || (autoResolved && reviewEverything)) && !humanVerified) {
      return [{ auditCase, proposal, reason: spotCheck ? 'spot_check' : 'decision' }];
    }
    if (
      !autoResolved
      && proposalWasFirstPassProjected(proposal, auditCase.auditLog)
      && !humanVerified
    ) {
      return [{ auditCase, proposal, reason: 'decision' }];
    }
    if (proposal.status !== 'accepted' && proposal.status !== 'rejected') {
      return [{ auditCase, proposal, reason: 'decision' }];
    }
    if (
      proposal.status === 'accepted'
      && (severityRequired(proposal.family) || structuralKind(proposal.family) || proposal.family === 'spine_issue')
      && !validSeverity(proposal)
    ) {
      return [{ auditCase, proposal, reason: 'severity' }];
    }
    if (
      proposal.status === 'rejected'
      && proposal.rejectionReason === 'rejected_duplicate'
      && (
        proposal.duplicateResolution !== 'linked'
        || proposal.canonicalDuplicateAuditSessionId !== auditCase.id
        || !auditCase.proposals.some((candidate) =>
          candidate.id === proposal.canonicalDuplicateProposalId
          && candidate.id !== proposal.id
          && candidate.status === 'accepted')
      )
    ) {
      return [{ auditCase, proposal, reason: 'duplicate_canonical' }];
    }
    return [];
    }),
  );
}

function proposalDisagreesWithAutoResolution(
  proposal: AuditProposal,
  auditLog: AuditEvent[],
): boolean {
  const evidence = auditProposalEvidence(proposal);
  if (proposal.status !== evidence.auto_resolve_decision) return true;
  return humanProposalEvents(proposal, auditLog)
    .some((event) => DISAGREEMENT_EVENT_TYPES.has(event.event_type));
}

export function auditFamilyDriftRows(cases: AuditCase[]): AuditFamilyDriftRow[] {
  const rows = new Map<AuditFamily, AuditFamilyDriftRow>();
  for (const auditCase of cases) {
    for (const proposal of auditCase.proposals) {
      if (!isAuditAutoResolved(proposal)) continue;
      const evidence = auditProposalEvidence(proposal);
      const row = rows.get(proposal.family) ?? {
        family: proposal.family,
        autoResolved: 0,
        spotCheckConfirmed: 0,
        spotCheckDisagreed: 0,
        agreement: evidence.auto_resolve_agreement ?? null,
        wilsonLower95: evidence.auto_resolve_wilson_lower_95 ?? null,
        policyVersion: evidence.auto_resolve_policy_version ?? null,
        warning: false,
      };
      row.autoResolved += 1;
      if (isAuditSpotCheck(proposal) && proposalIsHumanVerified(proposal, auditCase.auditLog)) {
        if (proposalDisagreesWithAutoResolution(proposal, auditCase.auditLog)) {
          row.spotCheckDisagreed += 1;
        } else {
          row.spotCheckConfirmed += 1;
        }
      }
      row.warning = row.spotCheckDisagreed >= 2;
      rows.set(proposal.family, row);
    }
  }
  return [...rows.values()].sort((left, right) => left.family.localeCompare(right.family));
}

export function auditThroughput(cases: AuditCase[]): AuditThroughput {
  let humanDecisions = 0;
  let autoResolvedUntouched = 0;
  let spotChecked = 0;
  for (const auditCase of cases) {
    for (const proposal of auditCase.proposals) {
      const verified = proposalIsHumanVerified(proposal, auditCase.auditLog);
      if (isAuditSpotCheck(proposal) && verified) {
        spotChecked += 1;
      } else if (isAuditAutoResolved(proposal) && !verified) {
        autoResolvedUntouched += 1;
      } else if (verified) {
        humanDecisions += 1;
      }
    }
  }
  return { humanDecisions, autoResolvedUntouched, spotChecked };
}
