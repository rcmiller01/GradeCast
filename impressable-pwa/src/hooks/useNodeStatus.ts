import { useState, useEffect } from 'react';
import { nodeApi } from '../api/nodeApi';
import { HealthResponse } from '../types/nodeTypes';

export function useNodeStatus() {
    const [status, setStatus] = useState<HealthResponse | null>(null);
    const [isOnline, setIsOnline] = useState(false);
    const [checked, setChecked] = useState(false);       // true once the service has answered or failed to

    useEffect(() => {
        const poll = async () => {
            try {
                const data = await nodeApi.getHealth();
                setStatus(data);
                setIsOnline(true);
            } catch {
                setIsOnline(false);
            } finally {
                setChecked(true);
            }
        };

        poll();
        const interval = setInterval(poll, 5000);
        return () => clearInterval(interval);
    }, []);

    return { status, isOnline, checked };
}
