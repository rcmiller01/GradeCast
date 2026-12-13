import { useState, useEffect } from 'react';
import { nodeApi } from '../api/nodeApi';
import { strictAuthEnabled } from '../auth/authMode';
import { useAuth } from '../contexts/AuthContext';
import type { HealthResponse } from '../types/nodeTypes';

const waiting = { status: null, isOnline: false, checked: false };

export function useNodeStatus() {
    const { user, loading } = useAuth();
    const owner = loading ? undefined : user?.userId ?? (strictAuthEnabled() ? undefined : 'local');
    const [reading, setReading] = useState<{ owner: string; status: HealthResponse | null }>();

    useEffect(() => {
        setReading(undefined);
        if (!owner) return;
        let active = true;
        let retry: number | undefined;
        let request: AbortController | undefined;
        const poll = async () => {
            const controller = new AbortController();
            request = controller;
            const timeout = window.setTimeout(() => controller.abort(), 10000);
            try {
                const status = await nodeApi.getHealth(controller.signal);
                if (active) setReading({ owner, status });
            } catch (error) {
                const code = (error as { status?: number } | null)?.status;
                // Auth and session changes can stop a request before it reaches the network.
                const unavailable = controller.signal.aborted || error instanceof TypeError
                    || (typeof code === 'number' && code >= 500);
                if (active) setReading(unavailable ? { owner, status: null } : undefined);
            } finally {
                window.clearTimeout(timeout);
                if (active) retry = window.setTimeout(poll, 5000);
            }
        };
        void poll();
        return () => {
            active = false;
            window.clearTimeout(retry);
            request?.abort();
        };
    }, [owner]);

    if (!reading || reading.owner !== owner) return waiting;
    return { status: reading.status, isOnline: !!reading.status, checked: true };
}
