// Prices are off for the alpha (plan M2.8): "no price appears that did not come from the tester or a
// licensed source". These addresses showed money the app produced, so an ordinary account does not
// reach them: the portfolio of estimated values, the ROI calculator and the pressing price list.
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
vi.mock('./routes/CollectionListPage', () => ({ CollectionListPage: () => <div>All my comics</div> }));
vi.mock('./routes/RoiCalculatorPage', () => ({ RoiCalculatorPage: () => <div>The ROI calculator</div> }));
vi.mock('./routes/PressingDirectoryPage', () => ({ PressingDirectoryPage: () => <div>The pressing price list</div> }));

const open = (path: string) => { window.history.pushState({}, '', path); render(<App />); };

describe('addresses that showed money the app produced', () => {
    beforeEach(() => { auth.user = { userId: 'owner' }; auth.dealer = false; vi.stubEnv('VITE_BETA_AUTH_STRICT', 'true'); });
    afterEach(() => vi.unstubAllEnvs());

    it.each(['/collection', '/collection/dashboard'])('%s opens the collection itself, not a portfolio of values', async (path) => {
        open(path);
        expect(await screen.findByText('All my comics')).toBeInTheDocument();
        expect(window.location.pathname).toBe('/collection/list');
    });

    it.each([['/roi', 'The ROI calculator'], ['/pressing', 'The pressing price list']])(
        '%s is not shown to an ordinary account', async (path, page) => {
            open(path);
            expect(await screen.findByRole('heading', { name: 'Dealer workspace' })).toBeInTheDocument();
            expect(screen.queryByText(page)).toBeNull();
        });

    it.each([['/roi', 'The ROI calculator'], ['/pressing', 'The pressing price list']])(
        '%s still opens for a dealer account', async (path, page) => {
            auth.dealer = true;
            open(path);
            expect(await screen.findByText(page)).toBeInTheDocument();
        });

    it.each(['/roi', '/pressing'])('%s asks a signed-out person to sign in', async (path) => {
        auth.user = null;
        open(path);
        await waitFor(() => expect(window.location.pathname).toBe('/auth'));
    });
});
