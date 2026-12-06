import type { AnnotationPolygon } from '../utils/annotationPolygon';
import type {
  AuditCase,
  AuditEvent,
  AuditEventState,
  AuditProposal,
  AuditProposalEvidence,
  AuditStatus,
  SeverityBand,
} from '../types/audit';
import { compareAuditEvents } from '../utils/auditEventOrdering';

export type TrainingTarget =
  | 'accepted_positive'
  | 'rejected_negative'
  | 'rejected_duplicate'
  | 'duplicate_unresolved'
  | 'manual_positive'
  | 'deleted_negative'
  | 'localization_correction'
  | 'classification_correction'
  | 'explanation_feedback'
  | 'review_deferred';

export interface TrainingCandidateState {
  proposal_exists: boolean;
  bbox?: [number, number, number, number];
  polygon?: AnnotationPolygon | null;
  family?: string;
  severity_band?: SeverityBand;
  status?: AuditStatus;
  source?: string;
  confidence?: number | null;
  dino?: AuditProposal['dino'];
  vlm?: AuditProposal['vlm'];
  evidence?: AuditProposalEvidence | null;
  vlm_notes?: string;
  vlm_review_reasons?: string[];
  reviewer_note?: string;
  rejection_reason?: string;
  duplicate_resolution?: string;
  canonical_duplicate_audit_session_id?: string;
  canonical_duplicate_proposal_id?: string;
}

export interface TrainingCandidateEvent {
  event_id: string;
  client_event_id: string;
  client_sequence?: number;
  event_type: AuditEvent['event_type'];
  created_at_client: string;
  online_state: AuditEvent['online_state'];
  sync_status: AuditEvent['sync_status'];
  reason?: string;
  before: AuditEventState | null;
  after: AuditEventState | null;
}

export interface TrainingCandidate {
  candidate_id: string;
  audit_session_id: string;
  proposal_id: string;
  collection_item_id: string | null;
  gcd_issue_id: number | null;
  rl_group_id: string | null;
  rl_group_index: number | null;
  rl_group_size: number | null;
  title: string;
  issue: string;
  view: AuditCase['view'];
  page_color: AuditCase['pageColor'];
  image_uri: string;
  clean_reference_image_uri: string | null;
  pipeline_version: string;
  source_models: AuditCase['sourceModels'];
  resolution_mode: string | null;
  audit_import_run_id: string | null;
  label_source: 'human_audit_event_log';
  training_targets: TrainingTarget[];
  original: TrainingCandidateState;
  final: TrainingCandidateState;
  event_ids: string[];
  events: TrainingCandidateEvent[];
  exported_at: string;
}

export interface TrainingCandidateExport {
  schema_version: 'audit_training_candidates.v1';
  exported_at: string;
  source: 'audit_pwa_event_log';
  case_count: number;
  candidate_count: number;
  candidates: TrainingCandidate[];
}

function sortedEvents(auditCase: AuditCase): AuditEvent[] {
  return [...auditCase.auditLog].sort(compareAuditEvents);
}

function sameBbox(
  first: [number, number, number, number] | undefined,
  second: [number, number, number, number] | undefined,
): boolean {
  return Boolean(first && second && first.every((value, index) => value === second[index]));
}

function calibrationConfidence(evidence: AuditProposalEvidence | undefined): number | null {
  return evidence?.detector_confidence
    ?? evidence?.post_fusion_confidence
    ?? evidence?.pre_fusion_confidence
    ?? null;
}

function proposalState(proposal: AuditProposal): TrainingCandidateState {
  const evidence = proposal.vlm.evidence;
  return {
    proposal_exists: true,
    bbox: proposal.bbox,
    polygon: proposal.polygon ?? null,
    family: proposal.family,
    ...(proposal.severityBand ? { severity_band: proposal.severityBand } : {}),
    status: proposal.status,
    source: proposal.source,
    confidence: calibrationConfidence(evidence),
    dino: proposal.dino,
    vlm: proposal.vlm,
    evidence: evidence ?? null,
    vlm_notes: proposal.vlmNotes,
    vlm_review_reasons: proposal.vlmReviewReasons ?? [],
    reviewer_note: proposal.reviewerNote,
    rejection_reason: proposal.rejectionReason,
    duplicate_resolution: proposal.duplicateResolution,
    canonical_duplicate_audit_session_id: proposal.canonicalDuplicateAuditSessionId,
    canonical_duplicate_proposal_id: proposal.canonicalDuplicateProposalId,
  };
}

function originalProposalState(proposal: AuditProposal): TrainingCandidateState {
  const evidence = proposal.vlm.evidence;
  return {
    proposal_exists: true,
    bbox: proposal.originalBbox,
    polygon: proposal.originalPolygon ?? null,
    family: proposal.originalFamily,
    ...(proposal.originalSeverityBand ? { severity_band: proposal.originalSeverityBand } : {}),
    status: proposal.originalStatus ?? 'pending',
    source: proposal.source,
    confidence: calibrationConfidence(evidence),
    dino: proposal.dino,
    vlm: proposal.vlm,
    evidence: evidence ?? null,
    vlm_notes: proposal.originalVlmNotes,
    vlm_review_reasons: proposal.originalVlmReviewReasons ?? proposal.vlmReviewReasons ?? [],
    reviewer_note: '',
  };
}

function stateFromEvent(state: AuditEventState | null): TrainingCandidateState {
  return {
    proposal_exists: state?.proposal_exists ?? true,
    bbox: state?.bbox,
    polygon: state?.polygon,
    family: state?.family,
    severity_band: state?.severity_band ?? undefined,
    status: state?.status,
    source: undefined,
    confidence: null,
    dino: undefined,
    vlm: undefined,
    evidence: null,
    vlm_notes: state?.vlm_notes,
    vlm_review_reasons: state?.vlm_review_reasons ?? [],
    reviewer_note: state?.reviewer_note,
    rejection_reason: state?.rejection_reason ?? undefined,
    duplicate_resolution: state?.duplicate_resolution ?? undefined,
    canonical_duplicate_audit_session_id: state?.canonical_duplicate_audit_session_id ?? undefined,
    canonical_duplicate_proposal_id: state?.canonical_duplicate_proposal_id ?? undefined,
  };
}

function summarizeEvent(event: AuditEvent): TrainingCandidateEvent {
  return {
    event_id: event.event_id,
    client_event_id: event.client_event_id,
    client_sequence: event.client_sequence,
    event_type: event.event_type,
    created_at_client: event.created_at_client,
    online_state: event.online_state,
    sync_status: event.sync_status,
    reason: event.reason,
    before: event.before,
    after: event.after,
  };
}

function proposalTargets(proposal: AuditProposal, events: AuditEvent[]): TrainingTarget[] {
  const eventTypes = new Set(events.map((event) => event.event_type));
  const targets = new Set<TrainingTarget>();

  if (proposal.status === 'accepted') targets.add('accepted_positive');
  if (proposal.status === 'rejected' && proposal.rejectionReason === 'rejected_duplicate') {
    targets.add(proposal.duplicateResolution === 'linked' ? 'rejected_duplicate' : 'duplicate_unresolved');
  } else if (proposal.status === 'rejected') {
    targets.add('rejected_negative');
  }
  if (proposal.status === 'needs_review') targets.add('review_deferred');
  if (proposal.source === 'manual' || eventTypes.has('box_added')) targets.add('manual_positive');
  if (!sameBbox(proposal.bbox, proposal.originalBbox) || JSON.stringify(proposal.polygon) !== JSON.stringify(proposal.originalPolygon) || eventTypes.has('bbox_moved') || eventTypes.has('bbox_resized')) {
    targets.add('localization_correction');
  }
  if (proposal.family !== proposal.originalFamily || eventTypes.has('family_changed')) {
    targets.add('classification_correction');
  }
  if (proposal.vlmNotes !== proposal.originalVlmNotes || eventTypes.has('vlm_notes_edited') || eventTypes.has('qa_note_edited')) {
    targets.add('explanation_feedback');
  }

  return [...targets];
}

function baseCandidateFields(auditCase: AuditCase) {
  return {
    audit_session_id: auditCase.id,
    collection_item_id: auditCase.collectionItemId ?? null,
    gcd_issue_id: auditCase.gcdIssueId ?? null,
    rl_group_id: auditCase.rlGroupId ?? null,
    rl_group_index: auditCase.rlGroupIndex ?? null,
    rl_group_size: auditCase.rlGroupSize ?? null,
    title: auditCase.title,
    issue: auditCase.issue,
    view: auditCase.view,
    page_color: auditCase.pageColor,
    image_uri: auditCase.submittedCoverImageUri ?? auditCase.imageUrl,
    clean_reference_image_uri: auditCase.cleanReferenceImageUri ?? null,
    pipeline_version: auditCase.pipelineVersion,
    source_models: auditCase.sourceModels,
    resolution_mode:
      auditCase.resolutionMode
      ?? auditCase.sourceModels.detector_resolution_mode
      ?? null,
    audit_import_run_id: auditCase.sourceModels.audit_import_run_id ?? null,
    label_source: 'human_audit_event_log' as const,
  };
}

function currentProposalCandidate(
  auditCase: AuditCase,
  proposal: AuditProposal,
  events: AuditEvent[],
  exportedAt: string,
): TrainingCandidate | null {
  const targets = proposalTargets(proposal, events);
  if (proposal.family === 'custom' || proposal.originalFamily === 'custom' || proposal.trainingExcluded
    || events.some(event => event.before?.family === 'custom' || event.after?.family === 'custom')) return null;
  if (targets.length === 0) return null;

  return {
    ...baseCandidateFields(auditCase),
    candidate_id: `${auditCase.id}:${proposal.id}:current`,
    proposal_id: proposal.id,
    training_targets: targets,
    original: originalProposalState(proposal),
    final: proposalState(proposal),
    event_ids: events.map((event) => event.event_id),
    events: events.map(summarizeEvent),
    exported_at: exportedAt,
  };
}

function deletedProposalCandidates(
  auditCase: AuditCase,
  events: AuditEvent[],
  exportedAt: string,
): TrainingCandidate[] {
  return events
    .filter((event) => event.event_type === 'box_deleted' && event.reason !== 'reset_all' && event.proposal_id
      && !events.some(other => other.proposal_id === event.proposal_id && (other.before?.family === 'custom' || other.after?.family === 'custom')))
    .map((deleteEvent) => {
      const proposalEvents = events.filter((event) => event.proposal_id === deleteEvent.proposal_id);
      return {
        ...baseCandidateFields(auditCase),
        candidate_id: `${auditCase.id}:${deleteEvent.proposal_id}:deleted`,
        proposal_id: deleteEvent.proposal_id ?? 'unknown-proposal',
        training_targets: ['deleted_negative'],
        original: stateFromEvent(deleteEvent.before),
        final: { proposal_exists: false },
        event_ids: proposalEvents.map((event) => event.event_id),
        events: proposalEvents.map(summarizeEvent),
        exported_at: exportedAt,
      };
    });
}

export function buildTrainingCandidateExport(cases: AuditCase[], exportedAt = new Date().toISOString()): TrainingCandidateExport {
  const candidates = cases.flatMap((auditCase) => {
    const events = sortedEvents(auditCase);
    const proposalCandidates = auditCase.proposals
      .map((proposal) =>
        currentProposalCandidate(
          auditCase,
          proposal,
          events.filter((event) => event.proposal_id === proposal.id),
          exportedAt,
        ),
      )
      .filter((candidate): candidate is TrainingCandidate => candidate !== null);

    return [
      ...proposalCandidates,
      ...deletedProposalCandidates(auditCase, events, exportedAt),
    ];
  });

  return {
    schema_version: 'audit_training_candidates.v1',
    exported_at: exportedAt,
    source: 'audit_pwa_event_log',
    case_count: cases.length,
    candidate_count: candidates.length,
    candidates,
  };
}
