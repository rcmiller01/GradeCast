import { describe, it, expect } from 'vitest';
import { calculateDynamicGrade } from './gradeCalc';
import { Defect } from '../types/nodeTypes';

describe('calculateDynamicGrade', () => {
    const mockDefect = (type: string, severity: string): Defect => ({
        id: '1',
        type,
        severity,
        confidence: 0.9,
        bbox: [0, 0, 0.1, 0.1],
        label: type,
        source: 'manual'
    });

    it('returns 10.0 for no defects', () => {
        expect(calculateDynamicGrade([])).toBe('10.0');
    });

    it('returns 10.0 for defects with "no_defect" severity', () => {
        const defects = [mockDefect('scratch', 'no_defect')];
        expect(calculateDynamicGrade(defects)).toBe('10.0');
    });

    it('deducts points for minor defects', () => {
        // minor = 0.1 deduction. 10.0 - 0.1 = 9.9
        const defects = [mockDefect('scratch', 'minor')];
        expect(calculateDynamicGrade(defects)).toBe('9.9');
    });

    it('deducts points for multiple defects', () => {
        // minor (0.1) + moderate (0.2) = 0.3. 10.0 - 0.3 = 9.7 -> snaps to 9.6
        const defects = [
            mockDefect('scratch', 'minor'),
            mockDefect('crease', 'moderate')
        ];
        // 9.7 is not a standard grade. Standard grades: ... 9.6, 9.8, 9.9, 10.0
        // Logic says "Highest grade <= raw".
        // 9.7 <= 9.6 + eps? No. 9.6 <= 9.7? Yes. So 9.6.
        expect(calculateDynamicGrade(defects)).toBe('9.6');
    });

    it('handles critical defects', () => {
        // critical = 1.5. 10.0 - 1.5 = 8.5
        const defects = [mockDefect('tear', 'critical')];
        expect(calculateDynamicGrade(defects)).toBe('8.5');
    });

    it('caps "Missing Page" with heavy deduction', () => {
        // missing page -> max(deduction, 4.0).
        // 10.0 - 4.0 = 6.0
        const defects = [mockDefect('missing page', 'critical')];
        expect(calculateDynamicGrade(defects)).toBe('6.0');
    });

    it('floors at 0.5', () => {
        const defects = Array(20).fill(mockDefect('tear', 'critical')); // 30 points off
        expect(calculateDynamicGrade(defects)).toBe('0.5');
    });

    it('snaps correctly to standard grades', () => {
        // 9.5 -> 9.4
        // 10.0 - 0.5 (major) = 9.5. Nearest below is 9.4.
        const defects = [mockDefect('crease', 'major')];
        expect(calculateDynamicGrade(defects)).toBe('9.4');
    });
});
