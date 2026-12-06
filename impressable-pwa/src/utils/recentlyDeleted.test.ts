import { describe, expect, it } from 'vitest';
import { daysLeft, expiresAt, expiryLabel, isExpiringSoon, isLocalOnlyId } from './recentlyDeleted';

const utc = (iso: string) => Date.parse(iso);

describe('recently deleted rules', () => {
    const deleted = utc('2026-09-09T14:00:00Z');

    it('expires exactly 30 days after the delete', () => {
        expect(expiresAt(deleted)).toBe(deleted + 30 * 24 * 3600 * 1000);
    });

    it.each([
        ['2026-09-10T09:00:00Z', 29],
        ['2026-10-08T09:00:00Z', 1],
        ['2026-10-09T01:00:00Z', 0],
        ['2026-10-09T23:00:00Z', 0],
        ['2026-10-12T09:00:00Z', 0],
    ])('on %s there are %s days left (UTC)', (now, expected) => {
        expect(daysLeft(deleted, utc(now), 'UTC')).toBe(expected);
    });

    it('counts days in the given time zone (same case as the backend test)', () => {
        const d = utc('2026-09-10T02:00:00Z'); // Sep 9, 22:00 New York
        const now = utc('2026-10-09T16:00:00Z');
        expect(daysLeft(d, now, 'America/New_York')).toBe(0);
        expect(daysLeft(d, now, 'UTC')).toBe(1);
    });

    it.each([
        [24, '24 days left', false],
        [4, '4 days left', false],
        [3, 'Expires in 3 days', true],
        [2, 'Expires in 2 days', true],
        [1, 'Expires tomorrow', true],
        [0, 'Expires today', true],
    ])('label for %s days', (days, label, soon) => {
        expect(expiryLabel(days)).toBe(label);
        expect(isExpiringSoon(days)).toBe(soon);
    });

    it('knows browser-only ids', () => {
        expect(isLocalOnlyId('capture:alice:s1')).toBe(true);
        expect(isLocalOnlyId('premium:abc')).toBe(true);
        expect(isLocalOnlyId('6695a0b7-5700-4000-8000-000000000000')).toBe(false);
    });
});
