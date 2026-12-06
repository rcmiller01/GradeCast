/** Image-relative points in the same 0–1000 coordinate system as audit boxes. */
export type OutlinePoint = [number, number];
export type AnnotationPolygon = OutlinePoint[];
export type AnnotationBox = [number, number, number, number];
const LIMIT = 1000;

export function polygonBounds(points: AnnotationPolygon): AnnotationBox {
  return [Math.min(...points.map(p => p[0])), Math.min(...points.map(p => p[1])),
    Math.max(...points.map(p => p[0])), Math.max(...points.map(p => p[1]))];
}

function cross(a: OutlinePoint, b: OutlinePoint, c: OutlinePoint) {
  return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
}
function onSegment(a: OutlinePoint, b: OutlinePoint, c: OutlinePoint) {
  return Math.abs(cross(a, b, c)) < 1e-8 && c[0] >= Math.min(a[0], b[0]) && c[0] <= Math.max(a[0], b[0])
    && c[1] >= Math.min(a[1], b[1]) && c[1] <= Math.max(a[1], b[1]);
}
function intersects(a: OutlinePoint, b: OutlinePoint, c: OutlinePoint, d: OutlinePoint) {
  return (cross(a, b, c) * cross(a, b, d) < 0 && cross(c, d, a) * cross(c, d, b) < 0)
    || onSegment(a, b, c) || onSegment(a, b, d) || onSegment(c, d, a) || onSegment(c, d, b);
}
export function validPolygon(value: unknown): value is AnnotationPolygon {
  if (!Array.isArray(value) || value.length < 3 || value.length > 128) return false;
  if (!value.every(p => Array.isArray(p) && p.length === 2 && p.every(n => typeof n === 'number' && Number.isFinite(n) && n >= 0 && n <= LIMIT))) return false;
  const points = value as AnnotationPolygon;
  let area = 0;
  for (let i = 0; i < points.length; i++) {
    const a = points[i], b = points[(i + 1) % points.length];
    if (Math.hypot(a[0] - b[0], a[1] - b[1]) < 0.01) return false;
    area += a[0] * b[1] - b[0] * a[1];
    for (let j = i + 2; j < points.length; j++) {
      if (i === 0 && j === points.length - 1) continue;
      if (intersects(a, b, points[j], points[(j + 1) % points.length])) return false;
    }
  }
  return Math.abs(area) / 2 >= 1;
}
export function polygonValue(value: unknown): AnnotationPolygon | undefined {
  return validPolygon(value) ? value.map(p => [...p]) : undefined;
}
export function pointInPolygon(x: number, y: number, points: AnnotationPolygon): boolean {
  let inside = false;
  for (let i = 0, j = points.length - 1; i < points.length; j = i++) {
    const a = points[i], b = points[j];
    if (onSegment(a, b, [x, y])) return true;
    if ((a[1] > y) !== (b[1] > y) && x < (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0]) inside = !inside;
  }
  return inside;
}
export function movePolygon(points: AnnotationPolygon, dx: number, dy: number): AnnotationPolygon {
  const b = polygonBounds(points);
  dx = Math.max(-b[0], Math.min(LIMIT - b[2], dx));
  dy = Math.max(-b[1], Math.min(LIMIT - b[3], dy));
  return points.map(([x, y]) => [x + dx, y + dy]);
}
export function fitPolygon(points: AnnotationPolygon, box: AnnotationBox): AnnotationPolygon {
  const old = polygonBounds(points);
  return points.map(([x, y]) => [box[0] + (x - old[0]) * (box[2] - box[0]) / (old[2] - old[0]),
    box[1] + (y - old[1]) * (box[3] - box[1]) / (old[3] - old[1])]);
}

/** Simplify a traced closed boundary without inventing a hull around crossings. */
export function tracePolygon(samples: AnnotationPolygon): AnnotationPolygon | undefined {
  const points = samples.filter((p, i) => i === 0 || Math.hypot(p[0] - samples[i - 1][0], p[1] - samples[i - 1][1]) >= 0.5);
  if (points.length > 2 && Math.hypot(points[0][0] - points[points.length - 1][0], points[0][1] - points[points.length - 1][1]) < 2) points.pop();
  function simplify(input: AnnotationPolygon, tolerance: number): AnnotationPolygon {
    if (input.length <= 2) return input;
    const a = input[0], b = input[input.length - 1];
    const length = Math.hypot(b[0] - a[0], b[1] - a[1]);
    let index = 0, max = tolerance;
    for (let i = 1; i < input.length - 1; i++) {
      const distance = length ? Math.abs(cross(a, b, input[i])) / length : Math.hypot(input[i][0] - a[0], input[i][1] - a[1]);
      if (distance > max) { max = distance; index = i; }
    }
    return index ? [...simplify(input.slice(0, index + 1), tolerance).slice(0, -1), ...simplify(input.slice(index), tolerance)] : [a, b];
  }
  let result = simplify(points, 0.75);
  for (let tolerance = 1.5; result.length > 128 && tolerance <= 12; tolerance *= 2) result = simplify(points, tolerance);
  return validPolygon(result) ? result : undefined;
}
