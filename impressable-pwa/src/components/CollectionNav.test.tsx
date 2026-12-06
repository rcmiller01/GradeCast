// The collection's section links (alpha plan M2.4, gap G11). Recently deleted is not a tab: on a phone
// it is in the "More" menu with its count; on a desktop it is in the left rail.
import { beforeEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { CollectionNav } from './CollectionNav';

const count = vi.hoisted(() => ({ value: 3 }));
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'alice' } }) }));
vi.mock('../hooks/useRecentlyDeleted', () => ({ useRecentlyDeletedCount: () => count.value }));
const dealer = vi.hoisted(() => ({ value: false }));
vi.mock('../hooks/useAccountCapabilities', () => ({ useAccountCapabilities: () => ({ dealerImport: dealer.value }) }));

const open = () => render(<MemoryRouter><CollectionNav /></MemoryRouter>);
beforeEach(() => { count.value = 3; dealer.value = false; });

it('has no Recently deleted tab among the sections', () => {
    open();
    const sections = screen.getByRole('navigation', { name: 'Collection sections' });
    // Inventory is listing drafts, which are not part of the alpha (M2.9).
    expect(within(sections).getAllByRole('link').map(link => link.textContent)).toEqual(['All books', 'Wantlist']);
});

it('keeps the Inventory tab for an account with the dealer switch on', () => {
    dealer.value = true;
    open();
    const sections = screen.getByRole('navigation', { name: 'Collection sections' });
    expect(within(sections).getAllByRole('link').map(link => link.textContent)).toEqual(['All books', 'Inventory', 'Wantlist']);
});

it('keeps Recently deleted in a More menu, with how many comics are in it', () => {
    open();
    const more = screen.getByRole('button', { name: 'More' });
    expect(more).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('menu')).toBeNull();
    fireEvent.click(more);
    expect(more).toHaveAttribute('aria-expanded', 'true');
    const item = within(screen.getByRole('menu')).getByRole('menuitem', { name: 'Recently deleted, 3 comics' });
    expect(item).toHaveAttribute('href', '/collection/deleted');
    expect(item).toHaveTextContent('Recently deleted');
    expect(item).toHaveTextContent('3');
});

it('shows no count when Recently deleted is empty, and closes on Escape', () => {
    count.value = 0;
    open();
    fireEvent.click(screen.getByRole('button', { name: 'More' }));
    expect(screen.getByRole('menuitem', { name: 'Recently deleted' })).toBeInTheDocument();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('menu')).toBeNull();
});
