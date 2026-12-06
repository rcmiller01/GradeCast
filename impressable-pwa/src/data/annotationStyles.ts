import rawStyles from './annotation_styles.json';

export interface AnnotationStyle {
    label: string;
    category: string;
    stroke: string;
    fill: string;
}

export type AnnotationStylesMap = Record<string, AnnotationStyle | string>;

const FALLBACK_COLOR = '#f56565';
const FALLBACK_FILL = 'rgba(245,101,101,0.25)';

const annotationStyles = rawStyles as unknown as AnnotationStylesMap;

export function getAnnotationStyleFor(defectType: string): AnnotationStyle {
    const normalizedKey = defectType?.trim();
    if (normalizedKey && annotationStyles[normalizedKey]) {
        const entry = annotationStyles[normalizedKey];
        // Handle legacy/simple format where value is just a color string
        if (typeof entry === 'string') {
            return {
                label: normalizedKey.replace(/_/g, ' '),
                category: 'defect', // specific category info lost in simple format
                stroke: entry,
                fill: entry.replace(')', ', 0.2)').replace('rgb', 'rgba').startsWith('#') ? hexToRgba(entry, 0.2) : entry,
            };
        }
        return entry;
    }
    return {
        label: normalizedKey?.replace(/_/g, ' ') || 'Unknown defect',
        category: 'unknown',
        stroke: FALLBACK_COLOR,
        fill: FALLBACK_FILL,
    };
}

function hexToRgba(hex: string, alpha: number) {
    const r = parseInt(hex.slice(1, 3), 16);
    const g = parseInt(hex.slice(3, 5), 16);
    const b = parseInt(hex.slice(5, 7), 16);
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

export { annotationStyles };
