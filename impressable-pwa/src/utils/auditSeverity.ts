import type { AttachmentState, AuditFamily, AuditProposal, SeverityBand } from '../types/audit';
import type { AuditGuide, AuditGuideKind } from '../types/auditGuide';
import { CANONICAL_DEFECT_TYPES, normalizeDefectType } from './defectNormalization';

// A reviewer can distinguish these kinds even when the detector groups them.
const auditKinds = [...CANONICAL_DEFECT_TYPES, 'spine_roll', 'spine_split', 'edge_wear'] as const;
export function auditKind(raw: string): Exclude<AuditFamily, 'custom'> {
  const key = raw.trim().toLowerCase().replace(/ /g, '_');
  return auditKinds.find(value => value === key)
    ?? auditKinds.find(value => value === normalizeDefectType(key)) ?? 'surface_wear';
}

export const structuralStates: AttachmentState[] = [
  'one_staple', 'detached', 'detached_split', 'partial_split', 'through', 'sized_piece', 'third_of_cover',
];

// Local imports can be opened without a served guide.
const structural: Partial<Record<AuditFamily, AuditGuideKind>> = {
  detached_cover: { label: 'Detached cover', measured_by: 'state', asks_colour_break: false, states: [
    { id: 'one_staple', label: 'Off one staple' }, { id: 'detached', label: 'Fully off' },
    { id: 'detached_split', label: 'Fully off, and the spine is split through' },
  ] },
  missing_piece: { label: 'Missing piece', measured_by: 'length', asks_colour_break: false, band_state: 'sized_piece',
    descriptions: ['over 1/4 in to 1/2 in', 'over 1/2 in to 1 in', 'over 1 in to 2 in', 'over 2 in to 4 in', 'over 4 in, less than a third of one cover'],
    states: [{ id: 'third_of_cover', label: 'At least a third of this cover is missing' }] },
  spine_split: { label: 'Spine split', measured_by: 'length', asks_colour_break: false, band_state: 'partial_split',
    descriptions: ['up to 1/4 in', 'over 1/4 in to 1/2 in', 'over 1/2 in to 1 in', 'over 1 in to 2 in', 'over 2 in, still joined somewhere'],
    states: [{ id: 'through', label: 'Split end to end, cover still attached' }] },
};

export function severityGuide(family: AuditFamily, guide?: AuditGuide) {
  const fallback = structural[family];
  const entry = guide?.kinds[family];
  if (fallback?.band_state && !entry?.band_state) return fallback;
  if (family === 'spine_issue' && !entry?.count_bands) return {
    label: 'Spine damage', measured_by: 'count', asks_colour_break: true, ...entry, count_bands: [2, 5, 10, 20],
  } satisfies AuditGuideKind;
  return entry ?? fallback;
}

export function structuralKind(family: AuditFamily) {
  return Boolean(structural[family]);
}

export function validSeverity(p: AuditProposal): boolean {
  const { family, severityBand: band, attachmentState: state } = p;
  const kind = structural[family];
  const named = kind?.states?.some(s => s.id === state);
  if (family === 'detached_cover') return Boolean(named);
  if (!band) return false;
  if (family === 'spine_issue') return !state && !!p.defectCount && band === countedBand(p);
  return kind ? state === kind.band_state || (band === 5 && Boolean(named)) : !state;
}

export function retype(p: AuditProposal, family: AuditFamily): AuditProposal {
  if (p.family === family) return p;
  return { ...p, family, viewMatch: null, attachmentState: undefined, severityBand: undefined, defectCount: undefined, colorBreak: null };
}

export function sizeChoice(p: AuditProposal, band?: SeverityBand, state?: AttachmentState): AuditProposal {
  const fixed = Boolean(state);
  const cover = p.family === 'detached_cover';
  return {
    ...p, severityBand: cover ? undefined : fixed ? 5 : band,
    attachmentState: state ?? (band ? structural[p.family]?.band_state : undefined),
    defectCount: fixed ? undefined : p.defectCount,
  };
}

export function severityValue(p: AuditProposal): string {
  if (!validSeverity(p)) return '';
  return p.attachmentState && p.attachmentState !== structural[p.family]?.band_state
    ? p.attachmentState : String(p.severityBand);
}

export function structuralLabel(p: AuditProposal, guide?: AuditGuide): string | undefined {
  const entry = severityGuide(p.family, guide);
  if (!entry || !p.attachmentState || !validSeverity(p)) return undefined;
  return entry.states?.find(s => s.id === p.attachmentState)?.label
    ?? (p.severityBand ? entry.descriptions?.[p.severityBand - 1] : undefined);
}

/** The band a counted kind's count gives (Robert, 13 Nov 2026: spine ticks, 1-2 Trace ... over 20 Severe). */
export function bandFromCount(count: number, bounds: number[]): SeverityBand {
  const band = bounds.findIndex(highest => count <= highest);
  return (band === -1 ? bounds.length + 1 : band + 1) as SeverityBand;
}

export function countedBand(p: AuditProposal, bounds = severityGuide(p.family)?.count_bands) {
  return p.defectCount && bounds ? bandFromCount(p.defectCount, bounds) : undefined;
}

export function withCountedBand(p: AuditProposal, bounds = severityGuide(p.family)?.count_bands): AuditProposal {
  if (!bounds) return p;
  const band = countedBand(p, bounds);
  return p.severityBand === band ? p : { ...p, severityBand: band };
}
