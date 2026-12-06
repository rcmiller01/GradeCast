/** The one grade-band function (Slab Night, DESIGN.md "Grade bands"). Never compute bands elsewhere. */

export type GradeBand = 1 | 2 | 3 | 4 | 5 | 6;

export interface GradeInfo {
  band: GradeBand;
  label: string;
}

const BANDS: ReadonlyArray<{ min: number; band: GradeBand; label: string }> = [
  { min: 9.8, band: 1, label: 'Top' },
  { min: 9.0, band: 2, label: 'Near Mint' },
  { min: 8.0, band: 3, label: 'Very Fine' },
  { min: 6.0, band: 4, label: 'Fine' },
  { min: 4.0, band: 5, label: 'Very Good' },
  { min: -Infinity, band: 6, label: 'Low' },
];

export function gradeInfo(grade: number): GradeInfo {
  const hit = BANDS.find((entry) => grade >= entry.min) ?? BANDS[BANDS.length - 1];
  return { band: hit.band, label: hit.label };
}
