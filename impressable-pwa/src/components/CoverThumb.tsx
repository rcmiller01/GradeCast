// The cover thumbnail in the collection list (15 Nov). Robert, 14 Nov: "none of the images carry over".
// A comic's own image when it has one; otherwise, for a captured comic, a 160 px copy of the owner's front
// photo, asked for only once the row is on screen and freed when the row goes.
import { useEffect, useRef, useState } from 'react';
import { marketValueApi } from '../api/marketValueApi';

type Props = { itemId: string; issue: string; image?: string; captured: boolean; className?: string };

export function CoverThumb({ itemId, issue, image, captured, className }: Props) {
    const holder = useRef<HTMLSpanElement>(null);
    const wanted = !image && captured;
    const [visible, setVisible] = useState(false);
    const [photo, setPhoto] = useState<string | null>(null);

    useEffect(() => {
        if (!wanted || visible) return;
        if (typeof IntersectionObserver === 'undefined') { setVisible(true); return; }
        const watcher = new IntersectionObserver(entries => {
            if (entries.some(entry => entry.isIntersecting)) { setVisible(true); watcher.disconnect(); }
        }, { rootMargin: '200px' });
        if (holder.current) watcher.observe(holder.current);
        return () => watcher.disconnect();
    }, [wanted, visible]);

    useEffect(() => {
        if (!wanted || !visible) return;
        let live = true;
        let made: string | null = null;
        void marketValueApi.frontCover(itemId, 'thumb').then(next => {
            made = next;
            if (live) setPhoto(next); else if (next) URL.revokeObjectURL(next);
        });
        return () => { live = false; setPhoto(null); if (made) URL.revokeObjectURL(made); };
    }, [itemId, wanted, visible]);

    const src = image ?? photo;
    if (src) return <img src={src} alt={issue} className={className} loading="lazy" />;
    // Holds a comic's shape until the photo comes, so the row does not jump and the watcher has a box to see.
    return wanted ? <span ref={holder} className={className} style={{ display: 'inline-block', aspectRatio: '2 / 3' }} aria-hidden="true" /> : null;
}
