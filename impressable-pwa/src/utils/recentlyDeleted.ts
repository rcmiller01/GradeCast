/** Recently deleted: the 30-day rules, mirrored from impressable-node app/services/recently_deleted.py. */

export const RETENTION_DAYS = 30;
export const EXPIRING_SOON_DAYS = 3;
const DAY_MS = 24 * 60 * 60 * 1000;

export function expiresAt(deletedAtMs: number): number {
    return deletedAtMs + RETENTION_DAYS * DAY_MS;
}

function dayNumber(ms: number, timeZone?: string): number {
    const parts = new Intl.DateTimeFormat('en-CA', {
        timeZone, year: 'numeric', month: '2-digit', day: '2-digit',
    }).formatToParts(new Date(ms));
    const part = (type: string) => Number(parts.find(p => p.type === type)?.value);
    return Math.round(Date.UTC(part('year'), part('month') - 1, part('day')) / DAY_MS);
}

/** Calendar days from today to the expiry date (never below 0); 0 means "Expires today". */
export function daysLeft(deletedAtMs: number, nowMs: number = Date.now(), timeZone?: string): number {
    return Math.max(0, dayNumber(expiresAt(deletedAtMs), timeZone) - dayNumber(nowMs, timeZone));
}

export function isExpiringSoon(days: number): boolean {
    return days <= EXPIRING_SOON_DAYS;
}

/** Words, not colour alone: the warning colour is added on top of this text. */
export function expiryLabel(days: number): string {
    if (days <= 0) return 'Expires today';
    if (days === 1) return 'Expires tomorrow';
    if (days <= EXPIRING_SOON_DAYS) return `Expires in ${days} days`;
    return `${days} days left`;
}

export function formatDeletedDate(deletedAtMs: number, timeZone?: string): string {
    return new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric', timeZone }).format(new Date(deletedAtMs));
}

/** Where a deleted comic lives: on the grading node, or only in this browser (capture:/premium: copies). */
export type DeletedSource = 'server' | 'local';

export interface DeletedComic {
    id: string;
    source: DeletedSource;
    title: string;
    issueNumber?: string;
    publisher?: string;
    year?: number;
    grade: number | null;
    fmv: number | null;
    deletedAt: number;
}

export function isLocalOnlyId(id: string): boolean {
    return id.startsWith('capture:') || id.startsWith('premium:');
}
