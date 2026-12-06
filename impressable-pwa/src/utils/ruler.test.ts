import { describe, expect, it } from 'vitest';
import { COVER_HEIGHT_INCHES, pixelsPerInch, rulerLengthInches, toRulerUnits } from './ruler';

// Robert, 13 Nov 2026: a standard ruler in the audit, at most six inches, with a metric edge. Its scale comes from the
// cover outline grading found in the photo: a comic cover is about 10 1/4 in tall in every era.

const portrait = [[100, 50], [900, 50], [900, 950], [100, 950]];   // canvas units; the photo is 1800 x 2400 (aspect 0.75)

describe('the ruler scale', () => {
  it('reads inches from the cover height, in units that keep the photo square', () => {
    expect(COVER_HEIGHT_INCHES).toBe(10.25);
    expect(toRulerUnits([900, 950], 0.75)).toEqual([900, 950 / 0.75]);
    expect(pixelsPerInch(portrait, 0.75)).toBeCloseTo(1200 / 10.25, 6);
  });

  it('uses the long sides whichever way the cover lies in the photo', () => {
    const landscape = [[50, 100], [950, 100], [950, 900], [50, 900]];       // a 2400 x 1800 photo of a cover on its side
    expect(pixelsPerInch(landscape, 4 / 3)).toBeCloseTo(900 / 10.25, 6);
  });

  it('gives no scale for a missing or broken outline', () => {
    expect(pixelsPerInch(undefined, 0.75)).toBeUndefined();
    expect(pixelsPerInch([[0, 0], [1, 1], [2, 2]], 0.75)).toBeUndefined();
    expect(pixelsPerInch([[5, 5], [5, 5], [5, 5], [5, 5]], 0.75)).toBeUndefined();
  });

  it('is six inches long at most, shorter in a narrow view, and never under an inch', () => {
    expect(rulerLengthInches(2000, 100)).toBe(6);
    expect(rulerLengthInches(380, 100)).toBe(3);
    expect(rulerLengthInches(50, 100)).toBe(1);
  });
});
