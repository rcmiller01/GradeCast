// The account's own model key (alpha plan M2.10): paste a key, it is checked with the provider, stored
// encrypted and never shown back in full. Each state of the key has its own words, which come from the
// server. Until now this card stored a key that nothing used, and said so.
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { OwnKeyCard } from './OwnKeyCard';
import { authFetchJson } from '../../api/apiClient';

vi.mock('../../api/apiClient', () => ({ authFetchJson: vi.fn() }));
vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'tester' } }) }));

const KEY = 'sk-or-v1-' + 'a1B2c3D4'.repeat(6);
const status = (state: string, more: Record<string, unknown> = {}) => ({
    storage_available: true, configured: state !== 'absent', suffix: state === 'absent' ? null : KEY.slice(-4), state,
    message: `words for ${state}`, checked_at: state === 'absent' ? null : '2026-11-11T15:00:00+00:00', limit_remaining: null,
    never_paid: false, usable: ['valid', 'rate_limited', 'unreachable'].includes(state), runtime_enabled: true, ...more,
});
const calls = () => vi.mocked(authFetchJson).mock.calls;
const sent = (method: string) => calls().filter(([, init]) => ((init as RequestInit | undefined)?.method ?? 'GET') === method);
function server(first: ReturnType<typeof status>, afterChange: unknown = status('valid')) {
    vi.mocked(authFetchJson).mockImplementation(async (_path: string, init?: RequestInit) => {
        if (!init?.method || init.method === 'GET') return first as never;
        if (afterChange instanceof Error) throw afterChange;
        return afterChange as never;
    });
}
const card = () => screen.getByRole('region', { name: 'Model key' });

beforeEach(() => { vi.clearAllMocks(); vi.spyOn(window, 'confirm').mockReturnValue(true); });

describe('with no key stored', () => {
    it('says what a key is for, that the first books do not need one, and who chooses the models', async () => {
        server(status('absent'));
        render(<OwnKeyCard />);
        expect(await screen.findByText('words for absent')).toBeInTheDocument();
        expect(card()).toHaveTextContent('first books are graded on GradeCast');
        expect(card()).toHaveTextContent('you pay OpenRouter');
        expect(card()).toHaveTextContent('GradeCast chooses the models');
        expect(calls()[0]).toEqual(['/account-settings/openrouter', { cache: 'no-store' }]);
    });

    it('checks and saves a pasted key, clears the box, and shows only its last four characters', async () => {
        server(status('absent'));
        render(<OwnKeyCard />);
        const box = await screen.findByLabelText('OpenRouter API key');
        expect(screen.getByRole('button', { name: 'Check and save key' })).toBeDisabled();       // nothing key-shaped yet
        fireEvent.change(box, { target: { value: `  ${KEY}  ` } });
        fireEvent.click(screen.getByRole('button', { name: 'Check and save key' }));
        await waitFor(() => expect(sent('PUT')).toHaveLength(1));
        expect(sent('PUT')[0]).toEqual(['/account-settings/openrouter', { method: 'PUT', cache: 'no-store',
            headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key: KEY }) }]);
        expect(await screen.findByText('words for valid')).toBeInTheDocument();
        expect(card()).toHaveTextContent(`ending ${KEY.slice(-4)}`);
        expect(screen.getByLabelText('Replace the key')).toHaveValue('');
        expect(document.body.innerHTML).not.toContain(KEY);
    });

    it('says in the provider\'s terms why a key was not accepted, and stores nothing', async () => {
        server(status('absent'), Object.assign(new Error('The provider does not accept this key.'), { status: 422 }));
        render(<OwnKeyCard />);
        fireEvent.change(await screen.findByLabelText('OpenRouter API key'), { target: { value: KEY } });
        fireEvent.click(screen.getByRole('button', { name: 'Check and save key' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('The provider does not accept this key.');
        expect(screen.getByText('words for absent')).toBeInTheDocument();
        expect(document.body.innerHTML).not.toContain(KEY);
    });
});

describe('with a key stored', () => {
    it.each(['valid', 'no_credit', 'limit_reached', 'rate_limited', 'unreachable', 'invalid'])('shows the words for a key that is %s', async (state) => {
        server(status(state));
        render(<OwnKeyCard />);
        expect(await screen.findByText(`words for ${state}`)).toBeInTheDocument();
        expect(card()).toHaveTextContent(`ending ${KEY.slice(-4)}`);
        expect(card()).toHaveTextContent('Checked');
    });

    it('checks the stored key again without it being typed again', async () => {
        server(status('no_credit'), status('valid'));
        render(<OwnKeyCard />);
        fireEvent.click(await screen.findByRole('button', { name: 'Check the key again' }));
        await waitFor(() => expect(sent('POST')).toHaveLength(1));
        expect(sent('POST')[0]).toEqual(['/account-settings/openrouter/check', { method: 'POST', cache: 'no-store' }]);
        expect(await screen.findByText('words for valid')).toBeInTheDocument();
    });

    it('says when a valid key\'s account has never bought credit', async () => {
        server(status('valid', { never_paid: true }));
        render(<OwnKeyCard />);
        expect(await screen.findByText(/never bought credit/)).toBeInTheDocument();
    });

    it('shows what is left of a spending limit when the key has one', async () => {
        server(status('valid', { limit_remaining: 4.25 }));
        render(<OwnKeyCard />);
        expect(await screen.findByText(/\$4\.25 left of the limit set on this key/)).toBeInTheDocument();
    });

    it('removes the key after asking, and says graded comics are not changed', async () => {
        server(status('valid'), status('absent'));
        render(<OwnKeyCard />);
        fireEvent.click(await screen.findByRole('button', { name: 'Remove key' }));
        expect(window.confirm).toHaveBeenCalledWith(expect.stringContaining('will not be changed'));
        await waitFor(() => expect(sent('DELETE')).toHaveLength(1));
        expect(await screen.findByText('words for absent')).toBeInTheDocument();
    });

    it('does not remove it when the person says no', async () => {
        vi.mocked(window.confirm).mockReturnValue(false);
        server(status('valid'));
        render(<OwnKeyCard />);
        fireEvent.click(await screen.findByRole('button', { name: 'Remove key' }));
        expect(sent('DELETE')).toHaveLength(0);
    });
});

describe('when something is wrong', () => {
    it('says the key settings could not be loaded, and sends nothing', async () => {
        vi.mocked(authFetchJson).mockRejectedValue(new Error('Failed to fetch'));
        render(<OwnKeyCard />);
        expect(await screen.findByRole('alert')).toHaveTextContent('could not be loaded');
        expect(sent('PUT')).toHaveLength(0);
    });

    it('does not take a key when the server cannot store one encrypted', async () => {
        server(status('absent', { storage_available: false }));
        render(<OwnKeyCard />);
        expect(await screen.findByLabelText('OpenRouter API key')).toBeDisabled();
        expect(card()).toHaveTextContent('cannot store keys');
    });
});
