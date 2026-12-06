// What comic it is, and fixing it in one step (alpha plan M2.7).
// "Done when: a collection entry has the right title and issue, or the tester fixed it in one step."
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ComicIdentityCard } from './ComicIdentityCard';
import { authFetchJson } from '../api/apiClient';
import type { ComicIdentity } from '../services/comicIdentityService';

vi.mock('../api/apiClient', () => ({ authFetchJson: vi.fn() }));

const readFromCover: ComicIdentity = { title: 'Amazing Spider-Man', issue_number: '300', publisher: 'Marvel', year: 1988,
    gcd_issue_id: null, name: 'Amazing Spider-Man #300', source: 'cover', read: null };
const unread: ComicIdentity = { title: null, issue_number: null, publisher: null, year: null, gcd_issue_id: null,
    name: 'Unidentified comic', source: 'none', read: null };
const corrected: ComicIdentity = { title: 'The Amazing Spider-Man', issue_number: '301', publisher: 'Marvel', year: 1988,
    gcd_issue_id: 44701, name: 'The Amazing Spider-Man #301', source: 'you', read: { title: 'Amazing Spider-Man', issue_number: '300' } };
// In a catalogue result "year" is the year the series began; the issue's own date is publication_date.
const matches = { results: [
    { gcd_id: '44700', title: 'The Amazing Spider-Man', issue_number: '300', publisher: 'Marvel', year: 1963, publication_date: 'May 1988', variant: 'Newsstand', source: 'gcd' },
    { gcd_id: '44701', title: 'The Amazing Spider-Man', issue_number: '301', publisher: 'Marvel', year: 1963, publication_date: 'June 1988', source: 'gcd' },
] };
const onChange = vi.fn();
const open = (identity: ComicIdentity) => render(<ComicIdentityCard submissionId="sub 1" identity={identity} onChange={onChange} />);
const calls = () => vi.mocked(authFetchJson).mock.calls;
const saves = () => calls().filter(([, init]) => (init as RequestInit | undefined)?.method === 'PUT');

function server(saved: ComicIdentity = corrected, found: unknown = matches) {
    vi.mocked(authFetchJson).mockImplementation(async (path: string, init?: RequestInit) => {
        if (init?.method === 'PUT') return saved as never;
        if (path.startsWith('/account-settings/gcd-search')) {
            if (found instanceof Error) throw found;
            return found as never;
        }
        throw new Error(`unexpected call ${path}`);
    });
}

beforeEach(() => { vi.clearAllMocks(); server(); });

describe('what the comic is', () => {
    it('says what the cover was read as, and asks for nothing', () => {
        open(readFromCover);
        const card = screen.getByRole('region', { name: 'This comic' });
        expect(within(card).getByText('Amazing Spider-Man #300')).toBeInTheDocument();
        expect(card).toHaveTextContent('Marvel · 1988');
        expect(card).toHaveTextContent('Read from the cover');
        expect(screen.queryByRole('group', { name: 'What comic is this?' })).toBeNull();
        expect(calls()).toHaveLength(0);                                    // no search until the person asks
    });

    it('says when the owner set it, and what the cover had said', () => {
        open(corrected);
        const card = screen.getByRole('region', { name: 'This comic' });
        expect(within(card).getByText('The Amazing Spider-Man #301')).toBeInTheDocument();
        expect(card).toHaveTextContent('You set this');
        expect(card).toHaveTextContent('The cover was read as Amazing Spider-Man #300');
    });

    it('says the cover could not be read and opens the way to name it at once', () => {
        open(unread);
        expect(screen.getByRole('region', { name: 'This comic' })).toHaveTextContent('could not be read from the cover');
        expect(screen.getByRole('group', { name: 'What comic is this?' })).toBeInTheDocument();
        expect(calls()).toHaveLength(0);                                    // nothing to search for yet
    });
});

describe('fixing it', () => {
    it('looks the read name up in the catalogue and saves the match the person picks, in one press', async () => {
        open(readFromCover);
        fireEvent.click(screen.getByRole('button', { name: 'Not the right comic? Fix it' }));
        const panel = screen.getByRole('group', { name: 'What comic is this?' });
        await waitFor(() => expect(calls()[0][0]).toBe('/account-settings/gcd-search?query=Amazing+Spider-Man&issue_number=300'));
        const second = (await within(panel).findAllByRole('listitem'))[1];
        expect(second).toHaveTextContent('The Amazing Spider-Man #301');
        expect(second).toHaveTextContent('Marvel · June 1988');
        fireEvent.click(within(second).getByRole('button', { name: 'This is it' }));

        await waitFor(() => expect(saves()).toHaveLength(1));
        const [path, init] = saves()[0] as [string, RequestInit];
        expect(path).toBe('/capture-submissions/sub%201/identity');
        expect(JSON.parse(init.body as string)).toEqual({ title: 'The Amazing Spider-Man', issue_number: '301', publisher: 'Marvel',
            year: 1988, gcd_issue_id: 44701 });                              // 1988 from the issue's date, not 1963
        await waitFor(() => expect(onChange).toHaveBeenCalledWith(corrected));
        expect(screen.queryByRole('group', { name: 'What comic is this?' })).toBeNull();
        expect(screen.getByRole('status')).toHaveTextContent('Saved');
    });

    it('lets the person search for something else', async () => {
        open(readFromCover);
        fireEvent.click(screen.getByRole('button', { name: 'Not the right comic? Fix it' }));
        await screen.findAllByRole('listitem');
        fireEvent.change(screen.getByLabelText('Search the catalogue'), { target: { value: 'Web of Spider-Man #32' } });
        fireEvent.click(screen.getByRole('button', { name: 'Search' }));
        await waitFor(() => expect(calls().at(-1)?.[0]).toBe('/account-settings/gcd-search?query=Web+of+Spider-Man&issue_number=32'));
    });

    it('takes a title and issue typed by hand', async () => {
        server({ ...corrected, title: 'Sea Devils', issue_number: '12', name: 'Sea Devils #12' });
        open(unread);
        fireEvent.change(screen.getByLabelText('Title'), { target: { value: '  Sea Devils ' } });
        fireEvent.change(screen.getByLabelText('Issue'), { target: { value: '12' } });
        fireEvent.click(screen.getByRole('button', { name: 'Save this name' }));
        await waitFor(() => expect(saves()).toHaveLength(1));
        expect(JSON.parse((saves()[0][1] as RequestInit).body as string)).toEqual({ title: 'Sea Devils', issue_number: '12' });
        await waitFor(() => expect(onChange).toHaveBeenCalled());
    });

    it('will not save a name with no title', () => {
        open(unread);
        fireEvent.change(screen.getByLabelText('Issue'), { target: { value: '12' } });
        expect(screen.getByRole('button', { name: 'Save this name' })).toBeDisabled();
        expect(saves()).toHaveLength(0);
    });

    it('still takes a typed name when the catalogue cannot be searched, and does not call that "no matches"', async () => {
        server(corrected, new Error('GCD catalog is unavailable'));
        open(readFromCover);
        fireEvent.click(screen.getByRole('button', { name: 'Not the right comic? Fix it' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('could not be searched');
        expect(screen.queryByText(/No matches/)).toBeNull();
        expect(screen.getByLabelText('Title')).toHaveValue('Amazing Spider-Man');       // what was read, ready to edit
        expect(screen.getByLabelText('Issue')).toHaveValue('300');
        fireEvent.change(screen.getByLabelText('Issue'), { target: { value: '301' } });
        fireEvent.click(screen.getByRole('button', { name: 'Save this name' }));
        await waitFor(() => expect(saves()).toHaveLength(1));
        expect(JSON.parse((saves()[0][1] as RequestInit).body as string)).toEqual({ title: 'Amazing Spider-Man', issue_number: '301' });
    });

    it('says "no matches" in words when the catalogue has none', async () => {
        server(corrected, { results: [] });
        open(readFromCover);
        fireEvent.click(screen.getByRole('button', { name: 'Not the right comic? Fix it' }));
        expect(await screen.findByText(/No matches in the catalogue/)).toBeInTheDocument();
    });

    it('keeps the panel and says so when the name could not be saved', async () => {
        vi.mocked(authFetchJson).mockImplementation(async (_path: string, init?: RequestInit) => {
            if (init?.method === 'PUT') throw new Error('Failed to fetch');
            return matches as never;
        });
        open(readFromCover);
        fireEvent.click(screen.getByRole('button', { name: 'Not the right comic? Fix it' }));
        fireEvent.click(within((await screen.findAllByRole('listitem'))[0]).getByRole('button', { name: 'This is it' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('could not be saved');
        expect(screen.getByRole('group', { name: 'What comic is this?' })).toBeInTheDocument();
        expect(onChange).not.toHaveBeenCalled();
    });

    it('closes without changing anything on Cancel', async () => {
        open(readFromCover);
        fireEvent.click(screen.getByRole('button', { name: 'Not the right comic? Fix it' }));
        await screen.findAllByRole('listitem');
        fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
        expect(screen.queryByRole('group', { name: 'What comic is this?' })).toBeNull();
        expect(saves()).toHaveLength(0);
    });
});
