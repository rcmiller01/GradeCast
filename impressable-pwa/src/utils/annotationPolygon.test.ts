import { describe, expect, it } from 'vitest';
import { validPolygon, polygonBounds, pointInPolygon, movePolygon, fitPolygon, tracePolygon, type AnnotationPolygon } from './annotationPolygon';
const shape: AnnotationPolygon = [[100,100],[400,200],[300,400],[200,250],[100,400]];
describe('human annotation outlines', () => {
  it('preserves concavity and computes the compatibility envelope', () => {
    expect(validPolygon(shape)).toBe(true);
    expect(polygonBounds(shape)).toEqual([100,100,400,400]);
    expect(pointInPolygon(200,200,shape)).toBe(true);
    expect(pointInPolygon(200,390,shape)).toBe(false);
  });
  it.each([
    [[0,0],[100,100],[0,100],[100,0]], [[0,0],[0,0],[100,100]],
    [[0,0],[1001,100],[10,100]], [[0,0],[NaN,100],[10,100]], [[0,0],[10,10],[20,20]],
  ])('rejects unusable traces %j', (...points) => expect(validPolygon(points)).toBe(false));
  it('moves a whole shape to the image boundary without distorting it', () => {
    const moved = movePolygon(shape,900,-900);
    expect(polygonBounds(moved)).toEqual([700,0,1000,300]);
    expect(moved[2][0]-moved[1][0]).toBe(shape[2][0]-shape[1][0]);
  });
  it('fits the outline when numeric bounds change', () => {
    const fitted=fitPolygon(shape,[200,200,800,800]);
    expect(polygonBounds(fitted)).toEqual([200,200,800,800]);
    expect(validPolygon(fitted)).toBe(true);
  });
  it('closes and simplifies a traced outline, retaining its concavity', () => {
    expect(tracePolygon([...shape,shape[0]])).toEqual(shape);
    const dense: AnnotationPolygon=Array.from({length:2000},(_,i)=>[500+200*Math.cos(i*Math.PI/1000),500+200*Math.sin(i*Math.PI/1000)]);
    const simplified=tracePolygon(dense)!;
    expect(simplified.length).toBeLessThanOrEqual(128);
    expect(validPolygon(simplified)).toBe(true);
    expect(tracePolygon([[0,0],[100,100],[0,100],[100,0]])).toBeUndefined();
  });
});
