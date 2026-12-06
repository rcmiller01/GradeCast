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
