// The cover thumbnail in the collection list (15 Nov). Robert, 14 Nov: "none of the images carry over".
// A captured comic has no image of its own in the list, so the row asks for a small copy of the owner's
// front photo, and only once the row is on screen.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import { CoverThumb } from './CoverThumb';

const api = vi.hoisted(() => ({ frontCover: vi.fn() }));
vi.mock('../api/marketValueApi', () => ({ marketValueApi: api }));

type Watcher = { callback: IntersectionObserverCallback; target?: Element; disconnect: ReturnType<typeof vi.fn> };
let watchers: Watcher[] = [];

class FakeObserver {
    private watcher: Watcher;
    constructor(callback: IntersectionObserverCallback) {
        this.watcher = { callback, disconnect: vi.fn() };
        watchers.push(this.watcher);
    }
    observe(target: Element) { this.watcher.target = target; }
    unobserve() { /* not used */ }
    disconnect() { this.watcher.disconnect(); }
}
const comeIntoView = (watcher: Watcher) => act(() => {
    watcher.callback([{ isIntersecting: true, target: watcher.target } as IntersectionObserverEntry], {} as IntersectionObserver);
});

beforeEach(() => {
    vi.clearAllMocks();
    watchers = [];
    vi.stubGlobal('IntersectionObserver', FakeObserver);
    api.frontCover.mockResolvedValue('blob:thumb');
});
afterEach(() => { vi.unstubAllGlobals(); });

describe('the cover thumbnail in the collection list', () => {
    it('shows the comic\'s own image when it has one, and asks the node for nothing', () => {
        render(<CoverThumb itemId="c1" issue="Hulk #181" image="data:image/png;base64,AAA" captured />);
        expect(screen.getByAltText('Hulk #181')).toHaveAttribute('src', 'data:image/png;base64,AAA');
        expect(api.frontCover).not.toHaveBeenCalled();
    });

    it('waits until the row is on screen, then shows a small copy of the owner\'s front photo', async () => {
        render(<CoverThumb itemId="c1" issue="Hulk #181" captured />);
        expect(api.frontCover).not.toHaveBeenCalled();
        expect(screen.queryByRole('img')).toBeNull();
        comeIntoView(watchers[0]);
        expect(await screen.findByAltText('Hulk #181')).toHaveAttribute('src', 'blob:thumb');
        expect(api.frontCover).toHaveBeenCalledWith('c1', 'thumb');
        expect(watchers[0].disconnect).toHaveBeenCalled();
    });

    it('asks for no photo for a comic that was not captured', () => {
        render(<CoverThumb itemId="c1" issue="Hulk #181" captured={false} />);
        expect(watchers).toHaveLength(0);
        expect(api.frontCover).not.toHaveBeenCalled();
    });

    it('shows nothing when there is no photo, and frees the photo when the row goes', async () => {
        const revoke = vi.fn();
        vi.stubGlobal('URL', Object.assign(Object.create(URL), { revokeObjectURL: revoke }));
        const { unmount } = render(<CoverThumb itemId="c1" issue="Hulk #181" captured />);
        comeIntoView(watchers[0]);
        await screen.findByAltText('Hulk #181');
        unmount();
        expect(revoke).toHaveBeenCalledWith('blob:thumb');

        api.frontCover.mockResolvedValue(null);
        render(<CoverThumb itemId="c2" issue="Thor #337" captured />);
        comeIntoView(watchers[1]);
        await waitFor(() => expect(api.frontCover).toHaveBeenCalledWith('c2', 'thumb'));
        expect(screen.queryByRole('img')).toBeNull();
    });

    it('loads at once where the browser cannot tell when a row is on screen', async () => {
        vi.stubGlobal('IntersectionObserver', undefined);
        render(<CoverThumb itemId="c1" issue="Hulk #181" captured />);
        expect(await screen.findByAltText('Hulk #181')).toHaveAttribute('src', 'blob:thumb');
    });
});
