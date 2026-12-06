import { authFetch } from '../api/apiClient';
import {
  getPhysicalDefectLinkEvent,
  getPhysicalDefectSyncQueueEntries,
  getPhysicalDefectSyncSummary,
  getRetryablePhysicalDefectSyncQueueEntries,
  markPhysicalDefectQueueEntryFailed,
  markPhysicalDefectQueueEntryQueued,
  markPhysicalDefectQueueEntrySynced,
  markPhysicalDefectQueueEntrySyncing,
  hydratePhysicalDefectServerGraph,
} from '../db/physicalDefectDB';
import type {
  PhysicalDefectGraph,
  PhysicalDefectInstance,
  PhysicalDefectLinkEventCreate,
  PhysicalDefectLinkEventResponse,
  PhysicalDefectSyncSummary,
} from '../types/physicalDefect';

type PhysicalDefectSyncHandler = (summary: PhysicalDefectSyncSummary) => void;

const SYNC_INTERVAL_MS = 15_000;
const MAX_EVENTS_PER_TICK = 25;
const DEFAULT_ENDPOINT = '/audit/physical-defects/events';
const DEFAULT_GRAPH_ENDPOINT = '/audit/physical-defects/comics';
const subscribers = new Set<PhysicalDefectSyncHandler>();
let timer: number | null = null;
let running = false;
let processing = false;

function syncEnabled(): boolean {
  return import.meta.env.VITE_AUDIT_SYNC_ENABLED === 'true';
}

function endpoint(): string {
  return import.meta.env.VITE_PHYSICAL_DEFECT_SYNC_ENDPOINT || DEFAULT_ENDPOINT;
}

function graphEndpoint(physicalComicId: string): string {
  const root = import.meta.env.VITE_PHYSICAL_DEFECT_GRAPH_ENDPOINT || DEFAULT_GRAPH_ENDPOINT;
  return `${root}/${encodeURIComponent(physicalComicId)}`;
}

function retryAt(retryCount: number): string {
  const delay = Math.min(60_000, 2 ** Math.min(retryCount, 6) * 1000);
  return new Date(Date.now() + delay).toISOString();
}

async function emitSummary(): Promise<void> {
  const summary = await getPhysicalDefectSyncSummary();
  subscribers.forEach((handler) => handler(summary));
}

function requestBody(event: PhysicalDefectLinkEventCreate): PhysicalDefectLinkEventCreate {
  const {
    event_id, client_event_id, physical_comic_id, event_type, actor_id, created_at_client,
    link_method, reason, observation_definitions, instance_definitions, membership_changes,
    before_instance_ids, after_instance_ids, canonical_family_resolutions, policy_version,
    model_version, activation_threshold, link_confidence,
  } = event;
  return {
    event_id, client_event_id, physical_comic_id, event_type, actor_id, created_at_client,
    link_method, ...(reason ? { reason } : {}), observation_definitions, instance_definitions,
    membership_changes, before_instance_ids, after_instance_ids, canonical_family_resolutions,
    ...(policy_version ? { policy_version } : {}), ...(model_version ? { model_version } : {}),
    ...(activation_threshold !== undefined ? { activation_threshold } : {}),
    ...(link_confidence !== undefined ? { link_confidence } : {}),
  };
}

async function postEvent(event: PhysicalDefectLinkEventCreate): Promise<PhysicalDefectLinkEventResponse> {
  const response = await authFetch(endpoint(), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'Idempotency-Key': event.client_event_id },
    body: JSON.stringify(requestBody(event)),
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail));
  }
  return response.json();
}

interface ServerEventHistory {
  events?: Array<{ request_payload?: { instance_definitions?: Array<{
    physical_defect_id: string;
    display_label: string;
    canonical_family: string;
  }> } }>;
}

export async function refreshPhysicalDefectGraph(physicalComicId: string): Promise<PhysicalDefectGraph | null> {
  if (!syncEnabled() || !navigator.onLine) return null;
  const [graphResponse, historyResponse] = await Promise.all([
    authFetch(graphEndpoint(physicalComicId)),
    authFetch(`${graphEndpoint(physicalComicId)}/events`),
  ]);
  if (!graphResponse.ok) {
    if (graphResponse.status === 404) return null;
    throw new Error(`Physical-defect graph refresh failed (${graphResponse.status})`);
  }
  const graph = await graphResponse.json() as PhysicalDefectGraph;
  const activeIds = new Set(graph.instances.map((instance) => instance.physical_defect_id));
  const history = historyResponse.ok ? await historyResponse.json() as ServerEventHistory : {};
  const historical = new Map<string, PhysicalDefectInstance>();
  history.events?.forEach((record) => record.request_payload?.instance_definitions?.forEach((definition) => {
    if (activeIds.has(definition.physical_defect_id) || historical.has(definition.physical_defect_id)) return;
    historical.set(definition.physical_defect_id, {
      ...definition,
      physical_comic_id: physicalComicId,
      state: 'superseded',
      link_status: 'singleton',
      book_severity: null,
      severity_basis_observation_id: null,
      severity_evidence_view_slots: [],
      observations: [],
    });
  }));
  await hydratePhysicalDefectServerGraph(graph, [...historical.values()]);
  return graph;
}

export function subscribePhysicalDefectSync(handler: PhysicalDefectSyncHandler): () => void {
  subscribers.add(handler);
  void emitSummary();
  return () => subscribers.delete(handler);
}

export async function processPhysicalDefectSyncQueue({ force = false } = {}): Promise<PhysicalDefectSyncSummary> {
  if (processing) return getPhysicalDefectSyncSummary();
  if (!force && (!syncEnabled() || !navigator.onLine)) return getPhysicalDefectSyncSummary();
  processing = true;
  try {
    const entries = (await getRetryablePhysicalDefectSyncQueueEntries(new Date(), force)).slice(0, MAX_EVENTS_PER_TICK);
    for (const entry of entries) {
      const event = await getPhysicalDefectLinkEvent(entry.event_id);
      if (!event) {
        await markPhysicalDefectQueueEntryFailed(entry.id, 'Missing physical-defect event payload', retryAt(entry.retry_count + 1));
        continue;
      }
      await markPhysicalDefectQueueEntrySyncing(entry.id);
      await emitSummary();
      try {
        await markPhysicalDefectQueueEntrySynced(entry.id, await postEvent(event));
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        await markPhysicalDefectQueueEntryFailed(entry.id, message, retryAt(entry.retry_count + 1));
      }
    }
  } finally {
    processing = false;
  }
  const summary = await getPhysicalDefectSyncSummary();
  subscribers.forEach((handler) => handler(summary));
  return summary;
}

function handleOnline(): void { void processPhysicalDefectSyncQueue(); }

export function startPhysicalDefectSyncService(): void {
  if (running) return;
  running = true;
  window.addEventListener('online', handleOnline);
  timer = window.setInterval(() => void processPhysicalDefectSyncQueue(), SYNC_INTERVAL_MS);
  void emitSummary();
  void resetSyncingPhysicalDefectEvents().then(() => processPhysicalDefectSyncQueue());
}

export function stopPhysicalDefectSyncService(): void {
  running = false;
  window.removeEventListener('online', handleOnline);
  if (timer !== null) window.clearInterval(timer);
  timer = null;
}

export async function resetSyncingPhysicalDefectEvents(): Promise<void> {
  const entries = await getPhysicalDefectSyncQueueEntries();
  await Promise.all(entries.filter((entry) => entry.status === 'syncing').map((entry) =>
    markPhysicalDefectQueueEntryQueued(entry.id),
  ));
  await emitSummary();
}
