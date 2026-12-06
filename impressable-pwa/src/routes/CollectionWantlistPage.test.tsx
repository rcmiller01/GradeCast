// The wantlist page (alpha plan M2.5, decision D10): wanted comics are saved to the account on the
// server. It used to say "your wantlist stays in this browser", and it did.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { CollectionWantlistPage } from './CollectionWantlistPage';
import { authFetchJson } from '../api/apiClient';
import type { CollectionItem } from '../types/collection';

const identity = vi.hoisted(() => ({ user: { userId: 'alice' } as { userId: string } | null }));
const wantlist = vi.hoisted(() => ({ listWanted: vi.fn(), addWanted: vi.fn(), gotWanted: vi.fn(), moveBrowserWantlistToAccount: vi.fn() }));
const storage = vi.hoisted(() => ({ deleteCollectionItem: vi.fn(), restoreComics: vi.fn() }));
const announce = vi.hoisted(() => vi.fn());
const sonner = vi.hoisted(() => Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }));
vi.mock('sonner', () => ({ toast: sonner }));
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => identity }));
vi.mock('../api/apiClient', () => ({ authFetchJson: vi.fn() }));
vi.mock('../storage/wantlist', () => wantlist);
vi.mock('../storage/collectionDB', () => storage);
vi.mock('../hooks/useRecentlyDeleted', () => ({ announceRecentlyDeletedChange: announce, useRecentlyDeletedCount: () => 0 }));

const wantedComic = (id: string, title: string, over: Partial<CollectionItem> = {}): CollectionItem => ({
    id, issue: `${title} #300`, title, issueNumber: '300', publisher: 'Marvel', year: 1988, collectionState: 'wishlist',
    currentGrade: '', potentialGrade: '', defects: [], pressabilityScore: 0, estimatedProfit: 0, recommendation: 'unknown',
    dateAdded: Date.parse('2026-11-11T10:00:00Z'), lastAnalyzed: 1, images: [], notes: '',
    roi: { currentValue: 0, potentialValue: 0, estimatedProfit: 0, priceSource: 'none', recommendation: 'unknown', isStale: false },
    ...over,
} as CollectionItem);
// In a catalogue result "year" is the year the series began; the issue's own date is publication_date.
const found = { gcd_id: '123', title: 'Synthetic', issue_number: '4', publisher: 'Preview', year: 1999, publication_date: 'March 2026', source: 'gcd' };
const open = () => render(<MemoryRouter><CollectionWantlistPage /></MemoryRouter>);
const card = (name: string) => screen.getByRole('listitem', { name });
async function search(text: string) {
    fireEvent.change(screen.getByRole('textbox', { name: 'Search GCD' }), { target: { value: text } });
    fireEvent.click(screen.getByRole('button', { name: 'Search GCD', exact: true }));
}

beforeEach(() => {
    vi.clearAllMocks();
    identity.user = { userId: 'alice' };
    wantlist.listWanted.mockResolvedValue({ rows: [], fresh: true });
    wantlist.moveBrowserWantlistToAccount.mockResolvedValue({ moved: 0, left: 0 });
});

describe('the wantlist page', () => {
    it('lists the account\'s wanted comics and says where they are kept', async () => {
        wantlist.listWanted.mockResolvedValue({ rows: [wantedComic('w1', 'The Amazing Spider-Man', { variant: 'Newsstand' }), wantedComic('w2', 'Hulk')], fresh: true });
        open();
        expect(await screen.findByRole('heading', { name: 'Wanted comics · 2' })).toBeInTheDocument();
        expect(wantlist.listWanted).toHaveBeenCalledWith('alice');
        expect(within(card('The Amazing Spider-Man #300')).getByText(/Marvel · 1988 · Newsstand/)).toBeInTheDocument();
        expect(screen.getByText(/saved to your account/i)).toBeInTheDocument();
        expect(screen.queryByText(/stays in this browser/i)).toBeNull();
        expect(screen.queryByText(/\$/)).toBeNull();                                // no prices in the alpha
    });

    it('says the list is empty in words', async () => {
        open();
        expect(await screen.findByText(/No wanted comics yet/)).toBeInTheDocument();
    });

    it('asks a signed-out person to sign in and loads nothing', () => {
        identity.user = null;
        open();
        expect(screen.getByRole('link', { name: 'Sign in to use your wantlist' })).toHaveAttribute('href', '/auth');
        expect(wantlist.listWanted).not.toHaveBeenCalled();
    });
});

describe('adding a wanted comic', () => {
    it('searches the catalogue by text and saves the chosen issue to the account', async () => {
        vi.mocked(authFetchJson).mockResolvedValue({ results: [found] });
        wantlist.addWanted.mockResolvedValue({ item: wantedComic('w9', 'Synthetic', { issueNumber: '4', issue: 'Synthetic #4', gcdIssueId: '123' }), created: true });
        open();
        await screen.findByText(/No wanted comics yet/);
        await search('Synthetic #4');
        fireEvent.click(await screen.findByRole('button', { name: 'Add to wantlist' }));
        await waitFor(() => expect(screen.getByRole('button', { name: 'On wantlist' })).toBeDisabled());
        expect(authFetchJson).toHaveBeenCalledWith('/account-settings/gcd-search?query=Synthetic&issue_number=4');
        expect(wantlist.addWanted).toHaveBeenCalledWith('alice', { title: 'Synthetic', issueNumber: '4', publisher: 'Preview', year: 2026, gcdIssueId: 123 });
        expect(screen.getByRole('heading', { name: 'Wanted comics · 1' })).toBeInTheDocument();
        expect(card('Synthetic #4')).toBeInTheDocument();
    });

    it('saves the year the issue came out, not the year its series began, and no year when it is not known', async () => {
        vi.mocked(authFetchJson).mockResolvedValue({ results: [{ ...found, publication_date: undefined }] });
        wantlist.addWanted.mockResolvedValue({ item: wantedComic('w9', 'Synthetic', { issueNumber: '4', issue: 'Synthetic #4', gcdIssueId: '123' }), created: true });
        open();
        await screen.findByText(/No wanted comics yet/);
        await search('Synthetic');
        fireEvent.click(await screen.findByRole('button', { name: 'Add to wantlist' }));
        await waitFor(() => expect(wantlist.addWanted).toHaveBeenCalledWith('alice', { title: 'Synthetic', issueNumber: '4', publisher: 'Preview', gcdIssueId: 123 }));
    });

    it('marks an issue that is already wanted, and does not add it twice', async () => {
        wantlist.listWanted.mockResolvedValue({ rows: [wantedComic('w1', 'Synthetic', { issueNumber: '4', issue: 'Synthetic #4', gcdIssueId: '123' })], fresh: true });
        vi.mocked(authFetchJson).mockResolvedValue({ results: [found] });
        open();
        await screen.findByRole('heading', { name: 'Wanted comics · 1' });
        await search('Synthetic');
        expect(await screen.findByRole('button', { name: 'On wantlist' })).toBeDisabled();
    });

    it('does not show an entry twice when the server says it was already there', async () => {
        const already = wantedComic('w1', 'Synthetic', { issueNumber: '4', issue: 'Synthetic #4' });
        wantlist.listWanted.mockResolvedValue({ rows: [already], fresh: true });
        wantlist.addWanted.mockResolvedValue({ item: already, created: false });
        open();
        await screen.findByRole('heading', { name: 'Wanted comics · 1' });
        fireEvent.click(screen.getByRole('button', { name: 'Add one by hand' }));
        fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'synthetic' } });
        fireEvent.change(screen.getByLabelText('Issue'), { target: { value: '4' } });
        fireEvent.click(screen.getByRole('button', { name: 'Add to wantlist' }));
        expect(await screen.findByRole('status')).toHaveTextContent('already on your wantlist');
        expect(screen.getByRole('heading', { name: 'Wanted comics · 1' })).toBeInTheDocument();
    });

    it('does not confuse a failed catalogue search with no results, and still lets a comic be added by hand', async () => {
        vi.mocked(authFetchJson).mockRejectedValue(new Error('GCD catalog is unavailable'));
        wantlist.addWanted.mockResolvedValue({ item: wantedComic('w5', 'Typed By Hand', { issueNumber: '12', issue: 'Typed By Hand #12' }), created: true });
        open();
        await screen.findByText(/No wanted comics yet/);
        await search('Synthetic');
        expect(await screen.findByRole('alert')).toHaveTextContent('unavailable');
        expect(screen.queryByText(/No issues found/)).not.toBeInTheDocument();

        fireEvent.click(screen.getByRole('button', { name: 'Add one by hand' }));
        fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Typed By Hand' } });
        fireEvent.change(screen.getByLabelText('Issue'), { target: { value: '12' } });
        fireEvent.click(screen.getByRole('button', { name: 'Add to wantlist' }));
        await waitFor(() => expect(wantlist.addWanted).toHaveBeenCalledWith('alice', { title: 'Typed By Hand', issueNumber: '12' }));
        expect(await screen.findByRole('listitem', { name: 'Typed By Hand #12' })).toBeInTheDocument();
    });

    it('says so when a comic could not be added, and adds nothing to the list', async () => {
        vi.mocked(authFetchJson).mockResolvedValue({ results: [found] });
        wantlist.addWanted.mockRejectedValue(new TypeError('Failed to fetch'));
        open();
        await screen.findByText(/No wanted comics yet/);
        await search('Synthetic');
        fireEvent.click(await screen.findByRole('button', { name: 'Add to wantlist' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('could not be added');
        expect(screen.getByRole('button', { name: 'Add to wantlist' })).toBeEnabled();     // still there to press again
        expect(screen.getByText(/No wanted comics yet/)).toBeInTheDocument();
    });
});

describe('a comic on the wantlist', () => {
    beforeEach(() => {
        wantlist.listWanted.mockResolvedValue({ rows: [wantedComic('w1', 'The Amazing Spider-Man'), wantedComic('w2', 'Hulk')], fresh: true });
    });

    it('moves into the collection with "I have it now"', async () => {
        wantlist.gotWanted.mockResolvedValue({ saved: true, item: wantedComic('w1', 'The Amazing Spider-Man', { collectionState: 'owned' }) });
        open();
        fireEvent.click(within(await screen.findByRole('listitem', { name: 'The Amazing Spider-Man #300' })).getByRole('button', { name: 'I have it now' }));
        await waitFor(() => expect(wantlist.gotWanted).toHaveBeenCalledWith('w1', 'alice'));
        await waitFor(() => expect(screen.queryByRole('listitem', { name: 'The Amazing Spider-Man #300' })).toBeNull());
        expect(screen.getByRole('heading', { name: 'Wanted comics · 1' })).toBeInTheDocument();
        expect(sonner.success).toHaveBeenCalledWith('The Amazing Spider-Man #300 is in your collection now',
            expect.objectContaining({ action: expect.objectContaining({ label: 'Open it' }) }));
    });

    it('says when "I have it now" did not reach the server, and where the comic is meanwhile', async () => {
        wantlist.gotWanted.mockResolvedValue({ saved: false, refused: false, error: 'The server could not be reached. Your change is kept on this device.',
            item: wantedComic('w1', 'The Amazing Spider-Man', { collectionState: 'owned' }) });
        open();
        fireEvent.click(within(await screen.findByRole('listitem', { name: 'The Amazing Spider-Man #300' })).getByRole('button', { name: 'I have it now' }));
        await waitFor(() => expect(sonner.error).toHaveBeenCalledWith(expect.stringMatching(/Not saved.*collection/s)));
        expect(screen.queryByRole('listitem', { name: 'The Amazing Spider-Man #300' })).toBeNull();
    });

    it('is removed with a ten second Undo, and stays in Recently deleted for 30 days', async () => {
        storage.deleteCollectionItem.mockResolvedValue({ deletedAt: 1, expiresAt: 2 });
        storage.restoreComics.mockResolvedValue({ w2: { restored: true, possibleDuplicate: false } });
        open();
        fireEvent.click(within(await screen.findByRole('listitem', { name: 'Hulk #300' })).getByRole('button', { name: 'Remove' }));
        await waitFor(() => expect(storage.deleteCollectionItem).toHaveBeenCalledWith('w2', 'alice'));
        await waitFor(() => expect(screen.queryByRole('listitem', { name: 'Hulk #300' })).toBeNull());
        expect(announce).toHaveBeenCalled();
        const [message, options] = sonner.mock.calls.at(-1) as [string, { duration: number; action: { label: string; onClick: () => void } }];
        expect(message).toBe('Hulk #300 removed from your wantlist');
        expect(options.duration).toBe(10_000);
        wantlist.listWanted.mockResolvedValue({ rows: [wantedComic('w1', 'The Amazing Spider-Man'), wantedComic('w2', 'Hulk')], fresh: true });
        options.action.onClick();
        await waitFor(() => expect(storage.restoreComics).toHaveBeenCalledWith(['w2'], 'alice'));
        expect(await screen.findByRole('listitem', { name: 'Hulk #300' })).toBeInTheDocument();
    });

    it('stays when removing fails, with the reason', async () => {
        storage.deleteCollectionItem.mockRejectedValue(new Error('Deleting needs the grading node. Reconnect and try again.'));
        open();
        fireEvent.click(within(await screen.findByRole('listitem', { name: 'Hulk #300' })).getByRole('button', { name: 'Remove' }));
        await waitFor(() => expect(sonner.error).toHaveBeenCalledWith('Deleting needs the grading node. Reconnect and try again.'));
        expect(screen.getByRole('listitem', { name: 'Hulk #300' })).toBeInTheDocument();
    });
});

describe('when the server does not answer', () => {
    it('shows the last copy with a note that it may be out of date', async () => {
        wantlist.listWanted.mockResolvedValue({ rows: [wantedComic('w1', 'Hulk')], fresh: false });
        open();
        expect(await screen.findByRole('listitem', { name: 'Hulk #300' })).toBeInTheDocument();
        expect(screen.getByRole('status')).toHaveTextContent(/could not be reached.*last copy/is);
    });

    it('says the wantlist could not be loaded and tries again', async () => {
        wantlist.listWanted.mockRejectedValueOnce(new Error('Failed to fetch')).mockResolvedValue({ rows: [wantedComic('w1', 'Hulk')], fresh: true });
        open();
        expect(await screen.findByRole('alert')).toHaveTextContent('Your wantlist could not be loaded');
        expect(screen.queryByText(/No wanted comics yet/)).toBeNull();                // not "empty": unknown
        fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
        expect(await screen.findByRole('listitem', { name: 'Hulk #300' })).toBeInTheDocument();
    });
});

describe('a wantlist left in this browser by the earlier version', () => {
    it('is moved to the account when the page opens, and the page says so', async () => {
        wantlist.moveBrowserWantlistToAccount.mockResolvedValue({ moved: 3, left: 0 });
        wantlist.listWanted.mockResolvedValue({ rows: [wantedComic('w1', 'Hulk')], fresh: true });
        open();
        expect(await screen.findByText('3 comics from this browser\'s wantlist were moved to your account.')).toBeInTheDocument();
        expect(wantlist.moveBrowserWantlistToAccount).toHaveBeenCalledWith('alice');
        expect(wantlist.moveBrowserWantlistToAccount.mock.invocationCallOrder[0]).toBeLessThan(wantlist.listWanted.mock.invocationCallOrder[0]);
    });

    it('says how many could not be moved yet', async () => {
        wantlist.moveBrowserWantlistToAccount.mockResolvedValue({ moved: 1, left: 2 });
        open();
        expect(await screen.findByText(/2 are still only in this browser/)).toBeInTheDocument();
    });

    it('says nothing when there was nothing to move', async () => {
        open();
        await screen.findByText(/No wanted comics yet/);
        expect(screen.queryByText(/moved to your account/)).toBeNull();
    });
});
