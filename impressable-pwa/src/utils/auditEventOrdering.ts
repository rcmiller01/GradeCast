import type { AuditEvent } from '../types/audit';

function timestampValue(value: string): number {
  const parsed = Date.parse(value);
  return Number.isNaN(parsed) ? Number.MIN_SAFE_INTEGER : parsed;
}

export function compareAuditEvents(first: AuditEvent, second: AuditEvent): number {
  const timestampOrder = timestampValue(first.created_at_client) - timestampValue(second.created_at_client);
  if (timestampOrder !== 0) return timestampOrder;

  const firstSequence = first.client_sequence ?? -1;
  const secondSequence = second.client_sequence ?? -1;
  if (firstSequence !== secondSequence) return firstSequence - secondSequence;

  if (first.client_sequence === undefined || second.client_sequence === undefined) return 0;
  return first.client_event_id.localeCompare(second.client_event_id);
}

export function nextAuditClientSequence(auditCase: { auditLog: AuditEvent[] }): number {
  const greatestSequence = auditCase.auditLog.reduce(
    (greatest, event) => Math.max(greatest, event.client_sequence ?? 0),
    0,
  );
  return Math.max(greatestSequence, auditCase.auditLog.length) + 1;
}
