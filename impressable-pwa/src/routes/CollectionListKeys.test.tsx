// Key issues on the collection list (alpha plan M2.13): a comic the GCD copy shows to be a key says so
// on its row, with why, and the list carries the GCD credit line. A list with no key says nothing of GCD.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { CollectionListPage } from './CollectionListPage';
import type { CollectionItem } from '../types/collection';

const hook = vi.hoisted(() => ({
    items: [] as unknown[], refresh: vi.fn(), saveEdit: vi.fn(), retryEdit: vi.fn(), retryAll: vi.fn(), discardEdit: vi.fn(),
}));
vi.mock('sonner', () => ({ toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn(), info: vi.fn() }) }));
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'alice' } }) }));
vi.mock('../hooks/useCollection', () => ({
    useCollection: () => ({ ...hook, loading: false, error: null, addItem: vi.fn(), updateGrade: vi.fn(), updatePurchaseInfo: vi.fn() }),
}));
vi.mock('../storage/collectionDB', () => ({ deleteCollectionItem: vi.fn(), deleteCollectionItems: vi.fn(), restoreComics: vi.fn() }));
vi.mock('../api/collectionApi', () => ({ collectionApi: { exportFile: vi.fn() } }));
vi.mock('../hooks/useAccountCapabilities', () => ({ useAccountCapabilities: () => ({ dealerImport: false }) }));

const item = (id: string, issue: string, over: Partial<CollectionItem> = {}): CollectionItem => ({
    id, issue, currentGrade: '9.0', potentialGrade: '9.0', defects: [], pressabilityScore: 0,
    roi: { currentValue: 0, potentialValue: 0, estimatedProfit: 0, priceSource: 'none', recommendation: 'unknown', isStale: false },
    estimatedProfit: 0, recommendation: 'unknown', dateAdded: 1, lastAnalyzed: 1, images: [], notes: '', ...over,
} as unknown as CollectionItem);
const open = () => render(<MemoryRouter><CollectionListPage /></MemoryRouter>);
const rowOf = (name: string) => screen.getByRole('link', { name }).closest('tr') as HTMLElement;
// CC BY-SA 4.0 asks for the credit, a link to the licence and a note that the data was changed (M3, 3.8).
const CREDIT = /Key issues adapted from Grand Comics Database \(comics\.org\) data, CC BY-SA 4\.0\./;

beforeEach(() => { vi.clearAllMocks(); });

describe('key issues on the collection list', () => {
    it('marks a key comic with why, and gives the GCD credit line once under the list', () => {
        hook.items = [
            item('a', 'Amazing Fantasy #15', { keys: [
                { kind: 'first_appearance', names: ['Spider-Man', 'May Parker', 'Flash Thompson'], more: 4, tier: 'major' },
                { kind: 'origin', names: ['Spider-Man'], more: 0, tier: 'major' }] }),
            item('b', 'The Amazing Spider-Man #121', { keys: [{ kind: 'death', names: ['Gwen Stacy'], more: 0, tier: 'key' }] }),
            item('c', 'Thor #337'),
        ];
        open();
        const first = within(rowOf('Amazing Fantasy #15'));
        expect(first.getByText('Major key')).toBeInTheDocument();                  // Robert, 12 Nov: Major key 50+, Key 25+, Minor key 10+
        expect(within(rowOf('The Amazing Spider-Man #121')).getByText('Key')).toBeInTheDocument();
        expect(rowOf('Amazing Fantasy #15')).toHaveTextContent('1st appearance: Spider-Man, May Parker, Flash Thompson and 4 more');
        expect(rowOf('Amazing Fantasy #15')).toHaveTextContent('Origin: Spider-Man');
        expect(rowOf('The Amazing Spider-Man #121')).toHaveTextContent('Death: Gwen Stacy');
        expect(within(rowOf('Thor #337')).queryByText('Key')).toBeNull();
        const credits = screen.getAllByRole('note', { name: 'Key issue source' });     // the line has a link in it, so it is found by role
        expect(credits).toHaveLength(1);
        expect(credits[0]).toHaveTextContent(CREDIT);
        expect(screen.getByRole('link', { name: 'comics.org' })).toHaveAttribute('href', 'https://www.comics.org/');
        expect(screen.getByRole('link', { name: 'CC BY-SA 4.0' })).toHaveAttribute('href', 'https://creativecommons.org/licenses/by-sa/4.0/');
    });

    it('calls a key from a character seen in 10 to 24 issues a minor key, and says what the tiers mean', () => {
        hook.items = [item('e', 'Fantastic Four #49', { keys: [{ kind: 'first_appearance', names: ['Sidekick'], more: 0, tier: 'minor' }] })];
        open();
        expect(within(rowOf('Fantastic Four #49')).getByText('Minor key')).toBeInTheDocument();
        expect(screen.getByRole('note', { name: 'Key issue source' })).toHaveTextContent(/major key.*50.*key.*25.*minor key.*10/i);
    });

    it('says nothing of GCD when no comic on the list is a key', () => {
        hook.items = [item('c', 'Thor #337'), item('d', 'Hulk #340', { keys: [] })];
        open();
        expect(screen.queryByText(/key$/i)).toBeNull();
        expect(screen.queryByRole('note', { name: 'Key issue source' })).toBeNull();
        expect(document.body.textContent).not.toMatch(/Grand Comics Database/);
    });
});
