import { useState, useEffect } from 'react';
import { nodeApi } from '../api/nodeApi';
import { ConfigResponse, ConfigUpdateRequest } from '../types/nodeTypes';

export function useConfig() {
    const [config, setConfig] = useState<ConfigResponse | null>(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState<string | null>(null);

    const fetchConfig = async () => {
        try {
            setLoading(true);
            const data = await nodeApi.getConfig();
            setConfig(data);
            setError(null);
        } catch {
            setError('Failed to load config');
        } finally {
            setLoading(false);
        }
    };

    const updateConfig = async (updates: ConfigUpdateRequest) => {
        try {
            const data = await nodeApi.updateConfig(updates);
            setConfig(data);
            return true;
        } catch {
            setError('Failed to update config');
            return false;
        }
    };

    useEffect(() => {
        fetchConfig();
    }, []);

    return { config, loading, error, updateConfig, refresh: fetchConfig };
}
