/**
 * Inventory Management Page
 *
 * Premium feature: Photo-to-Inventory with multi-channel listing.
 * Phase 2.6
 */

import { useState, useEffect, useCallback } from 'react';
import { useAuth } from '../contexts/AuthContext';
import { API_BASE_URL } from '../api/nodeApi';
import { toast } from 'sonner';
import { Link } from 'react-router-dom';

// Types matching backend models
interface InventoryImage {
    id: string;
    url?: string;
    local_path?: string;
    role: string;
    order: number;
}

interface ConditionProfile {
    grade_estimate: string;
    condition_category: string;
    key_defects: string[];
    pressing_recommended: boolean;
    potential_grade?: string;
}

interface OwnerMetadata {
    purchase_price?: number;
    purchase_date?: string;
    acquisition_source?: string;
    notes?: string;
    for_sale: boolean;
    asking_price?: number;
}

interface InventoryItem {
    id: string;
    user_id: string;
    created_at: string;
    issue_id: string;
    series_name: string;
    issue_number: string;
    publisher: string;
    publication_year?: string;
    variant_type?: string;
    variant_description?: string;
    condition_profile?: ConditionProfile;
    is_slabbed: boolean;
    slab_company?: string;
    slab_grade?: string;
    images: InventoryImage[];
    owner_metadata: OwnerMetadata;
    estimated_value?: number;
    status: string;
}

type ViewMode = 'grid' | 'list';
type FilterStatus = 'all' | 'in_collection' | 'listed' | 'for_sale';

export function InventoryPage() {
    const { user } = useAuth();
    const [items, setItems] = useState<InventoryItem[]>([]);
    const [loading, setLoading] = useState(true);
    const [viewMode, setViewMode] = useState<ViewMode>('grid');
    const [filterStatus, setFilterStatus] = useState<FilterStatus>('all');
    const [selectedItems, setSelectedItems] = useState<Set<string>>(new Set());
    const [showCreateListing, setShowCreateListing] = useState<string | null>(null);
    const [ebayConnected, setEbayConnected] = useState(false);

    // check eBay status
    const checkEbayStatus = useCallback(async () => {
        if (!user?.userId) return;
        try {
            const response = await fetch(`${API_BASE_URL}/inventory/ebay/status?user_id=${user.userId}`);
            if (response.ok) {
                const data = await response.json();
                setEbayConnected(data.connected);
            }
        } catch (err) {
            console.error('Failed to check eBay status', err);
        }
    }, [user?.userId]);

    // Handle OAuth callback
    useEffect(() => {
        const params = new URLSearchParams(window.location.search);
        const code = params.get('code');
        const state = params.get('state');

        if (code && state && user?.userId) {
            // Verify state matches user_id (simple check)
            if (state !== user.userId) {
                toast.error('OAuth state mismatch');
                return;
            }

            const completeAuth = async () => {
                try {
                    const response = await fetch(`${API_BASE_URL}/inventory/ebay/callback?code=${code}&state=${state}`);
                    if (response.ok) {
                        toast.success('eBay connected successfully!');
                        setEbayConnected(true);
                        // Clean URL
                        window.history.replaceState({}, '', '/inventory');
                    } else {
                        const err = await response.json();
                        toast.error(`Connection failed: ${err.detail}`);
                    }
                } catch (e) {
                    toast.error('Failed to complete eBay connection');
                }
            };
            completeAuth();
        }
    }, [user?.userId]);

    // Load inventory items
    const loadInventory = useCallback(async () => {
        if (!user?.userId) return;

        setLoading(true);
        try {
            const params = new URLSearchParams({ user_id: user.userId });
            if (filterStatus !== 'all') {
                params.append('status', filterStatus);
            }

            const response = await fetch(`${API_BASE_URL}/inventory/items?${params}`);
            if (response.ok) {
                const data = await response.json();
                setItems(data);
            }
        } catch (err) {
            console.error('Failed to load inventory:', err);
            toast.error('Failed to load inventory');
        } finally {
            setLoading(false);
        }
    }, [user?.userId, filterStatus]);

    useEffect(() => {
        loadInventory();
        checkEbayStatus();
    }, [loadInventory, checkEbayStatus]);

    // Connect eBay
    const connectEbay = async () => {
        if (!user?.userId) return;
        try {
            const response = await fetch(`${API_BASE_URL}/inventory/ebay/auth-url?user_id=${user.userId}`);
            if (response.ok) {
                const data = await response.json();
                window.location.href = data.url;
            } else {
                toast.error('Failed to get eBay auth URL');
            }
        } catch (err) {
            toast.error('Failed to initiate eBay connection');
        }
    };

    // Toggle item selection
    const toggleSelection = (itemId: string) => {
        setSelectedItems(prev => {
            const next = new Set(prev);
            if (next.has(itemId)) {
                next.delete(itemId);
            } else {
                next.add(itemId);
            }
            return next;
        });
    };

    // Select all items
    const selectAll = () => {
        if (selectedItems.size === items.length) {
            setSelectedItems(new Set());
        } else {
            setSelectedItems(new Set(items.map(i => i.id)));
        }
    };

    // Create listing draft
    const createListing = async (itemId: string, provider: string) => {
        if (provider === 'ebay' && !ebayConnected) {
            toast.error('Please connect your eBay account first');
            return;
        }

        try {
            const response = await fetch(`${API_BASE_URL}/inventory/drafts`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    inventory_item_id: itemId,
                    provider: provider,
                    user_id: user?.userId, // Ensure user_id is passed if needed by draft creation
                })
            });

            if (response.ok) {
                await response.json();
                toast.success(`Listing draft created for ${provider}`);
                setShowCreateListing(null);
                // Could navigate to edit draft page here
            } else {
                toast.error('Failed to create listing');
            }
        } catch {
            toast.error('Failed to create listing');
        }
    };

    // Export selected as CSV
    const exportCSV = async (format: string) => {
        if (selectedItems.size === 0) {
            toast.error('Select items to export');
            return;
        }

        try {
            const response = await fetch(`${API_BASE_URL}/inventory/export/csv`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    inventory_item_ids: Array.from(selectedItems),
                    format: format
                })
            });

            if (response.ok) {
                const data = await response.json();
                // Convert to CSV string
                const headers = data.columns.join(',');
                const rows = data.rows.map((row: Record<string, unknown>) =>
                    data.columns.map((col: string) => {
                        const val = row[col];
                        if (val === null || val === undefined) return '';
                        if (typeof val === 'string' && (val.includes(',') || val.includes('"'))) {
                            return `"${val.replace(/"/g, '""')}"`;
                        }
                        return val;
                    }).join(',')
                );
                const csv = [headers, ...rows].join('\n');

                // Download
                const blob = new Blob([csv], { type: 'text/csv' });
                const url = URL.createObjectURL(blob);
                const a = document.createElement('a');
                a.href = url;
                a.download = `inventory_export_${format}_${Date.now()}.csv`;
                a.click();
                URL.revokeObjectURL(url);

                toast.success(`Exported ${data.count} items as ${format} CSV`);
            }
        } catch {
            toast.error('Failed to export');
        }
    };

    // Delete item
    const deleteItem = async (itemId: string) => {
        if (!confirm('Delete this item from inventory?')) return;

        try {
            const response = await fetch(`${API_BASE_URL}/inventory/items/${itemId}`, {
                method: 'DELETE'
            });

            if (response.ok) {
                toast.success('Item deleted');
                loadInventory();
            }
        } catch {
            toast.error('Failed to delete');
        }
    };

    // Calculate stats
    const stats = {
        total: items.length,
        forSale: items.filter(i => i.owner_metadata.for_sale).length,
        listed: items.filter(i => i.status === 'listed').length,
        totalValue: items.reduce((sum, i) => sum + (i.estimated_value || 0), 0)
    };

    if (!user) {
        return (
            <div className="cg-routes-inventorypage-1" >
                <h1>Inventory</h1>
                <p>Please <Link to="/auth">sign in</Link> to manage your inventory.</p>
            </div>
        );
    }

    return (
        <div className="cg-routes-inventorypage-2" >
            {/* Header */}
            <div className="cg-routes-inventorypage-3" >
                <div>
                    <h1 className="cg-routes-inventorypage-4" >Inventory</h1>
                    <p className="cg-routes-inventorypage-5" >
                        Manage your comics and create listings
                    </p>
                </div>
                <div className="cg-routes-inventorypage-6" >
                    {ebayConnected ? (
                        <div className="cg-routes-inventorypage-7" >
                            <span className="cg-routes-inventorypage-8" >✓</span> eBay Connected
                        </div>
                    ) : (
                        <button
                            onClick={connectEbay}
                            className="cg-routes-inventorypage-9"
                        >
                            Connect eBay
                        </button>
                    )}

                    <Link
                        to="/scan"
                        className="cg-routes-inventorypage-10"
                    >
                        + Add from Scan
                    </Link>
                </div>
            </div>

            {/* Stats Cards */}
            <div className="cg-routes-inventorypage-11" >
                <div className="cg-routes-inventorypage-12" >
                    <div className="cg-routes-inventorypage-13" >Total Items</div>
                    <div className="cg-routes-inventorypage-14" >{stats.total}</div>
                </div>
                <div className="cg-routes-inventorypage-15" >
                    <div className="cg-routes-inventorypage-16" >For Sale</div>
                    <div className="cg-routes-inventorypage-17" >{stats.forSale}</div>
                </div>
                <div className="cg-routes-inventorypage-18" >
                    <div className="cg-routes-inventorypage-19" >Listed</div>
                    <div className="cg-routes-inventorypage-20" >{stats.listed}</div>
                </div>
                <div className="cg-routes-inventorypage-21" >
                    <div className="cg-routes-inventorypage-22" >Est. Value</div>
                    <div className="cg-routes-inventorypage-23" >${stats.totalValue.toFixed(0)}</div>
                </div>
            </div>

            {/* Toolbar */}
            <div className="cg-routes-inventorypage-24" >
                <div className="cg-routes-inventorypage-25" >
                    {/* Select All */}
                    <label className="cg-routes-inventorypage-26" >
                        <input
                            type="checkbox"
                            checked={selectedItems.size === items.length && items.length > 0}
                            onChange={selectAll}
                        />
                        <span className="cg-routes-inventorypage-27" >
                            {selectedItems.size > 0 ? `${selectedItems.size} selected` : 'Select all'}
                        </span>
                    </label>

                    {/* Filter */}
                    <select
                        value={filterStatus}
                        onChange={(e) => setFilterStatus(e.target.value as FilterStatus)}
                        className="cg-routes-inventorypage-28"
                    >
                        <option value="all">All Items</option>
                        <option value="in_collection">In Collection</option>
                        <option value="for_sale">For Sale</option>
                        <option value="listed">Listed</option>
                    </select>
                </div>

                <div className="cg-routes-inventorypage-29" >
                    {/* Bulk Actions */}
                    {selectedItems.size > 0 && (
                        <div className="cg-routes-inventorypage-30" >
                            <button
                                onClick={() => exportCSV('generic')}
                                className="cg-routes-inventorypage-31"
                            >
                                Export CSV
                            </button>
                            <button
                                onClick={() => exportCSV('ebay')}
                                className="cg-routes-inventorypage-32"
                            >
                                Export eBay CSV
                            </button>
                        </div>
                    )}

                    {/* View Mode Toggle */}
                    <div className="cg-routes-inventorypage-33" >
                        <button
                            onClick={() => setViewMode('grid')}
                            className="cg-routes-inventorypage-34" style={{ backgroundColor: viewMode === 'grid' ? 'var(--accent-teal)' : 'transparent', color: viewMode === 'grid' ? 'var(--accent-teal-on)' : 'var(--color-text-secondary)' }}
                        >
                            Grid
                        </button>
                        <button
                            onClick={() => setViewMode('list')}
                            className="cg-routes-inventorypage-35" style={{ backgroundColor: viewMode === 'list' ? 'var(--accent-teal)' : 'transparent', color: viewMode === 'list' ? 'var(--accent-teal-on)' : 'var(--color-text-secondary)' }}
                        >
                            List
                        </button>
                    </div>
                </div>
            </div>

            {/* Content */}
            {loading ? (
                <div className="cg-routes-inventorypage-36" >
                    Loading inventory...
                </div>
            ) : items.length === 0 ? (
                <div className="cg-routes-inventorypage-37" >
                    <div className="cg-routes-inventorypage-38" >📦</div>
                    <h2 className="cg-routes-inventorypage-39" >No items in inventory</h2>
                    <p className="cg-routes-inventorypage-40" >
                        Scan and grade comics to add them to your inventory.
                    </p>
                    <Link
                        to="/scan"
                        className="cg-routes-inventorypage-41"
                    >
                        Start Scanning
                    </Link>
                </div>
            ) : viewMode === 'grid' ? (
                <div className="cg-routes-inventorypage-42" >
                    {items.map(item => (
                        <InventoryCard
                            key={item.id}
                            item={item}
                            selected={selectedItems.has(item.id)}
                            onToggleSelect={() => toggleSelection(item.id)}
                            onCreateListing={() => setShowCreateListing(item.id)}
                            onDelete={() => deleteItem(item.id)}
                        />
                    ))}
                </div>
            ) : (
                <div className="cg-routes-inventorypage-43" >
                    <table className="cg-routes-inventorypage-44" >
                        <thead>
                            <tr className="cg-routes-inventorypage-45" >
                                <th className="cg-routes-inventorypage-46" ></th>
                                <th className="cg-routes-inventorypage-47" >Comic</th>
                                <th className="cg-routes-inventorypage-48" >Grade</th>
                                <th className="cg-routes-inventorypage-49" >Value</th>
                                <th className="cg-routes-inventorypage-50" >Status</th>
                                <th className="cg-routes-inventorypage-51" >Actions</th>
                            </tr>
                        </thead>
                        <tbody>
                            {items.map(item => (
                                <tr key={item.id} className="cg-routes-inventorypage-52" >
                                    <td className="cg-routes-inventorypage-53" >
                                        <input
                                            type="checkbox"
                                            checked={selectedItems.has(item.id)}
                                            onChange={() => toggleSelection(item.id)}
                                        />
                                    </td>
                                    <td className="cg-routes-inventorypage-54" >
                                        <div className="cg-routes-inventorypage-55" >{item.series_name} #{item.issue_number}</div>
                                        <div className="cg-routes-inventorypage-56" >
                                            {item.publisher} {item.publication_year && `(${item.publication_year})`}
                                        </div>
                                    </td>
                                    <td className="cg-routes-inventorypage-57" >
                                        {item.is_slabbed ? (
                                            <span className="cg-routes-inventorypage-58" >
                                                {item.slab_company} {item.slab_grade}
                                            </span>
                                        ) : item.condition_profile ? (
                                            <span>{item.condition_profile.grade_estimate}</span>
                                        ) : (
                                            <span className="cg-routes-inventorypage-59" >—</span>
                                        )}
                                    </td>
                                    <td className="cg-routes-inventorypage-60" >
                                        {item.estimated_value ? `$${item.estimated_value.toFixed(0)}` : '—'}
                                    </td>
                                    <td className="cg-routes-inventorypage-61" >
                                        <StatusBadge status={item.status} forSale={item.owner_metadata.for_sale} />
                                    </td>
                                    <td className="cg-routes-inventorypage-62" >
                                        <button
                                            onClick={() => setShowCreateListing(item.id)}
                                            className="cg-routes-inventorypage-63"
                                        >
                                            List
                                        </button>
                                        <button
                                            onClick={() => deleteItem(item.id)}
                                            className="cg-routes-inventorypage-64"
                                        >
                                            Delete
                                        </button>
                                    </td>
                                </tr>
                            ))}
                        </tbody>
                    </table>
                </div>
            )}

            {/* Create Listing Modal */}
            {showCreateListing && (
                <CreateListingModal
                    itemId={showCreateListing}
                    onClose={() => setShowCreateListing(null)}
                    onCreate={createListing}
                />
            )}

            {/* Pro Feature Notice */}
            <div className="cg-routes-inventorypage-65" >
                <span className="cg-routes-inventorypage-66" >PRO</span>
                <span className="cg-routes-inventorypage-67" >
                    Direct publishing to eBay, Shopify, and Etsy coming soon with
                </span>
                <strong className="cg-routes-inventorypage-68" > GradeCast Pro</strong>
            </div>
        </div>
    );
}

// Inventory Card Component
function InventoryCard({
    item,
    selected,
    onToggleSelect,
    onCreateListing,
    onDelete
}: {
    item: InventoryItem;
    selected: boolean;
    onToggleSelect: () => void;
    onCreateListing: () => void;
    onDelete: () => void;
}) {
    const thumbnailUrl = item.images.find(i => i.role === 'front')?.url || item.images[0]?.url;

    return (
        <div className="cg-routes-inventorypage-69" style={{ border: selected ? '2px solid var(--accent-teal)' : '2px solid transparent' }}>
            {/* Thumbnail */}
            <div className="cg-routes-inventorypage-70" >
                {thumbnailUrl ? (
                    <img
                        src={thumbnailUrl}
                        alt={`${item.series_name} #${item.issue_number}`}
                        className="cg-routes-inventorypage-71"
                    />
                ) : (
                    <div className="cg-routes-inventorypage-72" >📚</div>
                )}

                {/* Selection Checkbox */}
                <div className="cg-routes-inventorypage-73" >
                    <input
                        type="checkbox"
                        checked={selected}
                        onChange={onToggleSelect}
                        className="cg-routes-inventorypage-74"
                    />
                </div>

                {/* Status Badge */}
                <div className="cg-routes-inventorypage-75" >
                    <StatusBadge status={item.status} forSale={item.owner_metadata.for_sale} />
                </div>
            </div>

            {/* Details */}
            <div className="cg-routes-inventorypage-76" >
                <h3 className="cg-routes-inventorypage-77" >
                    {item.series_name} #{item.issue_number}
                </h3>
                <p className="cg-routes-inventorypage-78" >
                    {item.publisher} {item.publication_year && `(${item.publication_year})`}
                </p>

                {/* Grade */}
                <div className="cg-routes-inventorypage-79" >
                    <div>
                        {item.is_slabbed ? (
                            <span className="cg-routes-inventorypage-80" >
                                {item.slab_company} {item.slab_grade}
                            </span>
                        ) : item.condition_profile ? (
                            <span className="cg-routes-inventorypage-81" >
                                {item.condition_profile.grade_estimate}
                            </span>
                        ) : null}
                    </div>
                    <div className="cg-routes-inventorypage-82" >
                        {item.estimated_value ? `$${item.estimated_value.toFixed(0)}` : ''}
                    </div>
                </div>

                {/* Actions */}
                <div className="cg-routes-inventorypage-83" >
                    <button
                        onClick={onCreateListing}
                        className="cg-routes-inventorypage-84"
                    >
                        Create Listing
                    </button>
                    <button
                        onClick={onDelete}
                        className="cg-routes-inventorypage-85"
                    >
                        🗑
                    </button>
                </div>
            </div>
        </div>
    );
}

// Status Badge Component
function StatusBadge({ status, forSale }: { status: string; forSale: boolean }) {
    if (status === 'listed') {
        return (
            <span className="cg-routes-inventorypage-86" >
                Listed
            </span>
        );
    }

    if (forSale) {
        return (
            <span className="cg-routes-inventorypage-87" >
                For Sale
            </span>
        );
    }

    return (
        <span className="cg-routes-inventorypage-88" >
            In Collection
        </span>
    );
}

// Create Listing Modal
function CreateListingModal({
    itemId,
    onClose,
    onCreate
}: {
    itemId: string;
    onClose: () => void;
    onCreate: (itemId: string, provider: string) => void;
}) {
    const channels = [
        { id: 'ebay', name: 'eBay', icon: '🛒', description: 'List on eBay marketplace' },
        { id: 'shopify', name: 'Shopify', icon: '🏪', description: 'Add to your Shopify store' },
        { id: 'etsy', name: 'Etsy', icon: '🎨', description: 'List on Etsy' },
        { id: 'csv', name: 'CSV Export', icon: '📄', description: 'Download as CSV file' }
    ];

    return (
        <div className="cg-routes-inventorypage-89" >
            <div className="cg-routes-inventorypage-90" >
                <div className="cg-routes-inventorypage-91" >
                    <h2 className="cg-routes-inventorypage-92" >Create Listing</h2>
                    <button
                        onClick={onClose}
                        className="cg-routes-inventorypage-93"
                    >
                        ×
                    </button>
                </div>

                <p className="cg-routes-inventorypage-94" >
                    Choose where to list this comic:
                </p>

                <div className="cg-routes-inventorypage-95" >
                    {channels.map(channel => (
                        <button
                            key={channel.id}
                            onClick={() => onCreate(itemId, channel.id)}
                            className="cg-routes-inventorypage-96"
                        >
                            <span className="cg-routes-inventorypage-97" >{channel.icon}</span>
                            <div>
                                <div className="cg-routes-inventorypage-98" >{channel.name}</div>
                                <div className="cg-routes-inventorypage-99" >{channel.description}</div>
                            </div>
                        </button>
                    ))}
                </div>

                <button
                    onClick={onClose}
                    className="cg-routes-inventorypage-100"
                >
                    Cancel
                </button>
            </div>
        </div>
    );
}
