import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  clearPhysicalDefectData,
  getPhysicalDefectSyncQueueEntries,
  getPhysicalDefectSyncSummary,
  savePhysicalDefectEventAndGraph,
} from '../db/physicalDefectDB';
import type { PhysicalDefectLinkEventRecord } from '../types/physicalDefect';
import { processPhysicalDefectSyncQueue } from './physicalDefectSyncService';

function event(id: string, createdAt: string): PhysicalDefectLinkEventRecord {
  return {
    event_id: id,
    client_event_id: `client-${id}`,
    physical_comic_id: 'comic-sync',
    event_type: 'link_marked_review',
    actor_id: 'reviewer',
    created_at_client: createdAt,
    link_method: 'human',
    observation_definitions: [{ observation_id: `observation-${id}`, audit_session_id: 'session', proposal_id: id }],
    instance_definitions: [],
    membership_changes: [{
      observation_id: `observation-${id}`,
      before_physical_defect_id: null,
      after_physical_defect_id: null,
      after_state: 'needs_review',
    }],
    before_instance_ids: [],
    after_instance_ids: [],
    canonical_family_resolutions: {},
    sync_status: 'queued',
  };
}

function response(eventId: string) {
  return {
    server_event_id: `server-${eventId}`,
    created_at_server: '2026-09-04T12:10:00.000Z',
    idempotent: false,
    graph: { physical_comic_id: 'comic-sync', instances: [], needs_review: [], link_event_count: 1 },
  };
}

describe('physicalDefectSyncService', () => {
  beforeEach(async () => {
    vi.restoreAllMocks();
    vi.unstubAllEnvs();
    await clearPhysicalDefectData();
  });

  it('posts oldest events first with the client idempotency key', async () => {
    const newer = event('newer', '2026-09-04T12:02:00.000Z');
    const older = event('older', '2026-09-04T12:01:00.000Z');
    await savePhysicalDefectEventAndGraph(newer, [], []);
    await savePhysicalDefectEventAndGraph(older, [], []);
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      const body = JSON.parse(init?.body as string) as PhysicalDefectLinkEventRecord;
      return new Response(JSON.stringify(response(body.event_id)), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    vi.stubGlobal('fetch', fetchMock);

    const summary = await processPhysicalDefectSyncQueue({ force: true });

    const posted = fetchMock.mock.calls.map((call) => JSON.parse(call[1]?.body as string));
    expect(posted.map((body) => body.event_id)).toEqual(['older', 'newer']);
    expect(posted[0]).not.toHaveProperty('sync_status');
    expect(new Headers(fetchMock.mock.calls[0][1]?.headers).get('Idempotency-Key')).toBe('client-older');
    expect(summary).toMatchObject({ total: 0, failed: 0 });
  });

  it('retains failures with retry metadata instead of dropping audit truth', async () => {
    await savePhysicalDefectEventAndGraph(event('failed', '2026-09-04T12:01:00.000Z'), [], []);
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ detail: 'proposal not synced yet' }), {
      status: 404,
      headers: { 'Content-Type': 'application/json' },
    })));

    expect(await processPhysicalDefectSyncQueue({ force: true })).toMatchObject({ total: 1, failed: 1 });
    expect(await getPhysicalDefectSyncSummary()).toMatchObject({ total: 1, failed: 1 });
    expect((await getPhysicalDefectSyncQueueEntries())[0]).toMatchObject({
      status: 'failed', retry_count: 1, last_error: 'proposal not synced yet',
    });
  });
});
