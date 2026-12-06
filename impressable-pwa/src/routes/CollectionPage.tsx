import { useState, useRef } from 'react';
import { toast } from 'sonner';
import { useCollection } from '../hooks/useCollection';
import { Link } from 'react-router-dom';
import { mapCollectionItemToCsvRow, toCsv, toJson } from '../utils/collectionExport';
import { downloadTextFile } from '../utils/download';
import { parseCollectionCsv, ParsedImportRow } from '../utils/collectionImport';
import { parseClzCsv, clzRowToCollectionItem } from '../utils/clzImport';
import { CollectionImportPreview } from '../components/CollectionImportPreview';
import { useAuth } from '../contexts/AuthContext';
import { CollectionNav } from '../components/CollectionNav';
import { addToInventory } from '../storage/collectionWorkflowDB';
import type { CollectionItem, AcquisitionSource } from '../types/collection';
import { CompletedCaptureReviews } from '../components/CompletedCaptureReviews';

const ACQUISITION_SOURCE_LABELS: Record<AcquisitionSource, string> = {
    'purchase_lcs': 'Local Comic Shop',
    'purchase_online': 'Online (eBay, etc.)',
    'purchase_convention': 'Convention',
    'trade': 'Trade',
    'gift': 'Gift',
    'inheritance': 'Inheritance',
    'found': 'Found',
    'other': 'Other'
};

export function CollectionPage() {
    return <><CollectionCopies /><CompletedCaptureReviews /></>;
}

function CollectionCopies() {
    const { user } = useAuth();
    const { items, loading, error, refresh, addItem, updateGrade, updatePurchaseInfo } = useCollection(user?.userId);
    const [importRows, setImportRows] = useState<ParsedImportRow[] | null>(null);
    const [importType, setImportType] = useState<'collection' | 'clz' | null>(null);
    const [inventoryAdded, setInventoryAdded] = useState<Set<string>>(new Set());
    const [editingId, setEditingId] = useState<string | null>(null);
    const [editGrade, setEditGrade] = useState('');
    const [editPotential, setEditPotential] = useState('');
    const [editingPriceId, setEditingPriceId] = useState<string | null>(null);
    const [editPrice, setEditPrice] = useState('');
    const [editSource, setEditSource] = useState<AcquisitionSource>('other');
    const fileInputRef = useRef<HTMLInputElement>(null);

    const totalCurrentValue = items.reduce((sum, item) => sum + (item.roi.currentValue || 0), 0);
    const totalPotentialValue = items.reduce((sum, item) => sum + (item.roi.potentialValue || 0), 0);
    const totalInvested = items.reduce((sum, item) => sum + (item.purchasePrice || 0), 0);
    const totalGainLoss = totalCurrentValue - totalInvested;
    const gainLossPercent = totalInvested > 0 ? ((totalGainLoss / totalInvested) * 100) : 0;

    const handleExportCsv = () => {
        const csvRows = items.map(mapCollectionItemToCsvRow);
        const csvContent = toCsv(csvRows);
        downloadTextFile('collection.csv', csvContent, 'text/csv');
    };

    const handleExportJson = () => {
        const jsonContent = toJson(items);
        downloadTextFile('collection.json', jsonContent, 'application/json');
    };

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

    const handleEditClick = (item: CollectionItem) => {
        setEditingId(item.id);
        setEditGrade(item.currentGrade);
        setEditPotential(item.potentialGrade);
    };

    const handleSaveEdit = async () => {
        if (!editingId) return;

        // Basic validation
        if (!editGrade.match(/^\d+(\.\d)?$/)) {
            toast.error('Invalid grade format (e.g. 9.8)');
            return;
        }

        const result = await updateGrade(editingId, editGrade, editPotential);
        if (result.success) {
            toast.success('Grade updated');
            setEditingId(null);
        } else {
            toast.error(result.message || 'Failed to update');
        }
    };

    const handleCancelEdit = () => {
        setEditingId(null);
    };

    const handlePriceEditClick = (item: CollectionItem) => {
        setEditingPriceId(item.id);
        setEditPrice(item.purchasePrice?.toString() || '');
        setEditSource(item.acquisitionSource || 'other');
    };

    const handleSavePriceEdit = async () => {
        if (!editingPriceId) return;

        const priceValue = editPrice.trim() === '' ? undefined : parseFloat(editPrice);

        // Validate if provided
        if (priceValue !== undefined && (isNaN(priceValue) || priceValue < 0)) {
            toast.error('Invalid price (enter a positive number)');
            return;
        }

        const result = await updatePurchaseInfo(editingPriceId, priceValue, undefined, editSource);
        if (result.success) {
            toast.success('Purchase info updated');
            setEditingPriceId(null);
        } else {
            toast.error(result.message || 'Failed to update');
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
                            className="cg-routes-collectionpage-10"
                            title="Download collection as CSV"
                        >
                            Export CSV
                        </button>
                        <button
                            onClick={handleExportJson}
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
                        Completed account audits appear below. Open a completed review to save a collection copy for this browser.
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
                        className="cg-routes-collectionpage-22"
                        title="Download collection as CSV"
                    >
                        Export CSV
                    </button>
                    <button
                        onClick={handleExportJson}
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
                <SummaryCard label="Est. Current Value" value={`$${totalCurrentValue.toFixed(2)}`} />
                <GainLossCard
                    label="Gain/Loss"
                    value={totalGainLoss}
                    percent={gainLossPercent}
                />
                <SummaryCard label="Est. Potential Value" value={`$${totalPotentialValue.toFixed(2)}`} />
            </div>

            {/* Collection Table */}
            <div className="cg-routes-collectionpage-25" >
                <table className="cg-routes-collectionpage-26" >
                    <thead>
                        <tr className="cg-routes-collectionpage-27" >
                            <th className="cg-routes-collectionpage-28" >Cover</th>
                            <th className="cg-routes-collectionpage-29" >Issue</th>
                            <th className="cg-routes-collectionpage-30" >Grades</th>
                            <th className="cg-routes-collectionpage-31" >Paid</th>
                            <th className="cg-routes-collectionpage-32" >FMV</th>
                            <th className="cg-routes-collectionpage-33" >Gain/Loss</th>
                            <th className="cg-routes-collectionpage-34" >Recommendation</th>
                            <th className="cg-routes-collectionpage-35" >Date Added</th>
                            <th className="cg-routes-collectionpage-36" >Actions</th>
                        </tr>
                    </thead>
                    <tbody>
                        {items.map((item) => (
                            <tr key={item.id} className="cg-routes-collectionpage-37" >
                                <td className="cg-routes-collectionpage-38" >
                                    {item.images[0] && (
                                        <img
                                            src={item.images[0]}
                                            alt={item.issue}
                                            className="cg-routes-collectionpage-39"
                                        />
                                    )}
                                </td>
                                <td className="cg-routes-collectionpage-40" >
                                    <div className="cg-routes-collectionpage-41" >{item.issue}</div>
                                    {item.notes && <div className="cg-routes-collectionpage-42" >{item.notes}</div>}
                                </td>
                                <td className="cg-routes-collectionpage-43" >
                                    {editingId === item.id ? (
                                        <div className="cg-routes-collectionpage-44" >
                                            <input
                                                value={editGrade}
                                                onChange={e => setEditGrade(e.target.value)}
                                                className="cg-routes-collectionpage-45"
                                            />
                                            <input
                                                value={editPotential}
                                                onChange={e => setEditPotential(e.target.value)}
                                                className="cg-routes-collectionpage-46"
                                                placeholder="Pot."
                                            />
                                            <div className="cg-routes-collectionpage-47" >
                                                <button onClick={handleSaveEdit} className="cg-routes-collectionpage-48" >Save</button>
                                                <button onClick={handleCancelEdit} className="cg-routes-collectionpage-49" >X</button>
                                            </div>
                                        </div>
                                    ) : (
                                        <div className="cg-routes-collectionpage-50" >
                                            <span className="cg-routes-collectionpage-51" >{item.currentGrade}</span>
                                            <span className="cg-routes-collectionpage-52" >→</span>
                                            <span className="cg-routes-collectionpage-53" >{item.potentialGrade}</span>
                                            <button
                                                onClick={() => handleEditClick(item)}
                                                className="cg-routes-collectionpage-54"
                                                title="Edit Grade"
                                            >
                                                ✎
                                            </button>
                                        </div>
                                    )}
                                </td>
                                {/* Purchase Price (Paid) - GoCollect style inline edit */}
                                <td className="cg-routes-collectionpage-55" >
                                    {editingPriceId === item.id ? (
                                        <div className="cg-routes-collectionpage-56" >
                                            <div className="cg-routes-collectionpage-57" >
                                                <span className="cg-routes-collectionpage-58" >$</span>
                                                <input
                                                    value={editPrice}
                                                    onChange={e => setEditPrice(e.target.value)}
                                                    onKeyDown={e => {
                                                        if (e.key === 'Enter') handleSavePriceEdit();
                                                        if (e.key === 'Escape') handleCancelPriceEdit();
                                                    }}
                                                    className="cg-routes-collectionpage-59"
                                                    placeholder="0.00"
                                                    autoFocus
                                                />
                                            </div>
                                            <select
                                                value={editSource}
                                                onChange={e => setEditSource(e.target.value as AcquisitionSource)}
                                                className="cg-routes-collectionpage-60"
                                            >
                                                {Object.entries(ACQUISITION_SOURCE_LABELS).map(([value, label]) => (
                                                    <option key={value} value={value}>{label}</option>
                                                ))}
                                            </select>
                                            <div className="cg-routes-collectionpage-61" >
                                                <button onClick={handleSavePriceEdit} className="cg-routes-collectionpage-62" >Save</button>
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
                                                    {item.acquisitionSource && item.acquisitionSource !== 'other' && (
                                                        <span className="cg-routes-collectionpage-67" >
                                                            {ACQUISITION_SOURCE_LABELS[item.acquisitionSource]}
                                                        </span>
                                                    )}
                                                </div>
                                            ) : (
                                                <span className="cg-routes-collectionpage-68" >+ Add</span>
                                            )}
                                        </div>
                                    )}
                                </td>
                                {/* FMV (Fair Market Value) */}
                                <td className="cg-routes-collectionpage-69" >
                                    <div className="cg-routes-collectionpage-70" >
                                        ${(item.roi.currentValue || 0).toFixed(2)}
                                    </div>
                                </td>
                                {/* Gain/Loss per item */}
                                <td className="cg-routes-collectionpage-71" >
                                    <ItemGainLoss purchasePrice={item.purchasePrice} currentValue={item.roi.currentValue} />
                                </td>
                                <td className="cg-routes-collectionpage-72" >
                                    <RecommendationBadge recommendation={item.recommendation} />
                                </td>
                                <td className="cg-routes-collectionpage-73" >
                                    {new Date(item.dateAdded).toLocaleDateString()}
                                </td>
                                <td className="cg-routes-collectionpage-74" >
                                    <button
                                        onClick={() => void handleAddToInventory(item)}
                                        disabled={inventoryAdded.has(item.id)}
                                        className="cg-routes-collectionpage-75"
                                        title="Keep this book in your collection and add it to local inventory"
                                    >
                                        {inventoryAdded.has(item.id) ? 'Added to inventory' : 'Add to inventory'}
                                    </button>
                                </td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            </div>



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

function GainLossCard({ label, value, percent }: { label: string; value: number; percent: number }) {
    const isPositive = value >= 0;
    const color = isPositive ? 'var(--color-success)' : 'var(--color-danger)';
    const bgColor = isPositive ? 'color-mix(in srgb, var(--color-success) 10%, transparent)' : 'color-mix(in srgb, var(--color-danger) 10%, transparent)';
    const arrow = isPositive ? '▲' : '▼';

    return (
        <div className="cg-routes-collectionpage-81" style={{ backgroundColor: bgColor, border: `1px solid ${isPositive ? 'color-mix(in srgb, var(--color-success) 30%, transparent)' : 'color-mix(in srgb, var(--color-danger) 30%, transparent)'}` }}>
            <div className="cg-routes-collectionpage-82" >{label}</div>
            <div className="cg-routes-collectionpage-83" >
                <span className="cg-routes-collectionpage-84" style={{ color }}>
                    {isPositive ? '+' : ''}${value.toFixed(2)}
                </span>
                <span className="cg-routes-collectionpage-85" style={{ color }}>
                    {arrow} {Math.abs(percent).toFixed(1)}%
                </span>
            </div>
        </div>
    );
}

function ItemGainLoss({ purchasePrice, currentValue }: { purchasePrice?: number; currentValue?: number }) {
    if (purchasePrice === undefined || currentValue === undefined) {
        return <span className="cg-routes-collectionpage-86" >—</span>;
    }

    const gainLoss = currentValue - purchasePrice;
    const percent = purchasePrice > 0 ? ((gainLoss / purchasePrice) * 100) : 0;
    const isPositive = gainLoss >= 0;
    const color = isPositive ? 'var(--color-success)' : 'var(--color-danger)';

    return (
        <div className="cg-routes-collectionpage-87" >
            <span className="cg-routes-collectionpage-88" style={{ color }}>
                {isPositive ? '+' : ''}${gainLoss.toFixed(2)}
            </span>
            <span className="cg-routes-collectionpage-89" style={{ color }}>
                ({isPositive ? '+' : ''}{percent.toFixed(1)}%)
            </span>
        </div>
    );
}
