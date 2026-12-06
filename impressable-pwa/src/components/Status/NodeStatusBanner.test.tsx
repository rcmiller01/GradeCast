// The status pill on every page (alpha plan M2.9). It told every account "Node: Online paranoid ·
// 0.1.0": a privacy mode nobody chose and a version number that is a constant in the code. An ordinary
// account is told one thing, and only when it matters: that the service cannot be reached.
import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { NodeStatusBanner } from './NodeStatusBanner';

const state = vi.hoisted(() => ({ dealer: false, node: { status: null as { mode: string; model_version: string } | null, isOnline: false, checked: false } }));
vi.mock('../../hooks/useAccountCapabilities', () => ({ useAccountCapabilities: () => ({ dealerImport: state.dealer }) }));
vi.mock('../../hooks/useNodeStatus', () => ({ useNodeStatus: () => state.node }));

const online = { status: { mode: 'paranoid', model_version: '0.1.0' }, isOnline: true, checked: true };
const unreachable = { status: null, isOnline: false, checked: true };
const notAskedYet = { status: null, isOnline: false, checked: false };

beforeEach(() => { state.dealer = false; state.node = online; });

describe('for an ordinary account', () => {
    it('shows nothing while the service answers', () => {
        const { container } = render(<NodeStatusBanner />);
        expect(container).toBeEmptyDOMElement();
    });

    it('shows nothing before the first answer, so a page does not open on a false alarm', () => {
        state.node = notAskedYet;
        const { container } = render(<NodeStatusBanner />);
        expect(container).toBeEmptyDOMElement();
    });

    it('says in plain words when the service cannot be reached', () => {
        state.node = unreachable;
        render(<NodeStatusBanner />);
        const notice = screen.getByRole('status');
        expect(notice).toHaveTextContent('GradeCast cannot be reached right now');
        expect(notice.textContent).not.toMatch(/Node|paranoid|0\.1\.0/);
    });
});

describe('for an account with the dealer switch on', () => {
    it('keeps the node pill with its detail', () => {
        state.dealer = true;
        render(<NodeStatusBanner />);
        expect(screen.getByText('Node:')).toBeInTheDocument();
        expect(screen.getByText(/paranoid · 0\.1\.0/)).toBeInTheDocument();
    });
});
