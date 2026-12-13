import type { AuditCase, AuditProposal, ViewMatch } from '../types/audit';

export function viewMatchValue(value: unknown): ViewMatch | null {
  if (!value || typeof value !== 'object' || !('mode' in value)) return null;
  if (value.mode === 'distinct') return { mode: 'distinct' };
  if (value.mode === 'same' && 'flatId' in value && typeof value.flatId === 'string' && value.flatId)
    return { mode: 'same', flatId: value.flatId };
  return null;
}

export function flatChoices(cases: AuditCase[], angle: AuditCase, box: AuditProposal) {
  const target = angle.view === 'front_angled' ? 'front_flat' : angle.view === 'back_angled' ? 'back_flat' : null;
  const photo = cases.find(c => c.view === target);
  const used = new Set(angle.proposals.flatMap(p =>
    p.id !== box.id && p.status === 'accepted' && p.viewMatch?.mode === 'same' ? [p.viewMatch.flatId] : []));
  const boxes = photo?.proposals.filter(p => p.status === 'accepted' && p.family === box.family && !used.has(p.id)) ?? [];
  return { photo, boxes };
}

export function validMatch(cases: AuditCase[], angle: AuditCase, box: AuditProposal) {
  const choice = box.viewMatch;
  if (!choice || box.status !== 'accepted') return true;
  const { photo, boxes } = flatChoices(cases, angle, box);
  return !!photo && (choice.mode === 'distinct' || boxes.some(p => p.id === choice.flatId));
}
