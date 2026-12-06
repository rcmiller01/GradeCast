// History is an account's own (alpha plan M2.6): every address that shows it is behind sign-in.
import { render, screen, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import App from './App';

const auth = vi.hoisted(() => ({ user: null as { userId: string } | null }));
vi.mock('./contexts/AuthContext', () => ({
    AuthProvider: ({ children }: { children: ReactNode }) => <>{children}</>,
    useAuth: () => ({ user: auth.user, email: null, loading: false, signIn: vi.fn(), signOut: vi.fn(), getAccessToken: vi.fn() }),
}));
vi.mock('./components/Layout', () => ({ AppLayout: ({ children }: { children: ReactNode }) => <>{children}</> }));
vi.mock('./components/Status/NodeStatusBanner', () => ({ NodeStatusBanner: () => null }));
vi.mock('./routes/AuthPage', () => ({ AuthPage: () => <div>Authentication required</div> }));
vi.mock('./routes/HistoryPage', () => ({ HistoryPage: () => <div>The history</div> }));
vi.mock('./routes/HistoryDetailPage', () => ({ HistoryDetailPage: () => <div>One scan</div> }));

describe('the history addresses', () => {
    beforeEach(() => { auth.user = null; vi.stubEnv('VITE_BETA_AUTH_STRICT', 'true'); });
    afterEach(() => vi.unstubAllEnvs());

    it.each(['/history', '/scan/history', '/collection/history', '/history/scan-1'])(
        'ask a signed-out person to sign in at %s, and remember the page', async (path) => {
            window.history.pushState({}, '', path);
            render(<App />);
            await waitFor(() => expect(window.location.pathname).toBe('/auth'));
            expect(new URLSearchParams(window.location.search).get('next')).toBe(path);
            expect(screen.queryByText('The history')).toBeNull();
            expect(screen.queryByText('One scan')).toBeNull();
        });

    it.each([['/history', 'The history'], ['/scan/history', 'The history'], ['/history/scan-1', 'One scan']])(
        'open for a signed-in person at %s', async (path, text) => {
            auth.user = { userId: 'owner' };
            window.history.pushState({}, '', path);
            render(<App />);
            expect(await screen.findByText(text)).toBeInTheDocument();
        });
});
