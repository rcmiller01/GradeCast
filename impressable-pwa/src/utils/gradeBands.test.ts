import { describe, expect, it } from 'vitest';
import { gradeInfo } from './gradeBands';

describe('gradeInfo', () => {
  it.each([
    [10, 1, 'Top'],
    [9.8, 1, 'Top'],
    [9.6, 2, 'Near Mint'],
    [9.0, 2, 'Near Mint'],
    [8.5, 3, 'Very Fine'],
    [8.0, 3, 'Very Fine'],
    [7.5, 4, 'Fine'],
    [6.0, 4, 'Fine'],
    [5.5, 5, 'Very Good'],
    [4.0, 5, 'Very Good'],
    [3.5, 6, 'Low'],
    [0.5, 6, 'Low'],
  ])('grade %s is band %s (%s)', (grade, band, label) => {
    expect(gradeInfo(grade)).toEqual({ band, label });
  });
});
