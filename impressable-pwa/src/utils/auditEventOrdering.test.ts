import { describe, expect, it } from 'vitest';

import type { AuditEvent } from '../types/audit';
import { compareAuditEvents, nextAuditClientSequence } from './auditEventOrdering';


function event(id: string, sequence?: number): AuditEvent {
  return {
    event_id: id,
    client_event_id: `client-${id}`,
    ...(sequence === undefined ? {} : { client_sequence: sequence }),
    audit_session_id: 'session-1',
    collection_item_id: null,
    gcd_issue_id: null,
    view: 'front_flat',
    proposal_id: 'proposal-1',
    event_type: 'proposal_accepted',
    created_at_client: '2026-07-17T12:00:00.123Z',
    created_at_server: null,
    reviewer_id: 'reviewer-1',
    online_state: 'offline',
    source_models: {
      detector: 'test',
      dino: 'none',
      vlm: 'test',
      policy_version: 'test-v1',
    },
    before: null,
    after: { status: 'accepted' },
    page_color: 'unknown',
    display: { action: 'accepted', details: 'accepted' },
    sync_status: 'queued',
  };
}


describe('audit event ordering', () => {
  it('uses client sequence before event ID for equal timestamps', () => {
    const events = [event('lexically-first', 2), event('lexically-last', 1)];

    expect(events.sort(compareAuditEvents).map((row) => row.client_sequence)).toEqual([1, 2]);
  });

  it('continues after imported legacy events without sequences', () => {
    expect(nextAuditClientSequence({ auditLog: [event('legacy-1'), event('legacy-2')] })).toBe(3);
    expect(nextAuditClientSequence({ auditLog: [event('sequenced', 8)] })).toBe(9);
  });
});
