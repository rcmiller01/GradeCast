import { useState, useEffect } from 'react';
import { nodeApi } from '../api/nodeApi';
import { AnnotationStyles } from '../types/nodeTypes';

/**
 * Hook to fetch and cache annotation styles (defect type → color mapping).
 * 
 * Fetches once on mount and caches in state. Non-fatal error handling:
 * if the fetch fails, the app continues with default colors.
 * 
 * @returns {object} - { styles, loading, error }
 */
export function useAnnotationStyles() {
    const [styles, setStyles] = useState<AnnotationStyles | null>(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        let isMounted = true;

        nodeApi.getAnnotationStyles()
            .then((fetchedStyles) => {
                if (!isMounted) return;
                setStyles(fetchedStyles);
                setLoading(false);
            })
            .catch((err: unknown) => {
                if (!isMounted) return;
                console.error('Failed to load annotation styles:', err);
                setError('Annotation colors unavailable, using defaults.');
                setLoading(false);
            });

        return () => {
            isMounted = false;
        };
    }, []);

    return { styles, loading, error };
}
