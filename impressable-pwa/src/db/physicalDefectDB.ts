import { initDB } from './db';
import type {
  PhysicalDefectGraph,
  PhysicalDefectInstance,
  PhysicalDefectLinkEventRecord,
  PhysicalDefectLinkEventResponse,
  PhysicalDefectObservation,
  PhysicalDefectSyncQueueEntry,
  PhysicalDefectSyncSummary,
} from '../types/physicalDefect';

export function physicalDefectObservationKey(auditSessionId: string, proposalId: string): string {
  return `${auditSessionId}\u0000${proposalId}`;
}

function normalizeObservation(
  physicalComicId: string,
  observation: Omit<PhysicalDefectObservation, 'physical_comic_id' | 'session_proposal_key'>
    & Partial<Pick<PhysicalDefectObservation, 'physical_comic_id' | 'session_proposal_key'>>,
): PhysicalDefectObservation {
  return {
    ...observation,
    physical_comic_id: physicalComicId,
    session_proposal_key: physicalDefectObservationKey(observation.audit_session_id, observation.proposal_id),
  };
}

function normalizeInstance(
  physicalComicId: string,
  instance: Omit<PhysicalDefectInstance, 'physical_comic_id' | 'observations'>
    & Partial<Pick<PhysicalDefectInstance, 'physical_comic_id' | 'observations'>>,
): PhysicalDefectInstance {
  return {
    ...instance,
    physical_comic_id: physicalComicId,
    observations: (instance.observations ?? []).map((observation) =>
      normalizeObservation(physicalComicId, observation),
    ),
  };
}

export async function getPhysicalDefectObservation(
  auditSessionId: string,
  proposalId: string,
): Promise<PhysicalDefectObservation | undefined> {
  const db = await initDB();
  return db.getFromIndex(
    'physicalDefectObservations',
    'by-sessionProposal',
    physicalDefectObservationKey(auditSessionId, proposalId),
  );
}

export async function getAllPhysicalDefectInstances(physicalComicId: string): Promise<PhysicalDefectInstance[]> {
  const db = await initDB();
  return db.getAllFromIndex('physicalDefectInstances', 'by-physicalComicId', physicalComicId);
}

export async function getPhysicalDefectGraph(physicalComicId: string): Promise<PhysicalDefectGraph> {
  const db = await initDB();
  const [instances, observations, events] = await Promise.all([
    db.getAllFromIndex('physicalDefectInstances', 'by-physicalComicId', physicalComicId),
    db.getAllFromIndex('physicalDefectObservations', 'by-physicalComicId', physicalComicId),
    db.getAllFromIndex('physicalDefectLinkEvents', 'by-physicalComicId', physicalComicId),
  ]);
  const assigned = new Map<string, PhysicalDefectObservation[]>();
  const needsReview: PhysicalDefectObservation[] = [];
  observations.forEach((observation) => {
    if (observation.membership_state === 'needs_review') {
      needsReview.push(observation);
    } else if (observation.physical_defect_id) {
      const members = assigned.get(observation.physical_defect_id) ?? [];
      members.push(observation);
      assigned.set(observation.physical_defect_id, members);
    }
  });

  return {
    physical_comic_id: physicalComicId,
    instances: instances
      .filter((instance) => instance.state === 'active')
      .sort((a, b) => a.display_label.localeCompare(b.display_label))
      .map((instance) => ({
        ...instance,
        observations: (assigned.get(instance.physical_defect_id) ?? [])
          .sort((a, b) => a.observation_id.localeCompare(b.observation_id)),
      })),
    needs_review: needsReview.sort((a, b) => a.observation_id.localeCompare(b.observation_id)),
    link_event_count: events.length,
  };
}

export async function savePhysicalDefectEventAndGraph(
  event: PhysicalDefectLinkEventRecord,
  instances: PhysicalDefectInstance[],
  observations: PhysicalDefectObservation[],
): Promise<void> {
  const db = await initDB();
  const tx = db.transaction(
    ['physicalDefectInstances', 'physicalDefectObservations', 'physicalDefectLinkEvents', 'physicalDefectSyncQueue'],
    'readwrite',
  );
  await tx.objectStore('physicalDefectLinkEvents').put(event);
  await tx.objectStore('physicalDefectSyncQueue').put({
    id: event.client_event_id,
    event_id: event.event_id,
    client_event_id: event.client_event_id,
    physical_comic_id: event.physical_comic_id,
    created_at: event.created_at_client,
    retry_count: 0,
    status: 'queued',
  });
  for (const instance of instances) await tx.objectStore('physicalDefectInstances').put(instance);
  for (const observation of observations) await tx.objectStore('physicalDefectObservations').put(observation);
  await tx.done;
}

export async function hydratePhysicalDefectServerGraph(
  graph: PhysicalDefectGraph,
  historicalInstances: PhysicalDefectInstance[] = [],
): Promise<boolean> {
  const db = await initDB();
  const pending = await db.getAllFromIndex(
    'physicalDefectSyncQueue',
    'by-physicalComicId',
    graph.physical_comic_id,
  );
  if (pending.some((entry) => entry.status !== 'synced')) return false;

  const tx = db.transaction(['physicalDefectInstances', 'physicalDefectObservations'], 'readwrite');
  const instanceStore = tx.objectStore('physicalDefectInstances');
  const observationStore = tx.objectStore('physicalDefectObservations');
  for (const row of await instanceStore.index('by-physicalComicId').getAll(graph.physical_comic_id)) {
    await instanceStore.delete(row.physical_defect_id);
  }
  for (const row of await observationStore.index('by-physicalComicId').getAll(graph.physical_comic_id)) {
    await observationStore.delete(row.observation_id);
  }
  for (const historical of historicalInstances) await instanceStore.put(historical);
  for (const raw of graph.instances) {
    const instance = normalizeInstance(graph.physical_comic_id, raw);
    await instanceStore.put(instance);
    for (const observation of instance.observations) await observationStore.put(observation);
  }
  for (const raw of graph.needs_review) {
    await observationStore.put(normalizeObservation(graph.physical_comic_id, raw));
  }
  await tx.done;
  return true;
}

export async function getPhysicalDefectLinkEvent(eventId: string): Promise<PhysicalDefectLinkEventRecord | undefined> {
  const db = await initDB();
  return db.get('physicalDefectLinkEvents', eventId);
}

export async function getPhysicalDefectSyncQueueEntries(): Promise<PhysicalDefectSyncQueueEntry[]> {
  const db = await initDB();
  return db.getAllFromIndex('physicalDefectSyncQueue', 'by-createdAt');
}

export async function getRetryablePhysicalDefectSyncQueueEntries(
  now = new Date(),
  force = false,
): Promise<PhysicalDefectSyncQueueEntry[]> {
  return (await getPhysicalDefectSyncQueueEntries()).filter((entry) => {
    if (entry.status !== 'queued' && entry.status !== 'failed') return false;
    return force || !entry.next_retry_at || entry.next_retry_at <= now.toISOString();
  });
}

async function updateQueueEntry(
  id: string,
  update: (entry: PhysicalDefectSyncQueueEntry) => PhysicalDefectSyncQueueEntry,
): Promise<void> {
  const db = await initDB();
  const entry = await db.get('physicalDefectSyncQueue', id);
  if (!entry) return;
  const next = update(entry);
  await db.put('physicalDefectSyncQueue', next);
  const event = await db.get('physicalDefectLinkEvents', entry.event_id);
  if (event) await db.put('physicalDefectLinkEvents', { ...event, sync_status: next.status });
}

export async function markPhysicalDefectQueueEntrySyncing(id: string): Promise<void> {
  await updateQueueEntry(id, (entry) => ({ ...entry, status: 'syncing' }));
}

export async function markPhysicalDefectQueueEntryQueued(id: string): Promise<void> {
  await updateQueueEntry(id, (entry) => ({ ...entry, status: 'queued' }));
}

export async function markPhysicalDefectQueueEntryFailed(
  id: string,
  lastError: string,
  nextRetryAt: string,
): Promise<void> {
  await updateQueueEntry(id, (entry) => ({
    ...entry,
    status: 'failed',
    retry_count: entry.retry_count + 1,
    last_error: lastError,
    next_retry_at: nextRetryAt,
  }));
}

export async function markPhysicalDefectQueueEntrySynced(
  id: string,
  response: PhysicalDefectLinkEventResponse,
): Promise<void> {
  const db = await initDB();
  const entry = await db.get('physicalDefectSyncQueue', id);
  if (!entry) return;
  const event = await db.get('physicalDefectLinkEvents', entry.event_id);
  const otherPending = (await db.getAllFromIndex(
    'physicalDefectSyncQueue',
    'by-physicalComicId',
    entry.physical_comic_id,
  )).some((candidate) => candidate.id !== id && candidate.status !== 'synced');
  const retainedSuperseded = otherPending ? [] : (await db.getAllFromIndex(
    'physicalDefectInstances',
    'by-physicalComicId',
    entry.physical_comic_id,
  )).filter((instance) => instance.state === 'superseded');

  const tx = db.transaction(
    ['physicalDefectInstances', 'physicalDefectObservations', 'physicalDefectLinkEvents', 'physicalDefectSyncQueue'],
    'readwrite',
  );
  if (event) {
    await tx.objectStore('physicalDefectLinkEvents').put({
      ...event,
      sync_status: 'synced',
      created_at_server: response.created_at_server,
      server_event_id: response.server_event_id,
    });
  }
  await tx.objectStore('physicalDefectSyncQueue').delete(id);

  if (!otherPending) {
    const instanceStore = tx.objectStore('physicalDefectInstances');
    const observationStore = tx.objectStore('physicalDefectObservations');
    for (const row of await instanceStore.index('by-physicalComicId').getAll(entry.physical_comic_id)) {
      await instanceStore.delete(row.physical_defect_id);
    }
    for (const row of await observationStore.index('by-physicalComicId').getAll(entry.physical_comic_id)) {
      await observationStore.delete(row.observation_id);
    }
    const activeIds = new Set(response.graph.instances.map((instance) => instance.physical_defect_id));
    for (const instance of retainedSuperseded) {
      if (!activeIds.has(instance.physical_defect_id)) await instanceStore.put(instance);
    }
    for (const raw of response.graph.instances) {
      const instance = normalizeInstance(entry.physical_comic_id, raw);
      await instanceStore.put(instance);
      for (const observation of instance.observations) await observationStore.put(observation);
    }
    for (const raw of response.graph.needs_review) {
      await observationStore.put(normalizeObservation(entry.physical_comic_id, raw));
    }
  }
  await tx.done;
}

export async function getPhysicalDefectSyncSummary(): Promise<PhysicalDefectSyncSummary> {
  const entries = await getPhysicalDefectSyncQueueEntries();
  return entries.reduce<PhysicalDefectSyncSummary>((summary, entry) => {
    summary[entry.status] += 1;
    summary.total += 1;
    return summary;
  }, { queued: 0, syncing: 0, failed: 0, synced: 0, total: 0 });
}

export async function clearPhysicalDefectData(): Promise<void> {
  const db = await initDB();
  const tx = db.transaction(
    ['physicalDefectInstances', 'physicalDefectObservations', 'physicalDefectLinkEvents', 'physicalDefectSyncQueue'],
    'readwrite',
  );
  await Promise.all([
    tx.objectStore('physicalDefectInstances').clear(),
    tx.objectStore('physicalDefectObservations').clear(),
    tx.objectStore('physicalDefectLinkEvents').clear(),
    tx.objectStore('physicalDefectSyncQueue').clear(),
  ]);
  await tx.done;
}
