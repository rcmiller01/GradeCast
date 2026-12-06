import { useState, useEffect } from 'react';
import { toast } from 'sonner';
import {
    getStorageUsage,
    getStorageCounts,
    getScans,
    getAllBatchStates,
    clearScans,
    clearBatchStates,
    clearAllListingDrafts,
    clearAllData,
} from '../../db/db';
import { useAuth } from '../../contexts/AuthContext';
import { clearCollection } from '../../storage/collectionDB';
import { clearCoverBlobs } from '../../services/coverBlobStore';

type StorageUsage = Awaited<ReturnType<typeof getStorageUsage>>;
type StorageCounts = Awaited<ReturnType<typeof getStorageCounts>>;

export function CacheManagement() {
    const [usage, setUsage] = useState<StorageUsage | null>(null);

    const [counts, setCounts] = useState<StorageCounts | null>(null);

    const [loading, setLoading] = useState(false);

    // Scan history and batch states are per account: count and clear only the signed-in user's.
    const owner = useAuth().user?.userId;
    const [own, setOwn] = useState({ scans: 0, batchStates: 0 });

    const loadStats = async () => {
        try {
            const [usageData, countsData, ownScans, ownBatches] = await Promise.all([
                getStorageUsage(),
                getStorageCounts(),
                getScans(owner),
                getAllBatchStates(owner),
            ]);
            setUsage(usageData);
            setCounts(countsData);
            setOwn({ scans: ownScans.length, batchStates: ownBatches.length });
        } catch (error) {
            console.error('Failed to load storage stats:', error);
            toast.error('Failed to load storage statistics');
        }
    };

    useEffect(() => {
        loadStats();
    }, [owner]); // eslint-disable-line react-hooks/exhaustive-deps -- reload when the owner changes; loadStats is a new function on every render

    const formatBytes = (bytes: number): string => {
        if (bytes === 0) return '0 Bytes';
        const k = 1024;
        const sizes = ['Bytes', 'KB', 'MB', 'GB'];
        const i = Math.floor(Math.log(bytes) / Math.log(k));
        return Math.round(bytes / Math.pow(k, i) * 100) / 100 + ' ' + sizes[i];
    };

    const handleClearStore = async (
        storeName: string,
        clearFn: () => Promise<void>
    ) => {
        const confirmed = window.confirm(
            `Are you sure you want to clear all ${storeName}? This cannot be undone.`
        );
        if (!confirmed) return;

        setLoading(true);
        try {
            await clearFn();
            toast.success(`${storeName} cleared successfully`);
            await loadStats();
        } catch (error) {
            console.error(`Failed to clear ${storeName}:`, error);
            toast.error(`Failed to clear ${storeName}`);
        } finally {
            setLoading(false);
        }
    };

    const handleClearAll = async () => {
        const confirmed = window.confirm(
            'Are you sure you want to clear ALL data? This will delete:\n' +
            '- All scan history\n' +
            '- All batch states\n' +
            '- Your collection\n' +
            '- All listing drafts\n' +
            '- Premium job cache\n' +
            '- Audit workspaces and sync queues\n\n' +
            '- Cover import image cache\n\n' +
            'This cannot be undone!'
        );
        if (!confirmed) return;

        const doubleConfirm = window.confirm(
            'Final confirmation: Delete everything?'
        );
        if (!doubleConfirm) return;

        setLoading(true);
        try {
            await clearCoverBlobs();
            await clearAllData();
            await clearCollection();
            toast.success('All data cleared successfully');
            await loadStats();
        } catch (error) {
            console.error('Failed to clear all data:', error);
            toast.error('Failed to clear all data');
        } finally {
            setLoading(false);
        }
    };

    if (!usage || !counts) {
        return <div className="cg-components-settings-cachemanagement-1" >Loading storage statistics...</div>;
    }

    return (
        <div
            className="cg-components-settings-cachemanagement-2"
        >
            <h3 className="cg-components-settings-cachemanagement-3" >
                Storage & Cache Management
            </h3>

            {/* Storage Overview */}
            <div
                className="cg-components-settings-cachemanagement-4"
            >
                <div className="cg-components-settings-cachemanagement-5" >
                    Total Storage Used: {formatBytes(usage.total)}
                </div>
                <div className="cg-components-settings-cachemanagement-6" >
                    <div>Scan History: {formatBytes(usage.scans)} ({counts.scans} items)</div>
                    <div>Batch States: {formatBytes(usage.batchStates)} ({counts.batchStates} items)</div>
                    <div>Collection: {formatBytes(usage.collection)} ({counts.collection} items)</div>
                    <div>Listing Drafts: {formatBytes(usage.listingDrafts)} ({counts.listingDrafts} items)</div>
                    <div>Premium Jobs: {formatBytes(usage.premiumJobs)} ({counts.premiumJobs} items)</div>
                    <div>
                        Cover Import Images: {formatBytes(usage.coverBlobBytes)} ({counts.coverBlobRefs} files,{' '}
                        {formatBytes(usage.coverBlobRefs)} metadata)
                    </div>
                    <div>
                        Cover Import Queue: {formatBytes(usage.coverImport)} ({counts.coverImportBatches} batches,{' '}
                        {counts.coverImportItems} items, {counts.coverImportPairs} pairs)
                    </div>
                    <div>Catalog Cache: {formatBytes(usage.catalogCache)} ({counts.catalogCache} items)</div>
                    <div>
                        Audit Workspace: {formatBytes(usage.auditWorkspace)} ({counts.auditSessions} sessions,{' '}
                        {counts.auditProposals} proposals, {counts.auditEvents} events)
                    </div>
                    <div>Audit Sync Queue: {formatBytes(usage.auditSyncQueue)} ({counts.auditSyncQueue} items)</div>
                </div>
            </div>

            {/* Individual Clear Actions */}
            <div className="cg-components-settings-cachemanagement-7" >
                <button
                    onClick={() => handleClearStore('Scan History', () => clearScans(owner))}
                    disabled={loading || own.scans === 0}
                    className="cg-components-settings-cachemanagement-8" style={{ backgroundColor: own.scans > 0 ? 'var(--color-surface-2)' : 'var(--color-surface)', cursor: own.scans > 0 && !loading ? 'pointer' : 'not-allowed', opacity: own.scans > 0 && !loading ? 1 : 0.5 }}
                >
                    Clear Scan History ({own.scans} items)
                </button>

                <button
                    onClick={() => handleClearStore('Batch States', () => clearBatchStates(owner))}
                    disabled={loading || own.batchStates === 0}
                    className="cg-components-settings-cachemanagement-9" style={{ backgroundColor: own.batchStates > 0 ? 'var(--color-surface-2)' : 'var(--color-surface)', cursor: own.batchStates > 0 && !loading ? 'pointer' : 'not-allowed', opacity: own.batchStates > 0 && !loading ? 1 : 0.5 }}
                >
                    Clear Batch States ({own.batchStates} items)
                </button>

                <button
                    onClick={() => handleClearStore('Collection', clearCollection)}
                    disabled={loading || counts.collection === 0}
                    className="cg-components-settings-cachemanagement-10" style={{ backgroundColor: counts.collection > 0 ? 'var(--color-surface-2)' : 'var(--color-surface)', cursor: counts.collection > 0 && !loading ? 'pointer' : 'not-allowed', opacity: counts.collection > 0 && !loading ? 1 : 0.5 }}
                >
                    Clear Collection ({counts.collection} items)
                </button>

                <button
                    onClick={() => handleClearStore('Listing Drafts', clearAllListingDrafts)}
                    disabled={loading || counts.listingDrafts === 0}
                    className="cg-components-settings-cachemanagement-11" style={{ backgroundColor: counts.listingDrafts > 0 ? 'var(--color-surface-2)' : 'var(--color-surface)', cursor: counts.listingDrafts > 0 && !loading ? 'pointer' : 'not-allowed', opacity: counts.listingDrafts > 0 && !loading ? 1 : 0.5 }}
                >
                    Clear Listing Drafts ({counts.listingDrafts} items)
                </button>

                <button
                    onClick={() => handleClearStore('Cover Import Images', async () => {
                        await clearCoverBlobs();
                    })}
                    disabled={loading || counts.coverBlobRefs === 0}
                    className="cg-components-settings-cachemanagement-12" style={{ backgroundColor: counts.coverBlobRefs > 0 ? 'var(--color-surface-2)' : 'var(--color-surface)', cursor: counts.coverBlobRefs > 0 && !loading ? 'pointer' : 'not-allowed', opacity: counts.coverBlobRefs > 0 && !loading ? 1 : 0.5 }}
                >
                    Clear Cover Import Images ({counts.coverBlobRefs} files)
                </button>
            </div>

            {/* Danger Zone */}
            <div
                className="cg-components-settings-cachemanagement-13"
            >
                <div
                    className="cg-components-settings-cachemanagement-14"
                >
                    Danger Zone
                </div>
                <button
                    onClick={handleClearAll}
                    disabled={loading}
                    className="cg-components-settings-cachemanagement-15" style={{ cursor: loading ? 'not-allowed' : 'pointer' }}
                >
                    Clear All Data
                </button>
                <div className="cg-components-settings-cachemanagement-16" >
                    This will permanently delete all local data. Use with caution.
                </div>
            </div>
        </div>
    );
}
