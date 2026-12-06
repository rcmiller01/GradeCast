import { gradeInfo } from '../utils/gradeBands';

/** Typed access to the canonical custom properties in design-system.css. */

export type CssCustomProperty = `--${string}`;
export type CssVar = `var(${CssCustomProperty})`;

export const cssVar = <T extends CssCustomProperty>(name: T): `var(${T})` =>
  `var(${name})`;

export const colors = {
  background: cssVar('--color-bg'),
  backgroundDeep: cssVar('--color-bg-deep'),
  surface: cssVar('--color-surface'),
  surfaceElevated: cssVar('--color-surface-2'),
  border: cssVar('--color-border'),
  text: cssVar('--color-text'),
  textSecondary: cssVar('--color-text-secondary'),
  textMuted: cssVar('--color-text-muted'),
  textFaint: cssVar('--color-text-faint'),
  primary: cssVar('--accent-teal'),
  teal: cssVar('--accent-teal'),
  blue: cssVar('--accent-blue'),
  yellow: cssVar('--accent-yellow'),
  success: cssVar('--color-success'),
  warning: cssVar('--color-warning'),
  error: cssVar('--color-danger'),
  info: cssVar('--color-info'),
} as const;

/** The six Slab Night grade bands (see gradeInfo() in utils/gradeBands.ts). Ink is per band and per theme. */
const band = (n: 1 | 2 | 3 | 4 | 5 | 6) => ({
  bg: cssVar(`--band-${n}`),
  text: cssVar(`--on-band-${n}`),
  border: cssVar(`--band-${n}`),
});

export const gradeColors = {
  top: band(1),
  nearMint: band(2),
  veryFine: band(3),
  fine: band(4),
  veryGood: band(5),
  low: band(6),
} as const;

export const severityColors = {
  minor: { bg: cssVar('--color-info-light'), text: cssVar('--color-text'), border: cssVar('--accent-blue') },
  moderate: { bg: cssVar('--color-warning-light'), text: cssVar('--color-text'), border: cssVar('--accent-yellow') },
  major: { bg: cssVar('--color-warning-light'), text: cssVar('--color-text'), border: cssVar('--sev-moderate') },
  severe: { bg: cssVar('--color-error-light'), text: cssVar('--color-text'), border: cssVar('--color-danger') },
} as const;

export const typography = {
  fontFamily: { sans: cssVar('--font-body'), display: cssVar('--font-display'), mono: cssVar('--font-mono') },
  fontSize: {
    xs: cssVar('--text-xs'), sm: cssVar('--text-sm'), base: cssVar('--text-base'),
    lg: cssVar('--text-lg'), xl: cssVar('--text-xl'), '2xl': cssVar('--text-2xl'),
    '3xl': cssVar('--text-3xl'), '4xl': cssVar('--text-4xl'),
  },
  fontWeight: { normal: 400, medium: 500, semibold: 600, bold: 700 },
  lineHeight: { tight: 1.25, normal: 1.5, relaxed: 1.625 },
} as const;

export const spacing = {
  0: '0', px: '1px', 1: cssVar('--space-1'), 2: cssVar('--space-2'),
  3: cssVar('--space-3'), 4: cssVar('--space-4'), 5: cssVar('--space-5'),
  6: cssVar('--space-6'), 8: cssVar('--space-8'), 10: cssVar('--space-10'),
  12: cssVar('--space-12'), 16: cssVar('--space-16'), 20: cssVar('--space-20'),
} as const;

export const layout = {
  sidebarWidth: cssVar('--sidebar-width'),
  sidebarCollapsedWidth: cssVar('--sidebar-collapsed'),
  topBarHeight: cssVar('--topbar-height'),
  bottomNavHeight: cssVar('--bottomnav-height'),
  maxContentWidth: cssVar('--max-content-width'),
} as const;

export const breakpoints = { sm: '640px', md: '768px', lg: '1024px', xl: '1280px', '2xl': '1536px' } as const;
export const media = Object.fromEntries(
  Object.entries(breakpoints).map(([key, value]) => [key, `@media (min-width: ${value})`]),
) as Record<keyof typeof breakpoints, string>;

export const shadows = { sm: cssVar('--shadow-sm'), base: cssVar('--shadow-sm'), md: cssVar('--shadow-md'), lg: cssVar('--shadow-lg'), xl: cssVar('--shadow-xl'), none: 'none' } as const;
export const borderRadius = { none: '0', sm: cssVar('--radius-sm'), base: cssVar('--radius-sm'), md: cssVar('--radius-md'), lg: cssVar('--radius-lg'), xl: cssVar('--radius-xl'), '2xl': cssVar('--radius-2xl'), full: cssVar('--radius-full') } as const;
export const transitions = { duration: { fast: cssVar('--transition-fast'), base: cssVar('--transition-base'), slow: cssVar('--transition-slow') } } as const;
export const zIndex = { base: 0, dropdown: 100, sticky: 200, fixed: 300, modalBackdrop: 400, modal: 500, popover: 600, toast: 700, tooltip: 800 } as const;

const BAND_COLORS = [gradeColors.top, gradeColors.nearMint, gradeColors.veryFine, gradeColors.fine, gradeColors.veryGood, gradeColors.low] as const;

/** Bands come only from gradeInfo(); never re-derive thresholds here. */
export function getGradeColor(grade: number) {
  return BAND_COLORS[gradeInfo(grade).band - 1];
}

export function getSeverityColor(severity: keyof typeof severityColors) {
  return severityColors[severity];
}
