"""Validated human outlines in per-view 0–1000 image coordinates."""
import math


def validate_polygon(points):
    if points is None:
        return None
    if not isinstance(points, (list, tuple)) or not 3 <= len(points) <= 128:
        raise ValueError("An outline needs 3 to 128 points")
    for point in points:
        if len(point) != 2 or any(not math.isfinite(v) or not 0 <= v <= 1000 for v in point):
            raise ValueError("Outline points must be finite image coordinates from 0 to 1000")
    def cross(a, b, c):
        return (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])
    def on(a, b, c):
        return abs(cross(a, b, c)) < 1e-8 and min(a[0],b[0]) <= c[0] <= max(a[0],b[0]) and min(a[1],b[1]) <= c[1] <= max(a[1],b[1])
    def intersects(a, b, c, d):
        return (cross(a,b,c)*cross(a,b,d) < 0 and cross(c,d,a)*cross(c,d,b) < 0) or on(a,b,c) or on(a,b,d) or on(c,d,a) or on(c,d,b)
    area = 0
    for i, a in enumerate(points):
        b = points[(i+1) % len(points)]
        if math.dist(a, b) < .01:
            raise ValueError("Outline edges must have distinct endpoints")
        area += a[0]*b[1]-b[0]*a[1]
        for j in range(i+2, len(points)):
            if i == 0 and j == len(points)-1:
                continue
            if intersects(a,b,points[j],points[(j+1) % len(points)]):
                raise ValueError("Outline edges cannot cross or touch")
    if abs(area)/2 < 1:
        raise ValueError("Outline is too small")
    return points


def polygon_bounds(points):
    return [min(p[0] for p in points), min(p[1] for p in points), max(p[0] for p in points), max(p[1] for p in points)]
