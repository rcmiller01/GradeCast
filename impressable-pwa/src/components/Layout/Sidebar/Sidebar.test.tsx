// The left rail (alpha plan M2.4, gap G11): Recently deleted is the last item of its group, below a
// divider, with a count when there is anything in it. It used to sit in the middle, before History.
import { expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import Sidebar from './Sidebar';

const count = vi.hoisted(() => ({ value: 4 }));
vi.mock('../../UI', () => ({ PremiumUpsellCard: () => <div>Premium upsell</div> }));
vi.mock('../../Status/CaptureQueueBadge', () => ({ CaptureQueueBadge: () => null }));
const dealer = vi.hoisted(() => ({ value: false }));
vi.mock('../../../hooks/useAccountCapabilities', () => ({ useAccountCapabilities: () => ({ dealerImport: dealer.value }) }));
vi.mock('../../../hooks/useRecentlyDeleted', () => ({ useRecentlyDeletedCount: () => count.value }));
vi.mock('../../../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'alice' } }) }));

it('puts Recently deleted last in its group, below a divider, with its count', () => {
    render(<MemoryRouter><Sidebar /></MemoryRouter>);
    const links = within(screen.getByRole('navigation', { name: 'Workspace' })).getAllByRole('link');
    const last = links.at(-1) as HTMLElement;
    expect(last).toHaveTextContent('Recently deleted');
    expect(links.at(-2)).toHaveTextContent('History');
    expect(last.previousElementSibling).toHaveAttribute('role', 'separator');
    expect(within(last).getByLabelText('4 comics in Recently deleted')).toHaveTextContent('4');
});

it('shows it with no count when it is empty', () => {
    count.value = 0;
    render(<MemoryRouter><Sidebar /></MemoryRouter>);
    const last = within(screen.getByRole('navigation', { name: 'Workspace' })).getAllByRole('link').at(-1) as HTMLElement;
    expect(last).toHaveTextContent('Recently deleted');
    expect(within(last).queryByLabelText(/in Recently deleted/)).toBeNull();
});

// Prices are off for the alpha (M2.8). The ROI calculator and the pressing directory show figures the
// app made up, so an ordinary account is not sent to them.
it('offers an ordinary account no ROI calculator and no pressing services', () => {
    dealer.value = false;
    render(<MemoryRouter><Sidebar /></MemoryRouter>);
    expect(screen.queryByRole('link', { name: 'ROI calculator' })).toBeNull();
    expect(screen.queryByRole('link', { name: 'Pressing services' })).toBeNull();
});

// Alpha plan M2.9: listing tools and payments are not part of the alpha, so an ordinary account is
// offered no Tools group, no Inventory (listing drafts) and no Premium card (it led to a payment page
// whose every call failed).
it('offers an ordinary account no tools, no listing drafts and no Premium card', () => {
    dealer.value = false;
    render(<MemoryRouter><Sidebar /></MemoryRouter>);
    expect(screen.queryByRole('navigation', { name: 'Tools' })).toBeNull();
    expect(screen.queryByRole('link', { name: 'Quick listing' })).toBeNull();
    expect(screen.queryByRole('link', { name: 'Inventory' })).toBeNull();
    expect(screen.queryByText('Premium upsell')).toBeNull();
    const workspace = within(screen.getByRole('navigation', { name: 'Workspace' })).getAllByRole('link').map(link => link.textContent?.replace(/\d+$/, ''));
    expect(workspace).toEqual(['Upload a comic', 'Audit queue', 'Collection', 'Wantlist', 'History', 'Recently deleted']);
});

it('still offers them to a dealer account', () => {
    dealer.value = true;
    render(<MemoryRouter><Sidebar /></MemoryRouter>);
    expect(screen.getByRole('link', { name: 'ROI calculator' })).toHaveAttribute('href', '/roi');
    expect(screen.getByRole('link', { name: 'Pressing services' })).toHaveAttribute('href', '/pressing');
    expect(screen.getByRole('link', { name: 'Quick listing' })).toHaveAttribute('href', '/listing');
    expect(screen.getByRole('link', { name: 'Inventory' })).toHaveAttribute('href', '/collection/inventory');
    expect(screen.getByText('Premium upsell')).toBeInTheDocument();
    dealer.value = false;
});
