// The Google/Apple hand-off and return pages open without an account (M5b): the phone apps send a signed-out
// browser there.
import { render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from './App';

vi.mock('./contexts/AuthContext', () => ({
    AuthProvider: ({ children }: { children: ReactNode }) => <>{children}</>,
    useAuth: () => ({ user: null, email: null, loading: false, signIn: vi.fn(), signOut: vi.fn(), getAccessToken: vi.fn() }),
}));
vi.mock('./components/Layout', () => ({ AppLayout: ({ children }: { children: ReactNode }) => <>{children}</> }));
vi.mock('./components/Status/NodeStatusBanner', () => ({ NodeStatusBanner: () => null }));
vi.mock('./routes/AuthPage', () => ({ AuthPage: () => <div>Authentication required</div> }));
vi.mock('./routes/ProviderHandoffPage', () => ({
    ProviderHandoffPage: () => <div>Hand-off page</div>,
    ProviderReturnPage: () => <div>Return page</div>,
}));

beforeEach(() => { vi.stubEnv('VITE_BETA_AUTH_STRICT', 'true'); });
afterEach(() => { vi.unstubAllEnvs(); });

it.each([
    ['/auth/provider-handoff?provider=apple&challenge=x&app=android', 'Hand-off page'],
    ['/auth/provider-return', 'Return page'],
])('opens %s signed out', async (path, text) => {
    window.history.pushState({}, '', path);
    render(<App />);
    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(window.location.pathname).toBe(path.split('?')[0]);
    expect(screen.queryByText('Authentication required')).toBeNull();
});
