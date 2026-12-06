export type BBox = [number, number, number, number];

function clamp(value: number, min = 0, max = 1): number {
    return Math.min(max, Math.max(min, value));
}

function normalizeOrder([x1, y1, x2, y2]: BBox): BBox {
    const minX = Math.min(x1, x2);
    const minY = Math.min(y1, y2);
    const maxX = Math.max(x1, x2);
    const maxY = Math.max(y1, y2);
    return [minX, minY, maxX, maxY];
}

function ensureDimensions(width: number, height: number): void {
    if (width <= 0 || height <= 0) {
        throw new Error('width and height must be positive');
    }
}

export function bboxToNormalized(bbox: BBox, width: number, height: number, clampValues = true): BBox {
    ensureDimensions(width, height);
    const ordered = normalizeOrder(bbox);
    const normalized: BBox = [
        ordered[0] / width,
        ordered[1] / height,
        ordered[2] / width,
        ordered[3] / height
    ];
    return clampValues ? normalized.map(v => clamp(v)) as BBox : normalized;
}

export function bboxFromNormalized(bbox: BBox, width: number, height: number, clampValues = true): BBox {
    ensureDimensions(width, height);
    const ordered = normalizeOrder(clampValues ? bbox.map(v => clamp(v)) as BBox : bbox);
    return [
        ordered[0] * width,
        ordered[1] * height,
        ordered[2] * width,
        ordered[3] * height
    ];
}

export function modelToNormalized(bbox: BBox, modelWidth: number, modelHeight: number): BBox {
    return bboxToNormalized(bbox, modelWidth, modelHeight);
}

export function normalizedToModel(bbox: BBox, modelWidth: number, modelHeight: number): BBox {
    return bboxFromNormalized(bbox, modelWidth, modelHeight);
}

export function normalizedToCanvas(bbox: BBox, canvasWidth: number, canvasHeight: number): BBox {
    return bboxFromNormalized(bbox, canvasWidth, canvasHeight);
}

export function canvasToNormalized(bbox: BBox, canvasWidth: number, canvasHeight: number): BBox {
    return bboxToNormalized(bbox, canvasWidth, canvasHeight);
}

export function snapToBounds(bbox: BBox): BBox {
    return normalizeOrder(bbox.map(value => clamp(value, 0, 1)) as BBox);
}
