import { initDB } from './db';
import type {
  AuditCase,
  AuditEvent,
  AuditEventSyncStatus,
  AuditProposal,
  AuditProposalRecord,
  AuditSessionRecord,
  AuditSyncSummary,
  AuditSyncQueueEntry,
  AuditUndoStackRecord,
  AuditUndoStep,
  AuditWorkspace,
} from '../types/audit';
import { compareAuditEvents } from '../utils/auditEventOrdering';
import { isSlabAuditMetadata, pageColorFromQuality } from '../utils/pageColor';

function normalizedStoredPageColor(
  pageColor: AuditCase['pageColor'],
  metadata: AuditCase['metadata'],
): AuditCase['pageColor'] {
  if (pageColor && pageColor !== 'unknown') return pageColor;
  return isSlabAuditMetadata(metadata)
    ? pageColorFromQuality(metadata?.pageQuality)
    : (pageColor ?? 'unknown');
}

function toSessionRecord(auditCase: AuditCase): AuditSessionRecord {
  return {
    id: auditCase.id,
    title: auditCase.title,
    issue: auditCase.issue,
    view: auditCase.view,
    imageUrl: auditCase.imageUrl,
    referenceLabel: auditCase.referenceLabel,
    pipelineVersion: auditCase.pipelineVersion,
    sourceModels: auditCase.sourceModels,
    pageColor: normalizedStoredPageColor(auditCase.pageColor, auditCase.metadata),
    createdAt: auditCase.createdAt,
    updatedAt: auditCase.updatedAt,
    submittedCoverImageUri: auditCase.submittedCoverImageUri ?? auditCase.imageUrl,
    cleanReferenceImageUri: auditCase.cleanReferenceImageUri ?? null,
    collectionItemId: auditCase.collectionItemId ?? null,
    gcdIssueId: auditCase.gcdIssueId ?? null,
    rlGroupId: auditCase.rlGroupId ?? null,
    rlGroupIndex: auditCase.rlGroupIndex ?? null,
    rlGroupSize: auditCase.rlGroupSize ?? null,
    metadata: auditCase.metadata,
    metadataEdits: auditCase.metadataEdits,
    syncState: 'local',
  };
}

function toProposalRecord(sessionId: string, proposal: AuditProposal, proposalOrder: number): AuditProposalRecord {
  return {
    ...proposal,
    sessionId,
    proposalOrder,
  };
}

function toUndoRecord(step: AuditUndoStep): AuditUndoStackRecord {
  return {
    ...step,
    sessionId: step.cases[step.selectedCaseIndex]?.id ?? '__workspace__',
  };
}

function toQueueEntry(event: AuditEvent, existing?: AuditSyncQueueEntry): AuditSyncQueueEntry {
  return {
    id: event.client_event_id,
    event_id: event.event_id,
    client_event_id: event.client_event_id,
    client_sequence: event.client_sequence,
    audit_session_id: event.audit_session_id,
    created_at: event.created_at_client,
    retry_count: existing?.retry_count ?? 0,
    status: existing?.status ?? (event.sync_status === 'failed' || event.sync_status === 'syncing' ? event.sync_status : 'queued'),
    last_error: existing?.last_error,
    next_retry_at: existing?.next_retry_at,
  };
}

function shouldQueueEvent(event: AuditEvent): boolean {
  return event.sync_status === 'queued' || event.sync_status === 'failed' || event.sync_status === 'syncing';
}

function isPersistableAuditEvent(event: AuditEvent): boolean {
  return Boolean(
    event
      && event.event_id
      && event.client_event_id
      && event.audit_session_id
      && event.created_at_client,
  );
}

function applyEventState(proposal: AuditProposal, nextState: AuditEvent['after']): AuditProposal {
  if (!nextState) return proposal;
  return {
    ...proposal,
    bbox: nextState.bbox ?? proposal.bbox,
    polygon: Object.prototype.hasOwnProperty.call(nextState, 'polygon') ? nextState.polygon ?? undefined : proposal.polygon,
    family: nextState.family ?? proposal.family,
    severityBand: Object.prototype.hasOwnProperty.call(nextState, 'severity_band')
      ? nextState.severity_band ?? undefined
      : proposal.severityBand,
    attachmentState: Object.prototype.hasOwnProperty.call(nextState, 'attachment_state')
      ? nextState.attachment_state ?? undefined : proposal.attachmentState,
    status: nextState.status ?? proposal.status,
    vlmNotes: nextState.vlm_notes ?? proposal.vlmNotes,
    vlmReviewReasons: nextState.vlm_review_reasons ?? proposal.vlmReviewReasons,
    reviewerNote: nextState.reviewer_note ?? proposal.reviewerNote,
    rejectionReason: Object.prototype.hasOwnProperty.call(nextState, 'rejection_reason')
      ? nextState.rejection_reason ?? undefined : proposal.rejectionReason,
    duplicateResolution: Object.prototype.hasOwnProperty.call(nextState, 'duplicate_resolution')
      ? nextState.duplicate_resolution ?? undefined : proposal.duplicateResolution,
    canonicalDuplicateAuditSessionId: Object.prototype.hasOwnProperty.call(nextState, 'canonical_duplicate_audit_session_id')
      ? nextState.canonical_duplicate_audit_session_id ?? undefined : proposal.canonicalDuplicateAuditSessionId,
    canonicalDuplicateProposalId: Object.prototype.hasOwnProperty.call(nextState, 'canonical_duplicate_proposal_id')
      ? nextState.canonical_duplicate_proposal_id ?? undefined : proposal.canonicalDuplicateProposalId,
    trainingExcluded: proposal.trainingExcluded || nextState.family === 'custom',
  };
}

export function replayAuditCaseEvents(auditCase: AuditCase): AuditCase {
  const events = [...auditCase.auditLog].sort(compareAuditEvents);
  let proposals = [...auditCase.proposals];
  let pageColor = auditCase.pageColor;
  let collectionItemId = auditCase.collectionItemId ?? null;
  let updatedAt = auditCase.updatedAt;

  for (const event of events) {
    updatedAt = event.created_at_client > updatedAt ? event.created_at_client : updatedAt;

    if (event.event_type === 'page_color_changed' && event.after?.page_color) {
      pageColor = event.after.page_color;
      continue;
    }

    if (event.event_type === 'collection_saved' && event.after?.collection_item_id) {
      collectionItemId = event.after.collection_item_id;
      continue;
    }

    if (!event.proposal_id) continue;

    if (event.event_type === 'box_deleted' || event.after?.proposal_exists === false) {
      proposals = proposals.filter((proposal) => proposal.id !== event.proposal_id);
      continue;
    }

    proposals = proposals.map((proposal) =>
      proposal.id === event.proposal_id
        ? { ...applyEventState(proposal, event.after), updatedAt: event.created_at_client }
        : proposal,
    );
  }

  return {
    ...auditCase,
    pageColor,
    collectionItemId,
    updatedAt,
    proposals,
  };
}

export async function getAuditWorkspace(): Promise<AuditWorkspace | undefined> {
  const db = await initDB();
  const sessions = await db.getAll('auditSessions');
  if (sessions.length === 0) return undefined;

  const proposals = await db.getAll('auditProposals');
  const events = await db.getAll('auditEvents');
  const undoRecords = await db.getAll('auditUndoStacks');

  const cases = sessions
    .sort((a, b) => a.createdAt.localeCompare(b.createdAt))
    .map<AuditCase>((session) => {
      const sessionProposals = proposals
        .filter((proposal) => proposal.sessionId === session.id)
        .sort((a, b) => a.proposalOrder - b.proposalOrder)
        .map<AuditProposal>((proposal) => ({
          id: proposal.id,
          family: proposal.family,
          originalFamily: proposal.originalFamily,
          severityBand: proposal.severityBand,
          originalSeverityBand: proposal.originalSeverityBand,
          bbox: proposal.bbox,
          originalBbox: proposal.originalBbox,
          polygon: proposal.polygon,
          originalPolygon: proposal.originalPolygon,
          status: proposal.status,
          originalStatus: proposal.originalStatus,
          source: proposal.source,
          pressability: proposal.pressability,
          colorBreak: proposal.colorBreak,
          defectCount: proposal.defectCount,
          attachmentState: proposal.attachmentState,
          dino: proposal.dino,
          vlm: proposal.vlm,
          vlmNotes: proposal.vlmNotes,
          originalVlmNotes: proposal.originalVlmNotes,
          vlmReviewReasons: proposal.vlmReviewReasons ?? [],
          originalVlmReviewReasons: proposal.originalVlmReviewReasons ?? proposal.vlmReviewReasons ?? [],
          reviewerNote: proposal.reviewerNote,
          rejectionReason: proposal.rejectionReason,
          duplicateResolution: proposal.duplicateResolution,
          canonicalDuplicateAuditSessionId: proposal.canonicalDuplicateAuditSessionId,
          canonicalDuplicateProposalId: proposal.canonicalDuplicateProposalId,
          trainingExcluded: proposal.trainingExcluded,
          updatedAt: proposal.updatedAt,
        }));
      const auditLog = events
        .filter((event) => event.audit_session_id === session.id)
        .sort((a, b) => compareAuditEvents(b, a));
      return replayAuditCaseEvents({
        id: session.id,
        title: session.title,
        issue: session.issue,
        view: session.view,
        imageUrl: session.imageUrl,
        referenceLabel: session.referenceLabel,
        pipelineVersion: session.pipelineVersion,
        sourceModels: session.sourceModels,
        pageColor: normalizedStoredPageColor(session.pageColor, session.metadata),
        createdAt: session.createdAt,
        updatedAt: session.updatedAt,
        collectionItemId: session.collectionItemId,
        gcdIssueId: session.gcdIssueId,
        rlGroupId: session.rlGroupId,
        rlGroupIndex: session.rlGroupIndex,
        rlGroupSize: session.rlGroupSize,
        metadata: session.metadata,
        metadataEdits: session.metadataEdits,
        submittedCoverImageUri: session.submittedCoverImageUri,
        cleanReferenceImageUri: session.cleanReferenceImageUri,
        reviewerId: session.reviewerId,
        proposals: sessionProposals,
        auditLog,
      });
    });

  if (cases.length === 0) return undefined;

  const undoStack = undoRecords
    .sort((a, b) => b.createdAt.localeCompare(a.createdAt))
    .map<AuditUndoStep>((step) => ({
      id: step.id,
      label: step.label,
      cases: step.cases,
      selectedCaseIndex: step.selectedCaseIndex,
      selectedProposalId: step.selectedProposalId,
      createdAt: step.createdAt,
    }));

  return { cases, undoStack };
}

export async function saveAuditWorkspace(cases: AuditCase[], undoStack: AuditUndoStep[]): Promise<void> {
  const db = await initDB();
  const existingSessions = await db.getAll('auditSessions');
  const existingProposals = await db.getAll('auditProposals');
  const existingQueue = await db.getAll('auditSyncQueue');
  const existingEvents = await db.getAll('auditEvents');
  const queueByEventId = new Map(existingQueue.map((entry) => [entry.event_id, entry]));
  const activeSessionIds = new Set(cases.map((auditCase) => auditCase.id));
  const completedSessionIds = new Set(
    existingSessions
      .filter((session) => Boolean(session.collectionItemId))
      .map((session) => session.id),
  );

  for (const event of existingEvents) {
    if (event.event_type === 'collection_saved' && event.after?.collection_item_id) {
      completedSessionIds.add(event.audit_session_id);
    }
  }

  const retainedCompletedSessions = existingSessions.filter(
    (session) => completedSessionIds.has(session.id) && !activeSessionIds.has(session.id),
  );
  const retainedCompletedSessionIds = new Set(retainedCompletedSessions.map((session) => session.id));
  const retainedCompletedProposals = existingProposals.filter((proposal) =>
    retainedCompletedSessionIds.has(proposal.sessionId),
  );
  const retainedCompletedEvents = existingEvents.filter((event) =>
    retainedCompletedSessionIds.has(event.audit_session_id),
  );
  const events = cases.flatMap((auditCase) => auditCase.auditLog).filter(isPersistableAuditEvent);
  const activeEventIds = new Set(events.map((event) => event.event_id));
  const retainedQueuedEvents = existingEvents.filter(
    (event) => !activeEventIds.has(event.event_id) && shouldQueueEvent(event),
  );
  const eventsToStore = [
    ...new Map(
      [...retainedCompletedEvents, ...retainedQueuedEvents, ...events].map((event) => [event.event_id, event]),
    ).values(),
  ];

  await db.clear('auditSessions');
  await db.clear('auditProposals');
  await db.clear('auditEvents');
  await db.clear('auditUndoStacks');
  await db.clear('auditSyncQueue');

  for (const session of retainedCompletedSessions) {
    await db.put('auditSessions', session);
  }

  for (const proposal of retainedCompletedProposals) {
    await db.put('auditProposals', proposal);
  }

  for (const auditCase of cases) {
    await db.put('auditSessions', toSessionRecord(auditCase));
    for (const [proposalOrder, proposal] of auditCase.proposals.entries()) {
      await db.put('auditProposals', toProposalRecord(auditCase.id, proposal, proposalOrder));
    }
  }

  for (const event of eventsToStore) {
    await db.put('auditEvents', event);
    if (shouldQueueEvent(event)) {
      await db.put('auditSyncQueue', toQueueEntry(event, queueByEventId.get(event.event_id)));
    }
  }

  for (const step of undoStack) {
    await db.put('auditUndoStacks', toUndoRecord(step));
  }
}

export async function restoreAuditWorkspace(
  workspace: AuditWorkspace,
  syncQueue: AuditSyncQueueEntry[] = [],
): Promise<{ restoredCases: number; restoredQueueEntries: number }> {
  await saveAuditWorkspace(workspace.cases, workspace.undoStack);

  if (syncQueue.length === 0) {
    return { restoredCases: workspace.cases.length, restoredQueueEntries: 0 };
  }

  const db = await initDB();
  const events = await db.getAll('auditEvents');
  const eventIds = new Set(events.map((event) => event.event_id));
  await db.clear('auditSyncQueue');

  let restoredQueueEntries = 0;
  for (const entry of syncQueue) {
    if (!eventIds.has(entry.event_id) || entry.status === 'synced') {
      continue;
    }

    const status = entry.status === 'syncing' ? 'queued' : entry.status;
    await db.put('auditSyncQueue', { ...entry, status });
    await markAuditEventSyncState(entry.event_id, status);
    restoredQueueEntries += 1;
  }

  return { restoredCases: workspace.cases.length, restoredQueueEntries };
}

export async function clearAuditWorkspace(): Promise<void> {
  const db = await initDB();
  await db.clear('auditSessions');
  await db.clear('auditProposals');
  await db.clear('auditEvents');
  await db.clear('auditUndoStacks');
  await db.clear('auditSyncQueue');
}

export async function getAuditSyncQueueEntries(): Promise<AuditSyncQueueEntry[]> {
  const db = await initDB();
  const entries = await db.getAllFromIndex('auditSyncQueue', 'by-createdAt');
  return entries.sort((a, b) => {
    const timestampOrder = a.created_at.localeCompare(b.created_at);
    if (timestampOrder !== 0) return timestampOrder;
    const sequenceOrder = (a.client_sequence ?? -1) - (b.client_sequence ?? -1);
    if (sequenceOrder !== 0) return sequenceOrder;
    if (a.client_sequence === undefined || b.client_sequence === undefined) return 0;
    return a.client_event_id.localeCompare(b.client_event_id);
  });
}

export async function getRetryableAuditSyncQueueEntries(
  now = new Date(),
  includeDeferred = false,
): Promise<AuditSyncQueueEntry[]> {
  const nowIso = now.toISOString();
  const entries = await getAuditSyncQueueEntries();
  return entries.filter((entry) => {
    if (entry.status === 'synced' || entry.status === 'syncing') return false;
    if (includeDeferred) return true;
    return !entry.next_retry_at || entry.next_retry_at <= nowIso;
  });
}

export async function getAuditEvent(eventId: string): Promise<AuditEvent | undefined> {
  const db = await initDB();
  return db.get('auditEvents', eventId);
}

export async function getAuditEventEntries(): Promise<AuditEvent[]> {
  const db = await initDB();
  const events = await db.getAllFromIndex('auditEvents', 'by-createdAtClient');
  return events.sort(compareAuditEvents);
}

export async function getAuditSyncSummary(): Promise<AuditSyncSummary> {
  const entries = await getAuditSyncQueueEntries();
  const summary = { queued: 0, syncing: 0, failed: 0, synced: 0, total: entries.length };
  for (const entry of entries) {
    summary[entry.status] += 1;
  }
  return summary;
}

export async function markAuditEventSyncState(
  eventId: string,
  syncStatus: AuditEventSyncStatus,
  patch: {
    created_at_server?: string | null;
    server_event_id?: string;
  } = {},
): Promise<void> {
  const db = await initDB();
  const event = await db.get('auditEvents', eventId);
  if (!event) return;
  await db.put('auditEvents', {
    ...event,
    sync_status: syncStatus,
    created_at_server: patch.created_at_server ?? event.created_at_server,
  });
}

export async function markAuditQueueEntrySyncing(entryId: string): Promise<void> {
  const db = await initDB();
  const entry = await db.get('auditSyncQueue', entryId);
  if (!entry) return;
  await db.put('auditSyncQueue', { ...entry, status: 'syncing', last_error: undefined });
  await markAuditEventSyncState(entry.event_id, 'syncing');
}

export async function markAuditQueueEntryFailed(entryId: string, error: string, retryAt: string): Promise<void> {
  const db = await initDB();
  const entry = await db.get('auditSyncQueue', entryId);
  if (!entry) return;
  await db.put('auditSyncQueue', {
    ...entry,
    status: 'failed',
    retry_count: entry.retry_count + 1,
    last_error: error,
    next_retry_at: retryAt,
  });
  await markAuditEventSyncState(entry.event_id, 'failed');
}

export async function markAuditQueueEntrySynced(
  entryId: string,
  patch: { created_at_server?: string | null; server_event_id?: string } = {},
): Promise<void> {
  const db = await initDB();
  const entry = await db.get('auditSyncQueue', entryId);
  if (!entry) return;
  await markAuditEventSyncState(entry.event_id, 'synced', patch);
  await db.delete('auditSyncQueue', entryId);
}

export async function markAuditQueueEntryQueued(entryId: string): Promise<void> {
  const db = await initDB();
  const entry = await db.get('auditSyncQueue', entryId);
  if (!entry) return;
  await db.put('auditSyncQueue', { ...entry, status: 'queued', last_error: undefined });
  await markAuditEventSyncState(entry.event_id, 'queued');
}
