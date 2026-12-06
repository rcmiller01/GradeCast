// Before a comic is submitted (alpha plan M2.10): whose model key it will be graded on, and, when that is
// the account's own key, what it is expected to cost. "A tester is asked for a key only after the 10
// books run out": this is where they are asked.
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { NextBookNotice } from './NextBookNotice';
import { authFetchJson } from '../api/apiClient';

vi.mock('../api/apiClient', () => ({ authFetchJson: vi.fn() }));
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'tester' } }) }));

const measured = { low_usd: 0.97, typical_usd: 1.4, high_usd: 2.18, basis: 'measured', books: 0 };
const entitlement = (more: Record<string, unknown>) => ({
    tier: 'free', tier_expires_at: null, operator: false, hosted_books: { granted: 10, used: 3, remaining: 7 },
    own_key: { state: 'absent', message: 'No key is stored.' }, next_book: { paid_by: 'gradecast', reason: null }, cost_estimate: measured, ...more,
});
const open = (answer: unknown) => {
    vi.mocked(authFetchJson).mockResolvedValue(answer as never);
    return render(<MemoryRouter><NextBookNotice /></MemoryRouter>);
};

beforeEach(() => vi.clearAllMocks());

describe('whose key the next comic is graded on', () => {
    it('says it is on GradeCast\'s key and how many are left, and asks for nothing', async () => {
        open(entitlement({}));
        const notice = await screen.findByRole('note', { name: 'How this comic is graded' });
        expect(notice).toHaveTextContent('graded on GradeCast’s key');
        expect(notice).toHaveTextContent('7 of 10');
        expect(notice.textContent).not.toMatch(/\$|your own/i);
        expect(screen.queryByRole('link', { name: /Settings/ })).toBeNull();
        expect(authFetchJson).toHaveBeenCalledWith('/account-settings/entitlement', { cache: 'no-store' });
    });

    it('says it will run on the account\'s own key, with the expected cost and where the figure comes from', async () => {
        open(entitlement({ hosted_books: { granted: 10, used: 10, remaining: 0 }, next_book: { paid_by: 'you', reason: null },
            own_key: { state: 'valid', message: 'The provider accepts this key.' } }));
        const notice = await screen.findByRole('note', { name: 'How this comic is graded' });
        expect(notice).toHaveTextContent('graded on your own model key');
        expect(notice).toHaveTextContent('about $1.40');
        expect(notice).toHaveTextContent('$0.97 to $2.18');
        expect(notice).toHaveTextContent('measured on the current models');
        expect(notice).toHaveTextContent('you pay OpenRouter');
    });

    it('uses the account\'s own past books for the figure once there are enough', async () => {
        open(entitlement({ hosted_books: { granted: 10, used: 10, remaining: 0 }, next_book: { paid_by: 'you', reason: null },
            cost_estimate: { low_usd: 0.3, typical_usd: 0.45, high_usd: 0.9, basis: 'your_books', books: 4 } }));
        const notice = await screen.findByRole('note', { name: 'How this comic is graded' });
        expect(notice).toHaveTextContent('about $0.45');
        expect(notice).toHaveTextContent('the average of your last 4 comics');
    });

    // Robert, 12 Nov (end of M2): the figure is a running average of the account's own comics from the first one.
    it('says the figure is the account\'s own, from its first comic on its own key', async () => {
        open(entitlement({ hosted_books: { granted: 10, used: 10, remaining: 0 }, next_book: { paid_by: 'you', reason: null },
            cost_estimate: { low_usd: 0.62, typical_usd: 0.62, high_usd: 0.62, basis: 'your_books', books: 1 } }));
        const notice = await screen.findByRole('note', { name: 'How this comic is graded' });
        expect(notice).toHaveTextContent('about $0.62');
        expect(notice).toHaveTextContent('what your first comic on your own key cost');
        expect(notice.textContent).not.toMatch(/last 1 comics|usually/);
    });

    it('asks for a key only when the included books are used and none is stored', async () => {
        open(entitlement({ hosted_books: { granted: 10, used: 10, remaining: 0 }, next_book: { paid_by: 'nobody', reason: 'own_key_absent' } }));
        const prompt = await screen.findByRole('alert');
        expect(prompt).toHaveTextContent('Your 10 included comics are used');
        expect(prompt).toHaveTextContent('Add your own model key');
        expect(screen.getByRole('link', { name: 'Add a key in Settings' })).toHaveAttribute('href', '/settings');
        expect(prompt).toHaveTextContent('about $1.40');                    // what it will cost, before they set anything up
    });

    it('says what is wrong with a stored key that cannot be used, in the key\'s own words', async () => {
        open(entitlement({ hosted_books: { granted: 10, used: 10, remaining: 0 }, next_book: { paid_by: 'nobody', reason: 'own_key_no_credit' },
            own_key: { state: 'no_credit', message: 'This key\'s account has no credit left.' } }));
        const prompt = await screen.findByRole('alert');
        expect(prompt).toHaveTextContent('This key\'s account has no credit left.');
        expect(screen.getByRole('link', { name: 'Check the key in Settings' })).toHaveAttribute('href', '/settings');
    });

    it('shows nothing for an operator, and nothing when the answer could not be loaded', async () => {
        const first = open({ tier: 'pro_plus', tier_expires_at: null, operator: true, hosted_books: null, next_book: { paid_by: 'gradecast', reason: null } });
        await Promise.resolve(); await Promise.resolve();
        expect(first.container).toBeEmptyDOMElement();
        first.unmount();
        vi.mocked(authFetchJson).mockRejectedValue(new Error('Failed to fetch'));
        const second = render(<MemoryRouter><NextBookNotice /></MemoryRouter>);
        await Promise.resolve(); await Promise.resolve();
        expect(second.container).toBeEmptyDOMElement();                      // the submit itself will say if it is refused
    });
});
