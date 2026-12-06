// "Books left on your key" (alpha plan M2.9). An account gets a number of books graded on the app's
// own model key, counted when a result is delivered. The server has told accounts this since M1.2
// (GET /account-settings/entitlement); no page showed it.
import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { BooksLeftCard } from './BooksLeftCard';
import { authFetchJson } from '../../api/apiClient';

vi.mock('../../api/apiClient', () => ({ authFetchJson: vi.fn() }));
vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'tester' } }) }));
const answer = (hosted: { granted: number; used: number; remaining: number } | null, operator = false, more: Record<string, unknown> = {}) =>
    vi.mocked(authFetchJson).mockResolvedValue({ tier: operator ? 'pro_plus' : 'free', tier_expires_at: null, operator, hosted_books: hosted,
        cost_estimate: { low_usd: 0.97, typical_usd: 1.4, high_usd: 2.18, basis: 'measured', books: 0 },
        own_key: { state: 'absent' }, next_book: { paid_by: hosted && hosted.remaining > 0 ? 'gradecast' : 'nobody', reason: null }, ...more } as never);
const card = () => screen.getByRole('region', { name: 'Books on our key' });

beforeEach(() => vi.clearAllMocks());

describe('books left on our key', () => {
    it('says how many are left out of how many, and when one is counted', async () => {
        answer({ granted: 10, used: 3, remaining: 7 });
        render(<BooksLeftCard />);
        expect(await screen.findByText('7 of 10 books left')).toBeInTheDocument();
        expect(authFetchJson).toHaveBeenCalledWith('/account-settings/entitlement', { cache: 'no-store' });
        expect(card()).toHaveTextContent('A book is counted when its result is delivered');
        expect(card()).toHaveTextContent('could not be assessed is not counted');
    });

    it('says one book in the singular', async () => {
        answer({ granted: 10, used: 9, remaining: 1 });
        render(<BooksLeftCard />);
        expect(await screen.findByText('1 of 10 books left')).toBeInTheDocument();
    });

    it('says plainly when none are left, and that the next comic needs the account\'s own key', async () => {
        answer({ granted: 10, used: 10, remaining: 0 });
        render(<BooksLeftCard />);
        expect(await screen.findByText('No books left')).toBeInTheDocument();
        expect(card()).toHaveTextContent('All 10 have been used');
        expect(card()).toHaveTextContent('your own model key');
        expect(card()).toHaveTextContent('Add one in the Model key card');
        expect(card().textContent).not.toMatch(/not available yet/);
    });

    it('says the next comic runs on the stored key once there is a usable one', async () => {
        answer({ granted: 10, used: 10, remaining: 0 }, false, { own_key: { state: 'valid' }, next_book: { paid_by: 'you', reason: null } });
        render(<BooksLeftCard />);
        expect(await screen.findByText('No books left')).toBeInTheDocument();
        expect(card()).toHaveTextContent('Your next comic is graded on your own model key');
    });

    it('says what a comic on your own key is expected to cost, while books are still left', async () => {
        answer({ granted: 10, used: 3, remaining: 7 });
        render(<BooksLeftCard />);
        expect(await screen.findByText('7 of 10 books left')).toBeInTheDocument();
        expect(card()).toHaveTextContent('about $1.40');
        expect(card()).toHaveTextContent('$0.97 to $2.18');
    });

    it('never shows a negative number', async () => {
        answer({ granted: 10, used: 12, remaining: -2 });
        render(<BooksLeftCard />);
        expect(await screen.findByText('No books left')).toBeInTheDocument();
        expect(card().textContent).not.toMatch(/-\d/);
    });

    it('tells an operator the account is not limited', async () => {
        answer(null, true);
        render(<BooksLeftCard />);
        expect(await screen.findByText(/not limited/)).toBeInTheDocument();
    });

    it('says it could not be loaded, and does not call that "none left"', async () => {
        vi.mocked(authFetchJson).mockRejectedValue(new Error('Failed to fetch'));
        render(<BooksLeftCard />);
        expect(await screen.findByRole('alert')).toHaveTextContent('could not be loaded');
        expect(screen.queryByText('No books left')).toBeNull();
    });
});
