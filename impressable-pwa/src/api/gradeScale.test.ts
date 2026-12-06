import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('./apiClient', () => ({ API_BASE_URL: 'http://node.test' }));

import {
    getGradeScale, GRADE_SCALE_CACHE_KEY, GradeScale, parseGradeScale, refreshGradeScale, setGradeScale, subscribeGradeScale,
} from './gradeScale';

const wire = {
    version: 1,
    rungs: [
        { grade: 10, grade_str: '10.0', label: 'Gem Mint', short: 'GM' },
        { grade: 9.8, grade_str: '9.8', label: 'Near Mint/Mint', short: 'NM/M' },
        { grade: 7.5, grade_str: '7.5', label: 'Very Fine-', short: 'VF-' },
        { grade: 6, grade_str: '6.0', label: 'Fine', short: 'FN' },
        { grade: 0.5, grade_str: '0.5', label: 'Poor', short: 'PR' },
    ],
};
const respond = (body: unknown, ok = true) => vi.fn(async () => ({ ok, json: async () => body }) as Response);

beforeEach(() => { localStorage.clear(); setGradeScale(null); });
afterEach(() => vi.restoreAllMocks());

describe('GradeScale lookup', () => {
    const scale = parseGradeScale(wire)!;

    it('a served grade matches its rung exactly', () => {
        expect(scale.labelFor(9.8)).toMatchObject({ short: 'NM/M', label: 'Near Mint/Mint' });
        expect(scale.labelFor(7.5)?.short).toBe('VF-');
        expect(scale.labelFor(0.5)?.short).toBe('PR');
    });

    it('a grade between rungs takes the rung below', () => {
        expect(scale.labelFor(6.5)?.short).toBe('FN');
        // 9.6 is not a rung of this five-rung fixture; the rung below it is 7.5.
        expect(scale.labelFor(9.6)?.grade).toBe(7.5);
    });

    it('under the lowest rung, or an empty scale, gives no label', () => {
        expect(scale.labelFor(0.2)).toBeUndefined();
        expect(new GradeScale([]).labelFor(9)).toBeUndefined();
        expect(new GradeScale([]).isEmpty).toBe(true);
    });

    it('does not depend on the order the node sends the rungs in', () => {
        const shuffled = parseGradeScale({ ...wire, rungs: [...wire.rungs].reverse() })!;
        expect(shuffled.labelFor(9.8)?.short).toBe('NM/M');
    });
});

describe('parseGradeScale', () => {
    it.each([null, {}, { rungs: [] }, { rungs: [{ grade: 9.8 }] }, { rungs: [{ grade: '9.8', grade_str: '9.8', label: 'x', short: 'y' }] },
        { rungs: [{ grade: 9.8, grade_str: '9.8', label: 'x', short: '' }] }])('rejects %j', body => {
        expect(parseGradeScale(body)).toBeUndefined();
    });
});

describe('refreshGradeScale', () => {
    it('fetches the canonical route, stores the scale and caches it for offline', async () => {
        const fetchImpl = respond(wire);
        await refreshGradeScale(fetchImpl);
        expect(fetchImpl).toHaveBeenCalledWith('http://node.test/grading-pipeline/grade-scale');
        expect(getGradeScale()?.labelFor(9.8)?.short).toBe('NM/M');
        expect(JSON.parse(localStorage.getItem(GRADE_SCALE_CACHE_KEY)!)).toEqual(wire);
    });

    it('tells subscribers when the scale arrives', async () => {
        const listener = vi.fn();
        const stop = subscribeGradeScale(listener);
        await refreshGradeScale(respond(wire));
        expect(listener).toHaveBeenCalledTimes(1);
        stop();
        setGradeScale(null);
        expect(listener).toHaveBeenCalledTimes(1);
    });

    it.each([
        ['a network error', vi.fn(async () => { throw new Error('offline'); })],
        ['an HTTP error', respond({}, false)],
        ['an unusable body', respond({ rungs: [] })],
        ['invalid JSON', vi.fn(async () => ({ ok: true, json: async () => { throw new Error('bad'); } }) as unknown as Response)],
    ])('%s never throws and never clears a good scale', async (_name, fetchImpl) => {
        setGradeScale(parseGradeScale(wire)!);
        await expect(refreshGradeScale(fetchImpl)).resolves.toBeUndefined();
        expect(getGradeScale()?.labelFor(9.8)?.short).toBe('NM/M');
    });
});
