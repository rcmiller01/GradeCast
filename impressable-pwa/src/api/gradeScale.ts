/**
 * The served grade scale: GET /grading-pipeline/grade-scale (impressable-node app/core/grade_scale.py).
 *
 * The node owns the ladder, each rung's full name and its short code (GM, NM/M, VF-, ...). The PWA used to
 * carry its own copies of those tables; it now reads the served scale and prints the number alone until it has
 * it. The scale is best-effort display data: a failed fetch never blocks anything and never clears a good copy.
 */
import { useSyncExternalStore } from 'react';
import { API_BASE_URL } from './apiClient';

export interface GradeRung {
    grade: number;
    gradeStr: string;
    /** Full name, e.g. "Near Mint/Mint". */
    label: string;
    /** Short code printed beside the number, e.g. "NM/M". */
    short: string;
}

interface WireRung { grade: unknown; grade_str: unknown; label: unknown; short: unknown }
interface WireScale { version?: unknown; rungs?: unknown }

export const GRADE_SCALE_CACHE_KEY = 'cg.gradeScale.v1';
const EPSILON = 1e-9;

export class GradeScale {
    private readonly ordered: GradeRung[];

    constructor(rungs: GradeRung[]) {
        this.ordered = [...rungs].sort((a, b) => b.grade - a.grade);
    }

    get isEmpty(): boolean { return this.ordered.length === 0; }

    /**
     * The highest rung at or below [grade]. The node only produces grades on its ladder, so a served grade is an
     * exact match; a hand-adjusted grade between rungs takes the rung below. Undefined when the grade is under the
     * lowest rung or the scale is empty.
     */
    labelFor(grade: number): GradeRung | undefined {
        return this.ordered.find(rung => grade >= rung.grade - EPSILON);
    }
}

/** Validates a wire response. Returns undefined for anything that is not a usable scale. */
export function parseGradeScale(body: unknown): GradeScale | undefined {
    const rungs = (body as WireScale | null)?.rungs;
    if (!Array.isArray(rungs) || rungs.length === 0) return undefined;
    const parsed: GradeRung[] = [];
    for (const raw of rungs as WireRung[]) {
        if (typeof raw?.grade !== 'number' || typeof raw.grade_str !== 'string'
            || typeof raw.label !== 'string' || typeof raw.short !== 'string' || !raw.short) return undefined;
        parsed.push({ grade: raw.grade, gradeStr: raw.grade_str, label: raw.label, short: raw.short });
    }
    return new GradeScale(parsed);
}

function readCache(): GradeScale | null {
    try {
        const text = globalThis.localStorage?.getItem(GRADE_SCALE_CACHE_KEY);
        return text ? (parseGradeScale(JSON.parse(text)) ?? null) : null;
    } catch {
        return null;
    }
}

function writeCache(body: unknown): void {
    try { globalThis.localStorage?.setItem(GRADE_SCALE_CACHE_KEY, JSON.stringify(body)); } catch { /* storage blocked: fine */ }
}

let current: GradeScale | null = readCache();
const listeners = new Set<() => void>();

export function getGradeScale(): GradeScale | null { return current; }

export function subscribeGradeScale(listener: () => void): () => void {
    listeners.add(listener);
    return () => { listeners.delete(listener); };
}

/** Replaces the scale in use (after a fetch; tests use it to set or clear it). */
export function setGradeScale(scale: GradeScale | null): void {
    current = scale;
    listeners.forEach(listener => listener());
}

/** Fetches the scale once. Never throws; a failure or an unusable response keeps what is already known. */
export async function refreshGradeScale(fetchImpl: typeof fetch = fetch): Promise<void> {
    try {
        const response = await fetchImpl(`${API_BASE_URL}/grading-pipeline/grade-scale`);
        if (!response.ok) return;
        const body: unknown = await response.json();
        const scale = parseGradeScale(body);
        if (!scale) return;
        writeCache(body);
        setGradeScale(scale);
    } catch {
        // offline or the node is down: the cached or previous scale stays
    }
}

/** The served scale, or null until it has been fetched or read from the cache. */
export function useGradeScale(): GradeScale | null {
    return useSyncExternalStore(subscribeGradeScale, getGradeScale, getGradeScale);
}
