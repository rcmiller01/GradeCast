import {
  getAuditEvent,
  getAuditSyncQueueEntries,
  getAuditSyncSummary,
  getRetryableAuditSyncQueueEntries,
  markAuditQueueEntryFailed,
  markAuditQueueEntryQueued,
  markAuditQueueEntrySynced,
  markAuditQueueEntrySyncing,
} from '../db/auditDB';
import type { AuditEvent, AuditSyncSummary } from '../types/audit';
import { authFetch } from '../api/apiClient';

type AuditSyncHandler = (summary: AuditSyncSummary) => void;

const SYNC_INTERVAL_MS = 15_000;
const MAX_EVENTS_PER_TICK = 25;
const DEFAULT_AUDIT_SYNC_ENDPOINT = '/audit/events';

const subscribers = new Set<AuditSyncHandler>();
let timer: number | null = null;
let running = false;
let processing = false;

function auditSyncEnabled(): boolean {
  return import.meta.env.VITE_AUDIT_SYNC_ENABLED === 'true';
}

function auditSyncEndpoint(): string {
  return import.meta.env.VITE_AUDIT_SYNC_ENDPOINT || DEFAULT_AUDIT_SYNC_ENDPOINT;
}

function retryAt(retryCount: number): string {
  const baseMs = Math.min(60_000, 2 ** Math.min(retryCount, 6) * 1000);
  return new Date(Date.now() + baseMs).toISOString();
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

async function emitSummary(): Promise<void> {
  const summary = await getAuditSyncSummary();
  subscribers.forEach((handler) => handler(summary));
}

async function postAuditEvent(event: AuditEvent): Promise<{ created_at_server?: string; server_event_id?: string }> {
  const response = await authFetch(auditSyncEndpoint(), {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'Idempotency-Key': event.client_event_id,
    },
    body: JSON.stringify(event),
  });

  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail));
  }

  return response.json().catch(() => ({}));
}

export function subscribeAuditSync(handler: AuditSyncHandler): () => void {
  subscribers.add(handler);
  void emitSummary();
  return () => {
    subscribers.delete(handler);
  };
}

export async function processAuditSyncQueue({ force = false } = {}): Promise<AuditSyncSummary> {
  if (processing) return getAuditSyncSummary();
  if (!force && (!auditSyncEnabled() || !navigator.onLine)) {
    const summary = await getAuditSyncSummary();
    subscribers.forEach((handler) => handler(summary));
    return summary;
  }

  processing = true;
  try {
    const entries = (await getRetryableAuditSyncQueueEntries(new Date(), force)).slice(0, MAX_EVENTS_PER_TICK);
    for (const entry of entries) {
      const event = await getAuditEvent(entry.event_id);
      if (!event) {
        await markAuditQueueEntryFailed(entry.id, 'Missing audit event payload', retryAt(entry.retry_count + 1));
        continue;
      }

      await markAuditQueueEntrySyncing(entry.id);
      await emitSummary();

      try {
        const result = await postAuditEvent(event);
        await markAuditQueueEntrySynced(entry.id, {
          created_at_server: result.created_at_server ?? new Date().toISOString(),
          server_event_id: result.server_event_id,
        });
      } catch (error) {
        await markAuditQueueEntryFailed(entry.id, errorMessage(error), retryAt(entry.retry_count + 1));
      }
    }
  } finally {
    processing = false;
  }

  const summary = await getAuditSyncSummary();
  subscribers.forEach((handler) => handler(summary));
  return summary;
}

export function startAuditSyncService(): void {
  if (running) return;
  running = true;

  window.addEventListener('online', handleOnline);
  timer = window.setInterval(() => {
    void processAuditSyncQueue();
  }, SYNC_INTERVAL_MS);
  void emitSummary();
  void processAuditSyncQueue();
}

export function stopAuditSyncService(): void {
  running = false;
  window.removeEventListener('online', handleOnline);
  if (timer) {
    window.clearInterval(timer);
    timer = null;
  }
}

export async function resetSyncingAuditEvents(): Promise<void> {
  const entries = await getAuditSyncQueueEntries();
  await Promise.all(entries.filter((entry) => entry.status === 'syncing').map((entry) => markAuditQueueEntryQueued(entry.id)));
  await emitSummary();
}

function handleOnline(): void {
  void processAuditSyncQueue();
}
