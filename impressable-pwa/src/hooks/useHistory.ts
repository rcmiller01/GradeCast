import { useState, useEffect, useCallback, useRef } from 'react';
import {
    getScans, deleteScan as dbDeleteScan, clearScans as dbClearScans, countUnownedHistory, claimUnownedHistory,
} from '../db/db';
import { AnalysisRecord } from '../types/dbTypes';
import { useAuth } from '../contexts/AuthContext';

export function useHistory() {
    const { user } = useAuth();
    const owner = user?.userId;
    const [history, setHistory] = useState<{ owner?: string; scans: AnalysisRecord[] }>({ scans: [] });
    const [loading, setLoading] = useState(true);
    const [unowned, setUnowned] = useState(0);
    const version = useRef(0);
    const loadScans = useCallback(async () => {
        const request = ++version.current;
        setLoading(true);
        try {
            const [data, legacy] = await Promise.all([getScans(owner), owner ? countUnownedHistory() : null]);
            if (request === version.current) {
                setHistory({ owner, scans: data.reverse() });
                setUnowned(legacy ? legacy.scans + legacy.batches : 0);
            }
        } catch (error) {
            console.error('Failed to load history:', error);
        } finally {
            if (request === version.current) setLoading(false);
        }
    }, [owner]);
    useEffect(() => {
        void loadScans();
        return () => { version.current++; };
    }, [loadScans]);
    const deleteScan = async (id: string) => {
        await dbDeleteScan(id, owner);
        setHistory(current => current.owner === owner
            ? { owner, scans: current.scans.filter(scan => scan.id !== id) } : current);
    };
    const clearHistory = async () => {
        await dbClearScans(owner);
        setHistory(current => current.owner === owner ? { owner, scans: [] } : current);
    };
    // Explicit only: legacy rows are never assigned to an account without the user asking.
    const claimLegacyHistory = async () => {
        const claimed = await claimUnownedHistory(owner);
        await loadScans();
        return claimed;
    };
    return {
        scans: history.owner === owner ? history.scans : [], loading, deleteScan, clearHistory, refresh: loadScans,
        unownedCount: owner ? unowned : 0, claimLegacyHistory,
    };
}
