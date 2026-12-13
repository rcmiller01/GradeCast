import type { AuditCaseMetadata, PageColor } from '../types/audit';

const PAGE_QUALITY_ALIASES: Record<string, PageColor> = {
  w: 'white',
  white: 'white',
  ow_to_w: 'off_white_to_white',
  ow_w: 'off_white_to_white',
  off_white_to_white: 'off_white_to_white',
  off_white_white: 'off_white_to_white',
  ow: 'off_white',
  off_white: 'off_white',
  cr_to_ow: 'cream_to_off_white',
  cr_ow: 'cream_to_off_white',
  cream_to_off_white: 'cream_to_off_white',
  cream_off_white: 'cream_to_off_white',
  off_white_to_cream: 'cream_to_off_white',
  off_white_cream: 'cream_to_off_white',
  cream: 'cream',
  light_tan_to_off_white: 'light_tan_to_off_white',
  light_tan_off_white: 'light_tan_to_off_white',
  light_tan: 'light_tan',
  y: 'tan',
  yellow: 'tan',
  tan: 'tan',
  brown: 'brown',
  slightly_brittle: 'slightly_brittle',
  brittle: 'brittle',
};

/** Normalize CGC label text and raw-book QA text into the audit enum. */
export function pageColorFromQuality(value: unknown): PageColor {
  if (typeof value !== 'string') return 'unknown';
  const normalized = value
    .trim()
    .toLowerCase()
    .replace(/[–—]/g, '-')
    .replace(/\bpages?\b/g, '')
    .replace(/&/g, ' and ')
    .replace(/\//g, '_to_')
    .replace(/[\s-]+/g, '_')
    .replace(/_+/g, '_')
    .replace(/^_|_$/g, '');
  return PAGE_QUALITY_ALIASES[normalized] ?? 'unknown';
}

/** Slab metadata is label-derived; raw-book page-color QA remains independent. */
export function isSlabAuditMetadata(metadata: AuditCaseMetadata | null | undefined): boolean {
  if (!metadata) return false;
  return Boolean(metadata.labelGrade?.trim() || metadata.certNo?.trim())
    || metadata.identitySource === 'label_ocr';
}

export const pageColorLabels: Record<PageColor, string> = {
  unknown: 'Unknown', white: 'White', off_white_to_white: 'Off-white to white', off_white: 'Off-white',
  cream_to_off_white: 'Cream to off-white', cream: 'Cream', light_tan_to_off_white: 'Light tan to off-white',
  light_tan: 'Light tan', tan: 'Tan', brown: 'Brown', slightly_brittle: 'Slightly brittle', brittle: 'Brittle',
};
export const pageColorOptions = Object.keys(pageColorLabels) as PageColor[];

/** A mixed legacy draft needs a single answer, even when the first photo shows a plausible one. */
export function pageChoice(cases: { pageColor: PageColor }[]): PageColor | '' {
  const known = new Set(cases.map(c => c.pageColor).filter(value => value && value !== 'unknown'));
  return known.size > 1 ? '' : [...known][0] ?? 'unknown';
}
