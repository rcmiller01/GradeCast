/**
 * The audit ruler's scale (Robert, 13 Nov 2026: a standard ruler, at most six inches, with a metric edge).
 *
 * Audit coordinates run 0..VIRTUAL_CANVAS_SIZE on both axes whatever the photo's shape, so x and y units differ in
 * size. Ruler units are canvas x units on both axes (y divided by the photo's width/height aspect), which keeps
 * the photo square. The scale comes from the cover outline grading found in the photo: a comic cover is about
 * 10 1/4 in tall in every era, so its long sides give pixels per inch with nothing for the tester to enter.
 */

export const COVER_HEIGHT_INCHES = 10.25;
export const MAX_RULER_INCHES = 6;
export const MM_PER_INCH = 25.4;

export type Point = [number, number];

/** A canvas point in ruler units. `aspect` is the photo's width / height. */
export function toRulerUnits([x, y]: readonly number[], aspect: number): Point {
  return [x, y / aspect];
}

const distance = (a: Point, b: Point) => Math.hypot(a[0] - b[0], a[1] - b[1]);

/** Ruler units per inch for this photo, or undefined without a usable four-corner outline. */
export function pixelsPerInch(outline: readonly (readonly number[])[] | undefined, aspect: number): number | undefined {
  if (!outline || outline.length !== 4 || !(aspect > 0)) return undefined;
  const p = outline.map(point => toRulerUnits(point, aspect));
  const sides = [distance(p[0], p[1]), distance(p[1], p[2]), distance(p[2], p[3]), distance(p[3], p[0])];
  // Opposite sides pair up; the longer pair is the cover's height, whichever way the cover lies in the photo.
  const height = Math.max((sides[0] + sides[2]) / 2, (sides[1] + sides[3]) / 2);
  if (!Number.isFinite(height) || height <= 0) return undefined;
  return height / COVER_HEIGHT_INCHES;
}

/** Whole inches that fit in nine tenths of the view's width: six at most, never under one. */
export function rulerLengthInches(viewWidthUnits: number, unitsPerInch: number): number {
  return Math.max(1, Math.min(MAX_RULER_INCHES, Math.floor((viewWidthUnits * 0.9) / unitsPerInch)));
}
