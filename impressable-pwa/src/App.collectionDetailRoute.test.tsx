// /collection/<id> is a page of its own, behind sign-in, and the fixed collection addresses still win
// over it (alpha plan M2.4, gap G13).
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
vi.mock('./routes/CollectionDetailPage', () => ({ CollectionDetailPage: () => <div>One comic</div> }));
vi.mock('./routes/CollectionListPage', () => ({ CollectionListPage: () => <div>The list</div> }));
vi.mock('./routes/RecentlyDeletedPage', () => ({ RecentlyDeletedPage: () => <div>Recently deleted page</div> }));

describe('a comic\'s own address', () => {
    beforeEach(() => { auth.user = { userId: 'owner' }; vi.stubEnv('VITE_BETA_AUTH_STRICT', 'true'); });
    afterEach(() => vi.unstubAllEnvs());

    it('opens the comic\'s page', async () => {
        window.history.pushState({}, '', '/collection/5d0c3f0e-1111-2222-3333-444455556666');
        render(<App />);
        expect(await screen.findByText('One comic')).toBeInTheDocument();
    });

    it.each([['/collection/list', 'The list'], ['/collection/deleted', 'Recently deleted page']])(
        'still opens %s as itself', async (path, text) => {
            window.history.pushState({}, '', path);
            render(<App />);
            expect(await screen.findByText(text)).toBeInTheDocument();
            expect(screen.queryByText('One comic')).toBeNull();
        });

    it('asks a signed-out person to sign in and remembers the comic', async () => {
        auth.user = null;
        window.history.pushState({}, '', '/collection/abc-1');
        render(<App />);
        await waitFor(() => expect(window.location.pathname).toBe('/auth'));
        expect(new URLSearchParams(window.location.search).get('next')).toBe('/collection/abc-1');
    });
});
