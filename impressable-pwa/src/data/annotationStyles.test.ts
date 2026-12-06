import { describe, expect, it } from 'vitest';
import gradingRules from '../../../impressable-node/app/config/grading_rules.json';
import { annotationStyles, getAnnotationStyleFor } from './annotationStyles';

describe('annotationStyles', () => {
    it('covers every taxonomy id from the backend config', () => {
        const taxonomyIds = new Set<string>();
        const taxonomy = (gradingRules as {
            defect_taxonomy: Record<string, { defect_types?: Array<{ id: string }> }>;
        }).defect_taxonomy;
        Object.values(taxonomy).forEach((group) => {
            (group.defect_types || []).forEach((defect) => {
                taxonomyIds.add(defect.id);
            });
        });

        // Every taxonomy ID should have a corresponding annotation style
        // (annotation styles may include additional entries beyond the taxonomy)
        const styleKeys = new Set(Object.keys(annotationStyles));
        const missing = [...taxonomyIds].filter(id => !styleKeys.has(id));
        expect(missing).toEqual([]);
    });

    it('returns a readable fallback for unknown keys', () => {
        const style = getAnnotationStyleFor('mystery_defect_type');
        expect(style.category).toBe('unknown');
        expect(style.label).toContain('mystery defect type'.replace(/_/g, ' '));
    });
});
