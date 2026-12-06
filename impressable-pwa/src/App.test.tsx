import { render, screen, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import App from './App';

const auth = vi.hoisted(() => ({ user: null as { userId: string } | null }));

vi.mock('./contexts/AuthContext', () => ({
    AuthProvider: ({ children }: { children: ReactNode }) => <>{children}</>,
    useAuth: () => ({
        user: auth.user,
        email: null,
        loading: false,
        signIn: vi.fn(),
        signOut: vi.fn(),
        getAccessToken: vi.fn(),
    }),
}));

vi.mock('./components/Layout', () => ({
    AppLayout: ({ children }: { children: ReactNode }) => <>{children}</>,
}));

vi.mock('./components/Status/NodeStatusBanner', () => ({
    NodeStatusBanner: () => null,
}));

vi.mock('./routes/AuthPage', () => ({
    AuthPage: () => <div>Authentication required</div>,
}));

vi.mock('./routes/CollectorUploadPage', () => ({
    CollectorUploadPage: () => <div>Collector photo upload</div>,
}));

vi.mock('./routes/JobDetailsPage', () => ({
    JobDetailsPage: () => <div>Premium job details</div>,
}));

describe('premium route authentication', () => {
    beforeEach(() => {
        auth.user = null;
        vi.stubEnv('VITE_BETA_AUTH_STRICT', 'true');
    });

    afterEach(() => {
        vi.unstubAllEnvs();
    });

    it.each(['/scan', '/premium', '/premium/job/job-123'])(
        'redirects an unauthenticated user from %s',
        async (path) => {
            window.history.pushState({}, '', path);
            render(<App />);

            await waitFor(() => expect(window.location.pathname).toBe('/auth'));
            expect(screen.getByText('Authentication required')).toBeInTheDocument();
        },
    );
    it.each(['/scan', '/premium'])('opens the account collector photo flow at %s', async (path) => {
        auth.user = { userId: 'owner' };
        window.history.pushState({}, '', path);
        render(<App />);
        expect(await screen.findByText('Collector photo upload')).toBeInTheDocument();
        expect(window.location.pathname).toBe(path);
    });

});
