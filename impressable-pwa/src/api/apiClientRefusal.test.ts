// What a page is told when the server refuses (found in alpha M2.10). A refusal that carries a code and
// a message, such as "your included books are used", was shown to the person as raw JSON.
import { describe, expect, it } from 'vitest';
import { refusalError } from './apiClient';

describe('a refusal from the server', () => {
    it('is the server\'s own sentence when it sends one', () => {
        const error = refusalError(409, 'This comic is not ready for audit yet');
        expect(error.message).toBe('This comic is not ready for audit yet');
        expect(error.status).toBe(409);
        expect(error.code).toBeUndefined();
    });

    it('is the message, not JSON, when the server sends a code with it, and keeps the code', () => {
        const detail = { code: 'hosted_books_used_up', message: 'Your included books are used. Add your own model key in Settings to keep grading.', own_key: 'absent' };
        const error = refusalError(402, detail);
        expect(error.message).toBe(detail.message);
        expect(error.message).not.toContain('{');
        expect(error.code).toBe('hosted_books_used_up');
        expect(error.detail).toEqual(detail);
    });

    it('still says something for a shape it does not know', () => {
        expect(refusalError(422, { missing_required_slots: ['back_flat'] }).message).toBe('{"missing_required_slots":["back_flat"]}');
        expect(refusalError(500, undefined).message).toBe('');          // a page's own fallback words are used
    });
});
