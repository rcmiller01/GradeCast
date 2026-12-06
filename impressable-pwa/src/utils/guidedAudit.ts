import { VIRTUAL_CANVAS_SIZE } from '../constants/bbox';
import { isAuditAutoResolved, isAuditSpotCheck } from '../services/auditTriageService';
import type { AuditCase, AuditFamily, AuditProposal, AuditStatus, AuditView, RejectionReason, SeverityBand } from '../types/audit';

/** What the guided audit (alpha plan M2.2) asks, in what order, and when a box needs nothing more. No rendering here. */

export type Bbox = [number, number, number, number];
export interface QueueEntry { caseId: string; proposalId: string; /** The first pass was unsure of it. Fixed when the queue is built. */ doubtful: boolean }

export const VIEW_LABELS: Record<AuditView, string> = {
  front_flat: 'Front cover', back_flat: 'Back cover', front_angled: 'Front cover, angled',
  back_angled: 'Back cover, angled', centerfold: 'Centerfold',
};
const VIEW_ORDER: AuditView[] = ['front_flat', 'back_flat', 'front_angled', 'back_angled', 'centerfold'];
const STATUS_ORDER: Record<AuditStatus, number> = { needs_review: 0, pending: 1, accepted: 2, rejected: 3 };
export const BAND_NAMES = ['Trace', 'Minor', 'Moderate', 'Major', 'Severe'];
export const BY_EYE = ['stains', 'foxing', 'surface wear', 'fading', 'water damage'];
export const REASONS: { id: RejectionReason; label: string }[] = [
  { id: 'artwork', label: 'It is part of the artwork' },
  { id: 'photo_artifact', label: 'Glare, shadow or something in the photo' },
  { id: 'nothing_there', label: 'Nothing is there' },
  { id: 'rejected_duplicate', label: 'It is the same damage as another box' },
  { id: 'other', label: 'Something else' },
];
export const SMALLEST_DRAWN_BOX = 12;   // canvas units; anything smaller is a slip of the finger
export const NEW_BOX_FAMILY: AuditFamily = 'tear_chip';

/** A box the tester has to look at: everything the first pass did not settle, and its spot checks. */
export function needsTester(proposal: AuditProposal): boolean {
  return !isAuditAutoResolved(proposal) || isAuditSpotCheck(proposal);
}

/** The order the boxes are asked in. Doubtful ones first, then by photo, then top to bottom. It never reshuffles. */
export function buildQueue(cases: AuditCase[]): QueueEntry[] {
  return cases
    .flatMap(auditCase => auditCase.proposals.filter(needsTester).map(proposal => ({ auditCase, proposal })))
    .sort((a, b) =>
      STATUS_ORDER[a.proposal.status] - STATUS_ORDER[b.proposal.status]
      || VIEW_ORDER.indexOf(a.auditCase.view) - VIEW_ORDER.indexOf(b.auditCase.view)
      || a.proposal.bbox[1] - b.proposal.bbox[1] || a.proposal.bbox[0] - b.proposal.bbox[0])
    .map(({ auditCase, proposal }) => ({ caseId: auditCase.id, proposalId: proposal.id,
      doubtful: proposal.source !== 'manual' && (proposal.status === 'needs_review' || proposal.originalStatus === 'needs_review') }));
}

/** The boxes this one can be called a duplicate of: the ones the tester kept in the same photo. */
export function duplicateTargets(auditCase: AuditCase, proposal: AuditProposal): AuditProposal[] {
  return auditCase.proposals.filter(other => other.id !== proposal.id && other.status === 'accepted');
}

/** Nothing more to ask about this box. The server asks the same of a completed audit. */
export function isSettled(proposal: AuditProposal, auditCase: AuditCase): boolean {
  if (proposal.status === 'rejected') {
    if (proposal.rejectionReason === 'rejected_duplicate') {
      return proposal.duplicateResolution === 'linked' && proposal.canonicalDuplicateAuditSessionId === auditCase.id
        && duplicateTargets(auditCase, proposal).some(other => other.id === proposal.canonicalDuplicateProposalId);
    }
    return Boolean(proposal.rejectionReason) && (proposal.rejectionReason !== 'other' || proposal.reviewerNote.trim().length > 0);
  }
  if (proposal.status !== 'accepted') return false;
  return proposal.family === 'detached_cover' ? Boolean(proposal.attachmentState) : Boolean(proposal.severityBand);
}

export function whereOnCover([x1, y1, x2, y2]: Bbox): string {
  const x = (x1 + x2) / 2 / VIRTUAL_CANVAS_SIZE; const y = (y1 + y2) / 2 / VIRTUAL_CANVAS_SIZE;
  const vertical = y < 1 / 3 ? 'Top' : y > 2 / 3 ? 'Bottom' : 'Middle';
  const horizontal = x < 1 / 3 ? 'left' : x > 2 / 3 ? 'right' : 'center';
  return vertical === 'Middle' && horizontal === 'center' ? 'Center' : `${vertical} ${horizontal}`;
}

/** The band a counted kind's count gives (Robert, 13 Nov 2026: spine ticks, 1-2 Trace ... over 20 Severe). */
export function bandFromCount(count: number, bounds: number[]): SeverityBand {
  const band = bounds.findIndex(highest => count <= highest);
  return (band === -1 ? bounds.length + 1 : band + 1) as SeverityBand;
}

/** A kept box of a counted kind carries the band its count gives; anything else is left as it is. */
export function withCountedBand(proposal: AuditProposal, bounds: number[] | undefined): AuditProposal {
  if (!bounds || proposal.status !== 'accepted') return proposal;
  const band = bandFromCount(proposal.defectCount ?? 1, bounds);
  return proposal.severityBand === band ? proposal : { ...proposal, severityBand: band };
}
