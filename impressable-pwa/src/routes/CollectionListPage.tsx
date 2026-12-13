import { useEffect, useState, useRef } from 'react';
import { toast } from 'sonner';
import { useCollection } from '../hooks/useCollection';
import { Link } from 'react-router-dom';
import { collectionApi } from '../api/collectionApi';
import { downloadBlob } from '../utils/download';
import { parseCollectionCsv, ParsedImportRow } from '../utils/collectionImport';
import { parseClzCsv, clzRowToCollectionItem } from '../utils/clzImport';
import { CollectionImportPreview } from '../components/CollectionImportPreview';
import { useAuth } from '../contexts/AuthContext';
import { CollectionNav } from '../components/CollectionNav';
import { addToInventory } from '../storage/collectionWorkflowDB';
import { useAccountCapabilities } from '../hooks/useAccountCapabilities';
import { deleteCollectionItem, deleteCollectionItems, restoreComics } from '../storage/collectionDB';
import { Button, Modal } from '../components/UI';
import { announceRecentlyDeletedChange } from '../hooks/useRecentlyDeleted';
import type { CollectionItem } from '../types/collection';
import { KeyIssueCredit, KeyIssueTags } from '../components/KeyIssueTags';
import { marketValueApi, type MarketValueList } from '../api/marketValueApi';
import { CoverThumb } from '../components/CoverThumb';

export function CollectionListPage() {
    return <CollectionCopies />;
}

/** Backwards-compatible alias for older imports. */
export const CollectionPage = CollectionListPage;

function CollectionCopies() {
    const { user } = useAuth();
    const { items, loading, error, refresh, addItem, saveEdit, retryEdit, retryAll, discardEdit } = useCollection(user?.userId);
    const [importRows, setImportRows] = useState<ParsedImportRow[] | null>(null);
    const [importType, setImportType] = useState<'collection' | 'clz' | null>(null);
    const [inventoryAdded, setInventoryAdded] = useState<Set<string>>(new Set());
    // Listing drafts (Inventory) and sell-or-press advice are not part of the alpha (M2.9): with the dealer switch only.
    const { dealerImport } = useAccountCapabilities();
    const [editingPriceId, setEditingPriceId] = useState<string | null>(null);
    const [editPrice, setEditPrice] = useState('');
    const [sending, setSending] = useState(false);
    const [exporting, setExporting] = useState(false);
    const fileInputRef = useRef<HTMLInputElement>(null);
    const [selected, setSelected] = useState<Set<string>>(new Set());
    const [confirmBulk, setConfirmBulk] = useState(false);
    const [bulkBusy, setBulkBusy] = useState(false);

    // Prices are off for the alpha (M2.8): the only money here is what the owner typed. No estimated
    // value, gain or loss is shown, whatever a row in this browser still carries.
    const totalInvested = items.reduce((sum, item) => sum + (item.purchasePrice || 0), 0);
    // The one exception: PriceCharting's value, for accounts the node lists (null for every other
    // account, and then there is no Value column). The value is the average of the published grade
    // below and above the comic's locked grade; the comic's page shows all three.
    const [marketValues, setMarketValues] = useState<MarketValueList | null>(null);
    useEffect(() => {
        let live = true;
        void marketValueApi.list().then(values => { if (live) setMarketValues(values); });
        return () => { live = false; };
    }, [items.length]);

    // A delete is immediate and recoverable: 10 seconds to Undo here, then 30 days in Recently deleted.
    const handleDelete = async (item: CollectionItem) => {
        try {
            await deleteCollectionItem(item.id, user?.userId);
            await refresh();
            announceRecentlyDeletedChange();
            toast(`${item.issue} deleted`, {
                duration: 10_000,
                action: {
                    label: 'Undo',
                    onClick: () => {
                        void restoreComics([item.id], user?.userId)
                            .then(async results => {
                                await refresh(); announceRecentlyDeletedChange();
                                toast.success(`Restored ${item.issue}${results[item.id]?.possibleDuplicate ? ' · possible duplicate' : ''}`);
                            })
                            .catch(() => toast.error(`Couldn't restore ${item.issue}. Find it in Recently deleted.`));
                    },
                },
            });
        } catch (err) {
            toast.error(err instanceof Error ? err.message : `Couldn't delete ${item.issue}`);
        }
    };

    // Selection is memory-only (not in the URL) and is cleared after any action.
    const pickedItems = items.filter(item => selected.has(item.id));
    const allSelected = items.length > 0 && items.every(item => selected.has(item.id));
    const toggleOne = (id: string) => setSelected(prev => { const next = new Set(prev); if (next.has(id)) next.delete(id); else next.add(id); return next; });
    const toggleAll = () => setSelected(allSelected ? new Set() : new Set(items.map(item => item.id)));

    // One row deletes at once; two or more ask first. Either way: 10 seconds to Undo, then 30 days in Recently deleted.
    const startBulkDelete = () => {
        if (pickedItems.length === 1) void handleDeleteMany(pickedItems);
        else if (pickedItems.length > 1) setConfirmBulk(true);
    };

    const handleDeleteMany = async (picked: CollectionItem[]) => {
        setConfirmBulk(false);
        setBulkBusy(true);
        try {
            const result = await deleteCollectionItems(picked.map(item => item.id), user?.userId);
            setSelected(new Set());
            await refresh();
            announceRecentlyDeletedChange();
            const gone = picked.filter(item => result.deleted.includes(item.id));
            if (!gone.length) { toast.error("Couldn't delete the selected comics"); return; }
            const names = gone.length === 1 ? gone[0].issue
                : `${gone.length} comics deleted · ${gone.slice(0, 2).map(item => item.issue).join(', ')}${gone.length > 2 ? ` +${gone.length - 2} more` : ''}`;
            toast(gone.length === 1 ? `${names} deleted` : names, {
                duration: 10_000,
                action: {
                    label: 'Undo',
                    onClick: () => {
                        void restoreComics(gone.map(item => item.id), user?.userId)
                            .then(async results => {
                                await refresh(); announceRecentlyDeletedChange();
                                const back = gone.filter(item => results[item.id]?.restored).length;
                                const dupes = gone.filter(item => results[item.id]?.possibleDuplicate).length;
                                const note = !dupes ? '' : gone.length === 1 ? ' · possible duplicate' : ` · ${dupes} possible ${dupes === 1 ? 'duplicate' : 'duplicates'}`;
                                toast.success((back === gone.length ? `Restored ${gone.length === 1 ? gone[0].issue : `${back} comics`}` : `Restored ${back} of ${gone.length} comics`) + note);
                            })
                            .catch(() => toast.error("Couldn't restore. Find them in Recently deleted."));
                    },
                },
            });
            if (result.skipped.length) toast.error(`${result.skipped.length} could not be deleted`);
        } catch (err) {
            toast.error(err instanceof Error ? err.message : "Couldn't delete the selected comics");
        } finally {
            setBulkBusy(false);
        }
    };

    // The export is made by the server from the whole collection, not from the rows loaded here (G20).
    const handleExport = async (format: 'csv' | 'json') => {
        setExporting(true);
        try {
            const file = await collectionApi.exportFile(format);
            downloadBlob(file.filename, file.blob);
        } catch {
            toast.error('The export could not be made. Check your connection and try again.');
        } finally {
            setExporting(false);
        }
    };
    const handleExportCsv = () => void handleExport('csv');
    const handleExportJson = () => void handleExport('json');

    const handleImportClick = () => {
        setImportType('collection');
        fileInputRef.current?.click();
    };

    const handleClzImportClick = () => {
        setImportType('clz');
        fileInputRef.current?.click();
    };

    const handleFileSelect = (event: React.ChangeEvent<HTMLInputElement>) => {
        const file = event.target.files?.[0];
        if (!file) return;

        const reader = new FileReader();
        reader.onload = (e) => {
            const csvContent = e.target?.result as string;

            if (importType === 'clz') {
                // Parse CLZ CSV and convert to ParsedImportRow format
                const clzParsed = parseClzCsv(csvContent);
                const converted: ParsedImportRow[] = clzParsed.map(row => ({
                    rowNumber: row.rowNumber,
                    raw: row.raw,
                    item: row.item ? clzRowToCollectionItem(row) : null,
                    errors: row.errors
                }));
                setImportRows(converted);
            } else {
                // Parse collection CSV
                const parsed = parseCollectionCsv(csvContent);
                setImportRows(parsed);
            }
        };
        reader.readAsText(file);

        // Reset input so same file can be selected again
        event.target.value = '';
    };

    const handleImportConfirm = async (validItems: CollectionItem[]) => {
        let imported = 0;
        let duplicates = 0;
        let internalDups = 0;
        let failed = 0;

        // Track which items we've already tried to import (internal duplicates)
        const seen = new Set<string>();

        for (const item of validItems) {
            // Create a key for internal duplicate detection
            const key = `${item.issue}|${item.currentGrade}|${item.potentialGrade}`;

            if (seen.has(key)) {
                // Internal duplicate (same item appears twice in import file)
                internalDups++;
                continue;
            }
            seen.add(key);

            const result = await addItem(item);
            if (result.success) {
                imported++;
            } else if (result.message?.includes('already in collection')) {
                duplicates++;
            } else {
                failed++;
            }
        }

        // Set status message with clearer breakdown
        const messages: string[] = [];
        if (imported > 0) messages.push(`${imported} imported`);
        if (duplicates > 0) messages.push(`${duplicates} skipped (already in collection)`);
        if (internalDups > 0) messages.push(`${internalDups} skipped (duplicates in file)`);
        if (failed > 0) messages.push(`${failed} failed`);

        const message = messages.join(', ') || 'No items imported';
        if (failed > 0) {
            toast.error(message);
        } else if (imported > 0) {
            toast.success(message);
        } else {
            toast.info(message);
        }
        setImportRows(null);
    };

    const handleImportCancel = () => {
        setImportRows(null);
    };

    const handleAddToInventory = async (item: CollectionItem) => {
        if (!user) { toast.error('Sign in to add to inventory'); return; }
        try {
            await addToInventory(user.userId, item);
            setInventoryAdded(previous => new Set([...previous, item.id]));
            toast.success('Added to local inventory. Prepare your listing from Collection → Inventory.');
        } catch { toast.error('Could not save to local inventory'); }
    };

    const handlePriceEditClick = (item: CollectionItem) => {
        setEditingPriceId(item.id);
        setEditPrice(item.purchasePrice?.toString() || '');
    };

    // What you paid is saved on the server. If it does not get there, the row says so and keeps it (G6).
    const handleSavePriceEdit = async () => {
        if (!editingPriceId) return;
        const typed = editPrice.trim();
        const priceValue = typed === '' ? null : Number(typed);
        if (priceValue !== null && (!Number.isFinite(priceValue) || priceValue < 0)) {
            toast.error('Enter the price as a number, for example 12.50');
            return;
        }
        setSending(true);
        try {
            const result = await saveEdit(editingPriceId, { purchasePrice: priceValue });
            if (result.saved) toast.success('Saved');
            else toast.error(`Not saved. ${result.error ?? ''}`.trim());
            setEditingPriceId(null);
        } catch (err) {
            toast.error(err instanceof Error ? `Not saved. ${err.message}` : 'Not saved.');
        } finally {
            setSending(false);
        }
    };

    const unsaved = items.filter(item => item.pendingEdit);
    const canRetry = unsaved.some(item => !item.pendingEdit?.refused);
    const handleRetry = async (item: CollectionItem) => {
        setSending(true);
        try {
            const result = await retryEdit(item.id);
            if (result.saved) toast.success(`Saved ${item.issue}`);
            else toast.error(`Not saved. ${result.error ?? ''}`.trim());
        } catch (err) {
            toast.error(err instanceof Error ? err.message : 'Not saved.');
        } finally {
            setSending(false);
        }
    };
    const handleRetryAll = async () => {
        setSending(true);
        try {
            const result = await retryAll();
            if (result.failed) toast.error(`${result.failed} still not saved. They are kept on this device.`);
            else if (result.saved) toast.success(result.saved === 1 ? 'Saved 1 change' : `Saved ${result.saved} changes`);
        } catch (err) {
            toast.error(err instanceof Error ? err.message : 'Not saved.');
        } finally {
            setSending(false);
        }
    };

    const handleCancelPriceEdit = () => {
        setEditingPriceId(null);
    };

    if (loading) {
        return (
            <div className="cg-routes-collectionpage-1" >
                <div className="cg-routes-collectionpage-2" >Loading collection...</div>
            </div>
        );
    }

    if (error) {
        return (
            <div className="cg-routes-collectionpage-3" >
                <div className="cg-routes-collectionpage-4" >Error: {error}</div>
                <button
                    onClick={refresh}
                    className="cg-routes-collectionpage-5"
                >
                    Retry
                </button>
            </div>
        );
    }

    if (items.length === 0) {
        return (
            <div className="cg-routes-collectionpage-6" >
                <CollectionNav />
                <div className="cg-routes-collectionpage-7" >
                    <h1 className="cg-routes-collectionpage-8" >Collection</h1>

                    {/* Export Buttons - Allow export even when empty */}
                    <div className="cg-routes-collectionpage-9" >
                        <button
                            onClick={handleExportCsv}
                            disabled={exporting}
                            className="cg-routes-collectionpage-10"
                            title="Download collection as CSV"
                        >
                            Export CSV
                        </button>
                        <button
                            onClick={handleExportJson}
                            disabled={exporting}
                            className="cg-routes-collectionpage-11"
                            title="Download collection as JSON"
                        >
                            Export JSON
                        </button>
                        <button
                            onClick={handleImportClick}
                            className="cg-routes-collectionpage-12"
                            title="Import collection from CSV"
                        >
                            Import CSV
                        </button>
                        <button
                            onClick={handleClzImportClick}
                            className="cg-routes-collectionpage-13"
                            title="Import collection from CLZ Comics CSV"
                        >
                            Import CLZ CSV
                        </button>
                    </div>
                </div>
                <div className="cg-routes-collectionpage-14" >
                    <div className="cg-routes-collectionpage-15" >
                        No collection copies saved.
                    </div>
                    <div className="cg-routes-collectionpage-16" >
                        Completed audits are automatically added to your collection.
                    </div>
                    <Link
                        to="/audit-queue"
                        className="cg-routes-collectionpage-17"
                    >
                        Open audit queue
                    </Link>
                </div>
            </div>
        );
    }

    return (
        <div className="cg-routes-collectionpage-18" >
            <CollectionNav />
            <div className="cg-routes-collectionpage-19" >
                <h1 className="cg-routes-collectionpage-20" >Collection</h1>

                {/* Export Buttons */}
                <div className="cg-routes-collectionpage-21" >
                    <button
                        onClick={handleExportCsv}
                        disabled={exporting}
                        className="cg-routes-collectionpage-22"
                        title="Download collection as CSV"
                    >
                        Export CSV
                    </button>
                    <button
                        onClick={handleExportJson}
                        disabled={exporting}
                        className="cg-routes-collectionpage-23"
                        title="Download collection as JSON"
                    >
                        Export JSON
                    </button>
                </div>
            </div>

            {/* Summary Bar - GoCollect style */}
            <div className="cg-routes-collectionpage-24" >
                <SummaryCard label="Total Books" value={items.length} />
                <SummaryCard label="Total Invested" value={`$${totalInvested.toFixed(2)}`} />
            </div>

            {unsaved.length > 0 && (
                <div className="collection-unsaved-notice" role="status" aria-label="Changes not saved">
                    <span>{unsaved.length === 1 ? '1 change is not saved yet. It is kept on this device.'
                        : `${unsaved.length} changes are not saved yet. They are kept on this device.`}</span>
                    {canRetry && <button type="button" disabled={sending} onClick={() => void handleRetryAll()}>Retry now</button>}
                </div>
            )}

            {pickedItems.length > 0 && (
                <div className="collection-batch-bar" role="region" aria-label="Selected comics">
                    <span>{pickedItems.length} selected</span>
                    <Button size="sm" variant="outline" className="collection-batch-bar__delete" disabled={bulkBusy} onClick={startBulkDelete}>
                        Delete{pickedItems.length > 1 ? '…' : ''}
                    </Button>
                    <button type="button" className="collection-batch-bar__clear" onClick={() => setSelected(new Set())}>Clear</button>
                </div>
            )}

            {/* Collection Table */}
            <div className="cg-routes-collectionpage-25" >
                <table className="cg-routes-collectionpage-26" >
                    <thead>
                        <tr className="cg-routes-collectionpage-27" >
                            <th className="collection-select-cell"><input type="checkbox" aria-label="Select all" checked={allSelected} onChange={toggleAll} /></th>
                            <th className="cg-routes-collectionpage-28" >Cover</th>
                            <th className="cg-routes-collectionpage-29" >Issue</th>
                            <th className="cg-routes-collectionpage-30" >Grades</th>
                            <th className="cg-routes-collectionpage-31" >Paid</th>
                            {marketValues && <th className="collection-value-cell" title="PriceCharting: the average of the published grade below and above the locked grade">Value</th>}
                            {dealerImport && <th className="cg-routes-collectionpage-34" >Recommendation</th>}
                            <th className="cg-routes-collectionpage-35" >Date Added</th>
                            <th className="cg-routes-collectionpage-36" >Actions</th>
                        </tr>
                    </thead>
                    <tbody>
                        {items.map((item) => (
                            <tr key={item.id} className="cg-routes-collectionpage-37" >
                                <td className="collection-select-cell">
                                    <input type="checkbox" aria-label={`Select ${item.issue}`} checked={selected.has(item.id)} onChange={() => toggleOne(item.id)} />
                                </td>
                                <td className="cg-routes-collectionpage-38" >
                                    <CoverThumb itemId={item.id} issue={item.issue} image={item.images[0] ?? item.coverUrl}
                                        captured={Boolean(item.captureSubmissionId)} className="cg-routes-collectionpage-39" />
                                </td>
                                <td className="cg-routes-collectionpage-40" >
                                    <Link to={`/collection/${encodeURIComponent(item.id)}`} className="cg-routes-collectionpage-41 collection-title-link">{item.issue}</Link>
                                    <KeyIssueTags keys={item.keys} />
                                    {item.possibleDuplicate && (
                                        <span className="collection-tag collection-tag--info" title="Another comic in your collection has the same cert number.">
                                            Possible duplicate
                                        </span>
                                    )}
                                    {item.pendingEdit && (
                                        <div className="collection-unsaved">
                                            <span className="collection-tag collection-tag--warning">Not saved</span>
                                            {item.pendingEdit.refused ? <>
                                                <span className="collection-unsaved__why">{item.pendingEdit.error}</span>
                                                <button type="button" className="collection-unsaved__action" aria-label={`Discard my change to ${item.issue}`}
                                                    onClick={() => void discardEdit(item.id)}>Discard my change</button>
                                            </> : (
                                                <button type="button" className="collection-unsaved__action" aria-label={`Retry saving ${item.issue}`}
                                                    disabled={sending} onClick={() => void handleRetry(item)}>Retry</button>
                                            )}
                                        </div>
                                    )}
                                    {item.notes && <div className="cg-routes-collectionpage-42" >{item.notes}</div>}
                                </td>
                                <td className="cg-routes-collectionpage-43" >
                                    {/* The grade comes from an audit or a slab. It is not typed here: a typed grade was never saved. */}
                                    {item.previousGrade
                                        ? <div>Review in progress<br /><small>Previous grade {item.previousGrade}</small></div>
                                        : <div className="cg-routes-collectionpage-50">
                                            <span className="cg-routes-collectionpage-51">{item.currentGrade || '—'}</span>
                                            <span className="cg-routes-collectionpage-52">→</span>
                                            <span className="cg-routes-collectionpage-53">{item.potentialGrade || '—'}</span>
                                        </div>}
                                </td>
                                {/* Purchase Price (Paid) - GoCollect style inline edit */}
                                <td className="cg-routes-collectionpage-55" >
                                    {editingPriceId === item.id ? (
                                        <div className="cg-routes-collectionpage-56" >
                                            <div className="cg-routes-collectionpage-57" >
                                                <span className="cg-routes-collectionpage-58" >$</span>
                                                <input
                                                    aria-label={`Price paid for ${item.issue}`}
                                                    inputMode="decimal"
                                                    value={editPrice}
                                                    onChange={e => setEditPrice(e.target.value)}
                                                    onKeyDown={e => {
                                                        if (e.key === 'Enter') void handleSavePriceEdit();
                                                        if (e.key === 'Escape') handleCancelPriceEdit();
                                                    }}
                                                    className="cg-routes-collectionpage-59"
                                                    placeholder="0.00"
                                                    autoFocus
                                                />
                                            </div>
                                            <div className="cg-routes-collectionpage-61" >
                                                <button onClick={() => void handleSavePriceEdit()} disabled={sending} className="cg-routes-collectionpage-62" >Save</button>
                                                <button onClick={handleCancelPriceEdit} className="cg-routes-collectionpage-63" >Cancel</button>
                                            </div>
                                        </div>
                                    ) : (
                                        <div
                                            onClick={() => handlePriceEditClick(item)}
                                            className="cg-routes-collectionpage-64"
                                            onMouseEnter={e => {
                                                e.currentTarget.style.backgroundColor = 'var(--color-surface-2)';
                                                e.currentTarget.style.borderColor = 'var(--color-border-dark)';
                                            }}
                                            onMouseLeave={e => {
                                                e.currentTarget.style.backgroundColor = 'transparent';
                                                e.currentTarget.style.borderColor = 'transparent';
                                            }}
                                            title="Click to edit purchase info"
                                        >
                                            {item.purchasePrice !== undefined ? (
                                                <div className="cg-routes-collectionpage-65" >
                                                    <span className="cg-routes-collectionpage-66" >${item.purchasePrice.toFixed(2)}</span>
                                                </div>
                                            ) : (
                                                <span className="cg-routes-collectionpage-68" >+ Add</span>
                                            )}
                                        </div>
                                    )}
                                </td>
                                {marketValues && <td className="collection-value-cell">
                                    {item.previousGrade ? '—' : marketValues.values[item.id]
                                        ? <span title={`PriceCharting, average of ${marketValues.values[item.id].low_grade} and ${marketValues.values[item.id].high_grade}`}>
                                            ${marketValues.values[item.id].average.toFixed(2)}</span>
                                        : marketValues.noPrice[item.id]
                                        ? <span title={`No PriceCharting price within 1 point of ${marketValues.noPrice[item.id].grade} (nearest ${marketValues.noPrice[item.id].nearest_grade})`}>No price</span>
                                        : item.currentGrade
                                            ? <Link to={`/collection/${encodeURIComponent(item.id)}`} className="collection-value-cell__find">Find value</Link>
                                            : '—'}
                                </td>}
                                {dealerImport && <td className="cg-routes-collectionpage-72" >
                                    <RecommendationBadge recommendation={item.recommendation} />
                                </td>}
                                <td className="cg-routes-collectionpage-73" >
                                    {new Date(item.dateAdded).toLocaleDateString()}
                                </td>
                                <td className="cg-routes-collectionpage-74" >
                                    {dealerImport && <button
                                        onClick={() => void handleAddToInventory(item)}
                                        disabled={inventoryAdded.has(item.id)}
                                        className="cg-routes-collectionpage-75"
                                        title="Keep this book in your collection and add it to local inventory"
                                    >
                                        {inventoryAdded.has(item.id) ? 'Added to inventory' : 'Add to inventory'}
                                    </button>}
                                    <button type="button" className="collection-delete-btn" onClick={() => void handleDelete(item)}>
                                        Delete
                                    </button>
                                </td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            </div>
            {items.some(item => item.keys?.length) && <KeyIssueCredit />}



            {/* Hidden File Input */}
            <input
                ref={fileInputRef}
                type="file"
                accept=".csv,text/csv"
                className="cg-routes-collectionpage-76"
                onChange={handleFileSelect}
            />



            {/* Import Preview Dialog */}
            {importRows && (
                <CollectionImportPreview
                    rows={importRows}
                    onConfirm={handleImportConfirm}
                    onCancel={handleImportCancel}
                />
            )}

            <Modal isOpen={confirmBulk} onClose={() => setConfirmBulk(false)} title={`Delete ${pickedItems.length} comics?`} size="sm"
                footer={<>
                    <button type="button" className="collection-batch-bar__cancel" onClick={() => setConfirmBulk(false)}>Cancel</button>
                    <Button variant="danger" onClick={() => void handleDeleteMany(pickedItems)}>Delete {pickedItems.length} comics</Button>
                </>}>
                <p>You can undo for 10 seconds, or restore from Recently deleted for 30 days.</p>
                <ul className="collection-batch-bar__list">
                    {pickedItems.slice(0, 5).map(item => <li key={item.id}>{item.issue}</li>)}
                    {pickedItems.length > 5 && <li>+ {pickedItems.length - 5} more</li>}
                </ul>
            </Modal>

        </div>
    );
}

function SummaryCard({ label, value }: { label: string, value: string | number }) {
    return (
        <div className="cg-routes-collectionpage-77" >
            <div className="cg-routes-collectionpage-78" >{label}</div>
            <div className="cg-routes-collectionpage-79" >{value}</div>
        </div>
    );
}

function RecommendationBadge({ recommendation }: { recommendation: string }) {
    let bg = 'var(--color-surface-2)';
    let color = 'var(--accent-blue)';

    if (recommendation === 'slab_candidate') {
        bg = 'color-mix(in srgb, var(--color-success) 20%, transparent)';
        color = 'var(--color-success)';
    } else if (recommendation === 'bulk_bin') {
        bg = 'color-mix(in srgb, var(--color-danger) 20%, transparent)';
        color = 'var(--color-danger)';
    } else if (recommendation === 'list_raw') {
        bg = 'color-mix(in srgb, var(--accent-teal) 20%, transparent)';
        color = 'var(--accent-teal-soft)';
    } else if (recommendation === 'press') {
        bg = 'color-mix(in srgb, var(--accent-yellow) 20%, transparent)';
        color = 'var(--accent-yellow)';
    }

    return (
        <span className="cg-routes-collectionpage-80" style={{ backgroundColor: bg, color: color }}>
            {recommendation.replace('_', ' ')}
        </span>
    );
}
