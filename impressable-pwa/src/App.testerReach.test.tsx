// What an ordinary account can open (alpha plan M2.9): "Nothing a tester can reach is a stub."
//
// These addresses were open to anyone and are not part of the alpha: tool pages whose targets are
// dealer-only, a listing template with invented terms, a payment page whose every call fails, a
// developer test page, and result pages that read data only a dealer's browser holds. They sit behind
// the same per-account switch as the dealer pages (GET /account-settings/capabilities). Settings is an
// account's own page and needs sign-in.
import { render, screen, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import App from './App';

const auth = vi.hoisted(() => ({ user: null as { userId: string } | null, dealer: false }));
vi.mock('./contexts/AuthContext', () => ({
    AuthProvider: ({ children }: { children: ReactNode }) => <>{children}</>,
    useAuth: () => ({ user: auth.user, email: null, loading: false, signIn: vi.fn(), signOut: vi.fn(), getAccessToken: vi.fn() }),
}));
vi.mock('./hooks/useAccountCapabilities', () => ({ useAccountCapabilities: () => ({ dealerImport: auth.dealer }) }));
vi.mock('./components/Layout', () => ({ AppLayout: ({ children }: { children: ReactNode }) => <>{children}</> }));
vi.mock('./components/Status/NodeStatusBanner', () => ({ NodeStatusBanner: () => null }));
vi.mock('./routes/AuthPage', () => ({ AuthPage: () => <div>Authentication required</div> }));
vi.mock('./routes/ToolsDirectoryPage', () => ({ ToolsDirectoryPage: () => <div>The tools directory</div> }));
vi.mock('./routes/QuickListingPage', () => ({ QuickListingPage: () => <div>The listing template</div> }));
vi.mock('./routes/UpgradePage', () => ({ UpgradePage: () => <div>The payment page</div> }));
vi.mock('./routes/AnnotationTestPage', () => ({ AnnotationTestPage: () => <div>The developer test page</div> }));
vi.mock('./routes/ReviewPage', () => ({ ReviewPage: () => <div>The old review page</div> }));
vi.mock('./routes/JobDetailsPage', () => ({ JobDetailsPage: () => <div>The old job page</div> }));
vi.mock('./routes/CollectionInventoryPage', () => ({ CollectionInventoryPage: () => <div>The listing drafts</div> }));
vi.mock('./routes/SettingsPage', () => ({ SettingsPage: () => <div>The settings</div> }));

const open = (path: string) => { window.history.pushState({}, '', path); render(<App />); };
const HIDDEN: [string, string][] = [
    ['/tools', 'The tools directory'], ['/scan/guides', 'The tools directory'], ['/listing', 'The listing template'],
    ['/upgrade', 'The payment page'], ['/test', 'The developer test page'], ['/review/scan-1', 'The old review page'],
    ['/premium/job/job-1', 'The old job page'], ['/collection/inventory', 'The listing drafts'],
];

describe('pages that are not part of the alpha', () => {
    beforeEach(() => { auth.user = { userId: 'tester' }; auth.dealer = false; vi.stubEnv('VITE_BETA_AUTH_STRICT', 'true'); });
    afterEach(() => vi.unstubAllEnvs());

    it.each(HIDDEN)('%s is not shown to an ordinary account', async (path, page) => {
        open(path);
        expect(await screen.findByRole('heading', { name: 'Dealer workspace' })).toBeInTheDocument();
        expect(screen.queryByText(page)).toBeNull();
    });

    it.each(HIDDEN)('%s still opens for an account with the switch on', async (path, page) => {
        auth.dealer = true;
        open(path);
        expect(await screen.findByText(page)).toBeInTheDocument();
    });

    it.each(HIDDEN)('%s asks a signed-out person to sign in', async (path) => {
        auth.user = null;
        open(path);
        await waitFor(() => expect(window.location.pathname).toBe('/auth'));
    });
});

describe('Settings', () => {
    beforeEach(() => { auth.user = null; auth.dealer = false; vi.stubEnv('VITE_BETA_AUTH_STRICT', 'true'); });
    afterEach(() => vi.unstubAllEnvs());

    it('asks a signed-out person to sign in, and remembers the page', async () => {
        open('/settings');
        await waitFor(() => expect(window.location.pathname).toBe('/auth'));
        expect(new URLSearchParams(window.location.search).get('next')).toBe('/settings');
        expect(screen.queryByText('The settings')).toBeNull();
    });

    it('opens for a signed-in account', async () => {
        auth.user = { userId: 'tester' };
        open('/settings');
        expect(await screen.findByText('The settings')).toBeInTheDocument();
    });
});
