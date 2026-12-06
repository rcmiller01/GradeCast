// The owner's own front photo of a captured comic, for the comic's page (14 Nov). Loaded with the sign-in,
// so it is an object URL, revoked when the page leaves or the comic changes.
import { useEffect, useState } from 'react';
import { marketValueApi } from '../api/marketValueApi';

export function useFrontCover(itemId: string | undefined, captured: boolean): string | null {
    const [url, setUrl] = useState<string | null>(null);
    useEffect(() => {
        if (!itemId || !captured) { setUrl(null); return; }
        let live = true;
        let made: string | null = null;
        void marketValueApi.frontCover(itemId).then(next => {
            made = next;
            if (live) setUrl(next); else if (next) URL.revokeObjectURL(next);
        });
        return () => { live = false; if (made) URL.revokeObjectURL(made); };
    }, [itemId, captured]);
    return url;
}
