// The per-account switch (alpha plan M2.9). The bars, the rail, the tabs and the route guard all ask
// for it on every page, so the answer is fetched once per account and shared.
import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { forgetAccountCapabilities, useAccountCapabilities } from './useAccountCapabilities';
import { authFetchJson } from '../api/apiClient';

const auth = vi.hoisted(() => ({ user: null as { userId: string } | null }));
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: auth.user }) }));
vi.mock('../api/apiClient', () => ({ authFetchJson: vi.fn() }));

function Asker({ name }: { name: string }) {
    return <p>{name}: {useAccountCapabilities().dealerImport ? 'on' : 'off'}</p>;
}

beforeEach(() => { vi.clearAllMocks(); forgetAccountCapabilities(); auth.user = { userId: 'rob' }; });

describe('the per-account switch', () => {
    it('is asked for once however many parts of the page use it', async () => {
        vi.mocked(authFetchJson).mockResolvedValue({ dealer_import: true } as never);
        render(<><Asker name="bar" /><Asker name="rail" /><Asker name="tabs" /></>);
        expect(await screen.findByText('tabs: on')).toBeInTheDocument();
        expect(screen.getByText('bar: on')).toBeInTheDocument();
        expect(authFetchJson).toHaveBeenCalledTimes(1);
        expect(authFetchJson).toHaveBeenCalledWith('/account-settings/capabilities');
    });

    it('is off until the server says otherwise, and off when it says no', async () => {
        vi.mocked(authFetchJson).mockResolvedValue({ dealer_import: false } as never);
        render(<Asker name="bar" />);
        expect(screen.getByText('bar: off')).toBeInTheDocument();
        await waitFor(() => expect(authFetchJson).toHaveBeenCalledTimes(1));
        expect(screen.getByText('bar: off')).toBeInTheDocument();
    });

    it('is asked for again for a different account, and one account\'s answer is not the other\'s', async () => {
        vi.mocked(authFetchJson).mockResolvedValueOnce({ dealer_import: true } as never).mockResolvedValueOnce({ dealer_import: false } as never);
        const page = render(<Asker name="bar" />);
        expect(await screen.findByText('bar: on')).toBeInTheDocument();
        auth.user = { userId: 'tester' };
        page.rerender(<Asker name="bar" />);
        await waitFor(() => expect(authFetchJson).toHaveBeenCalledTimes(2));
        expect(screen.getByText('bar: off')).toBeInTheDocument();
    });

    it('does not keep a failed request: the next part to ask tries again', async () => {
        vi.mocked(authFetchJson).mockRejectedValueOnce(new Error('Failed to fetch')).mockResolvedValue({ dealer_import: true } as never);
        const first = render(<Asker name="bar" />);
        await waitFor(() => expect(authFetchJson).toHaveBeenCalledTimes(1));
        expect(screen.getByText('bar: off')).toBeInTheDocument();
        first.unmount();
        render(<Asker name="rail" />);
        expect(await screen.findByText('rail: on')).toBeInTheDocument();
        expect(authFetchJson).toHaveBeenCalledTimes(2);
    });

    // Alpha plan M2.11: the one support address comes with the same answer, so it costs no request.
    it('shares the support address from the same single request', async () => {
        function Address() { return <p>write to: {useAccountCapabilities().supportEmail ?? 'nobody'}</p>; }
        vi.mocked(authFetchJson).mockResolvedValue({ dealer_import: false, support_email: 'help@gradecast.example' } as never);
        render(<><Asker name="bar" /><Address /></>);
        expect(await screen.findByText('write to: help@gradecast.example')).toBeInTheDocument();
        expect(screen.getByText('bar: off')).toBeInTheDocument();
        expect(authFetchJson).toHaveBeenCalledTimes(1);
    });

    it('has no support address when the server sends none', async () => {
        function Address() { return <p>write to: {useAccountCapabilities().supportEmail ?? 'nobody'}</p>; }
        vi.mocked(authFetchJson).mockResolvedValue({ dealer_import: true, support_email: null } as never);
        render(<><Asker name="bar" /><Address /></>);
        expect(await screen.findByText('bar: on')).toBeInTheDocument();
        expect(screen.getByText('write to: nobody')).toBeInTheDocument();
    });

    it('asks nothing for a signed-out visitor', () => {
        auth.user = null;
        render(<Asker name="bar" />);
        expect(screen.getByText('bar: off')).toBeInTheDocument();
        expect(authFetchJson).not.toHaveBeenCalled();
    });
});
