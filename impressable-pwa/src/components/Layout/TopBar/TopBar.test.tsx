import { beforeEach, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import TopBar from './TopBar';

const auth = { user: null as { userId: string; username: string } | null, email: null as string | null, signOut: vi.fn(async () => undefined) };
vi.mock('../../../contexts/AuthContext', () => ({ useAuth: () => auth }));
const dealer = vi.hoisted(() => ({ value: false }));
vi.mock('../../../hooks/useAccountCapabilities', () => ({ useAccountCapabilities: () => ({ dealerImport: dealer.value }) }));
beforeEach(() => { vi.clearAllMocks(); auth.user = null; auth.email = null; dealer.value = false; });

it('offers sign-in when signed out and no sign-out', () => {
  render(<MemoryRouter><TopBar /></MemoryRouter>);
  expect(screen.getByRole('link', { name: 'Sign in' })).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Sign out' })).not.toBeInTheDocument();
});

it('shows a sign-out control on every page once signed in (gap G3)', async () => {
  auth.user = { userId: 'sam', username: 'sam' }; auth.email = 'sam@example.test';
  render(<MemoryRouter><TopBar /></MemoryRouter>);
  await userEvent.setup().click(screen.getByRole('button', { name: 'Sign out' }));
  await waitFor(() => expect(auth.signOut).toHaveBeenCalledTimes(1));
});

// Alpha plan M2.9: nothing a tester can reach is a stub. The bar used to tell every signed-in person
// they were a "Pro member", offered a "Premium" button that opened the ordinary upload page, a Tools
// page whose targets are dealer-only, and a Help button and a bell that did nothing when pressed.
it('shows an ordinary account no tier, no Premium, no Tools, and no button that does nothing', () => {
  auth.user = { userId: 'sam', username: 'sam' }; auth.email = 'sam@example.test';
  render(<MemoryRouter><TopBar /></MemoryRouter>);
  expect(screen.queryByText(/pro member/i)).toBeNull();
  expect(screen.queryByRole('link', { name: /premium/i })).toBeNull();
  expect(screen.queryByRole('link', { name: 'Tools' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Help' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Notifications' })).toBeNull();
  const primary = screen.getByRole('navigation', { name: 'Primary navigation' });
  expect([...primary.querySelectorAll('a')].map(link => link.textContent)).toEqual(['Upload', 'Collection']);
  expect(screen.getByRole('link', { name: 'Settings' })).toHaveAttribute('href', '/settings');
  expect(screen.getByText('sam')).toBeInTheDocument();                       // who is signed in is still shown
});

it('keeps Tools for an account with the dealer switch on, still with no made-up tier', () => {
  auth.user = { userId: 'rob', username: 'rob' }; auth.email = 'rob@example.test'; dealer.value = true;
  render(<MemoryRouter><TopBar /></MemoryRouter>);
  expect(screen.getByRole('link', { name: 'Tools' })).toHaveAttribute('href', '/tools');
  expect(screen.queryByText(/pro member/i)).toBeNull();
  expect(screen.queryByRole('button', { name: 'Notifications' })).toBeNull();
});
