import { describe, expect, it } from 'vitest';
import { getGradeColor, gradeColors } from './design-system';

describe('gradeColors', () => {
  it('has exactly the six Slab Night bands, each with a fill and its own ink', () => {
    expect(Object.keys(gradeColors)).toEqual(['top', 'nearMint', 'veryFine', 'fine', 'veryGood', 'low']);
    expect(gradeColors.top).toEqual({ bg: 'var(--band-1)', text: 'var(--on-band-1)', border: 'var(--band-1)' });
    expect(gradeColors.low.bg).toBe('var(--band-6)');
  });

  it('getGradeColor follows gradeInfo bands', () => {
    expect(getGradeColor(10)).toBe(gradeColors.top);
    expect(getGradeColor(9.0)).toBe(gradeColors.nearMint);
    expect(getGradeColor(8.0)).toBe(gradeColors.veryFine);
    expect(getGradeColor(7.5)).toBe(gradeColors.fine);
    expect(getGradeColor(4.0)).toBe(gradeColors.veryGood);
    expect(getGradeColor(3.5)).toBe(gradeColors.low);
  });
});
