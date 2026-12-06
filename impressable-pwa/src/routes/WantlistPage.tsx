/**
 * Wantlist & Deal Alerts Page
 *
 * Premium feature: Watch for deals below your max price.
 * Phase 2.6
 */

import { useState, useEffect, useCallback } from 'react';
import { useAuth } from '../contexts/AuthContext';
import { API_BASE_URL } from '../api/nodeApi';
import { toast } from 'sonner';
import { Link } from 'react-router-dom';

// Types matching backend models
interface WantlistFilters {
    condition_floor: string;
    listing_type: string;
    exclude_lots: boolean;
    max_shipping?: number;
    seller_feedback_min?: number;
}

interface WantlistRule {
    id: string;
    user_id: string;
    created_at: string;
    issue_id: string;
    series_name: string;
    issue_number: string;
    publisher?: string;
    max_buy_price: number;
    currency: string;
    filters: WantlistFilters;
    marketplaces: string[];
    tracking_enabled: boolean;
    alert_frequency: string;
    notes?: string;
}

interface DealMatch {
    id: string;
    wantlist_rule_id: string;
    created_at: string;
    provider: string;
    listing_id: string;
    listing_url: string;
    listing_title: string;
    price: number;
    shipping_cost?: number;
    total_cost: number;
    user_max_price: number;
    savings: number;
    savings_percent: number;
    seller_name?: string;
    seller_feedback?: number;
    listing_type: string;
    condition_description?: string;
    clicked_at?: string;
    purchased: boolean;
    is_expired: boolean;
}

interface WantlistStats {
    total_rules: number;
    active_rules: number;
    total_matches: number;
    unread_matches: number;
    potential_savings: number;
}

interface TierLimits {
    tier: string;
    limits: {
        max_active_rules: number;
        instant_alerts_enabled: boolean;
        instant_alert_cap_per_day?: number;
        supported_marketplaces: string[];
    };
    current_rules: number;
    rules_remaining: number;
}

type TabView = 'rules' | 'deals';

export function WantlistPage() {
    const { user } = useAuth();
    const [activeTab, setActiveTab] = useState<TabView>('rules');
    const [rules, setRules] = useState<WantlistRule[]>([]);
    const [deals, setDeals] = useState<DealMatch[]>([]);
    const [stats, setStats] = useState<WantlistStats | null>(null);
    const [tierLimits, setTierLimits] = useState<TierLimits | null>(null);
    const [loading, setLoading] = useState(true);
    const [showAddRule, setShowAddRule] = useState(false);

    // Load data
    const loadData = useCallback(async () => {
        if (!user?.userId) return;

        setLoading(true);
        try {
            const [rulesRes, dealsRes, statsRes, limitsRes] = await Promise.all([
                fetch(`${API_BASE_URL}/wantlist/rules?user_id=${user.userId}`),
                fetch(`${API_BASE_URL}/wantlist/matches?user_id=${user.userId}`),
                fetch(`${API_BASE_URL}/wantlist/stats?user_id=${user.userId}`),
                fetch(`${API_BASE_URL}/wantlist/tier-limits?user_id=${user.userId}`)
            ]);

            if (rulesRes.ok) setRules(await rulesRes.json());
            if (dealsRes.ok) setDeals(await dealsRes.json());
            if (statsRes.ok) setStats(await statsRes.json());
            if (limitsRes.ok) setTierLimits(await limitsRes.json());
        } catch (err) {
            console.error('Failed to load wantlist data:', err);
            toast.error('Failed to load wantlist');
        } finally {
            setLoading(false);
        }
    }, [user?.userId]);

    useEffect(() => {
        loadData();
    }, [loadData]);

    // Toggle tracking for a rule
    const toggleTracking = async (ruleId: string) => {
        try {
            const response = await fetch(`${API_BASE_URL}/wantlist/rules/${ruleId}/toggle`, {
                method: 'POST'
            });

            if (response.ok) {
                loadData();
                toast.success('Tracking updated');
            }
        } catch {
            toast.error('Failed to update tracking');
        }
    };

    // Delete a rule
    const deleteRule = async (ruleId: string) => {
        if (!confirm('Delete this wantlist rule?')) return;

        try {
            const response = await fetch(`${API_BASE_URL}/wantlist/rules/${ruleId}`, {
                method: 'DELETE'
            });

            if (response.ok) {
                loadData();
                toast.success('Rule deleted');
            }
        } catch {
            toast.error('Failed to delete rule');
        }
    };

    // Mark deal as clicked and open URL
    const openDeal = async (deal: DealMatch) => {
        try {
            await fetch(`${API_BASE_URL}/wantlist/matches/${deal.id}/click`, {
                method: 'POST'
            });
            window.open(deal.listing_url, '_blank');
            loadData();
        } catch {
            // Still open the URL even if tracking fails
            window.open(deal.listing_url, '_blank');
        }
    };

    // Mark deal as purchased
    const markPurchased = async (dealId: string) => {
        try {
            const response = await fetch(`${API_BASE_URL}/wantlist/matches/${dealId}/purchased`, {
                method: 'POST'
            });

            if (response.ok) {
                loadData();
                toast.success('Marked as purchased');
            }
        } catch {
            toast.error('Failed to update');
        }
    };

    // Create demo match for testing
    const createDemoMatch = async (ruleId: string) => {
        try {
            const response = await fetch(`${API_BASE_URL}/wantlist/demo/create-match/${ruleId}`, {
                method: 'POST'
            });

            if (response.ok) {
                loadData();
                toast.success('Demo deal created!');
                setActiveTab('deals');
            }
        } catch {
            toast.error('Failed to create demo');
        }
    };

    if (!user) {
        return (
            <div className="cg-routes-wantlistpage-1" >
                <h1>Wantlist</h1>
                <p>Please <Link to="/auth">sign in</Link> to use deal alerts.</p>
            </div>
        );
    }

    return (
        <div className="cg-routes-wantlistpage-2" >
            {/* Header */}
            <div className="cg-routes-wantlistpage-3" >
                <div>
                    <h1 className="cg-routes-wantlistpage-4" >Wantlist & Deal Alerts</h1>
                    <p className="cg-routes-wantlistpage-5" >
                        Get notified when comics you want are listed below your max price
                    </p>
                </div>
                {tierLimits && tierLimits.rules_remaining > 0 && (
                    <button
                        onClick={() => setShowAddRule(true)}
                        className="cg-routes-wantlistpage-6"
                    >
                        + Add to Wantlist
                    </button>
                )}
            </div>

            {/* Stats Cards */}
            {stats && (
                <div className="cg-routes-wantlistpage-7" >
                    <div className="cg-routes-wantlistpage-8" >
                        <div className="cg-routes-wantlistpage-9" >Watching</div>
                        <div className="cg-routes-wantlistpage-10" >
                            {stats.active_rules} / {stats.total_rules}
                        </div>
                    </div>
                    <div className="cg-routes-wantlistpage-11" >
                        <div className="cg-routes-wantlistpage-12" >Deals Found</div>
                        <div className="cg-routes-wantlistpage-13" >{stats.total_matches}</div>
                    </div>
                    <div className="cg-routes-wantlistpage-14" >
                        <div className="cg-routes-wantlistpage-15" >Unread</div>
                        <div className="cg-routes-wantlistpage-16" >{stats.unread_matches}</div>
                    </div>
                    <div className="cg-routes-wantlistpage-17" >
                        <div className="cg-routes-wantlistpage-18" >Potential Savings</div>
                        <div className="cg-routes-wantlistpage-19" >${stats.potential_savings.toFixed(0)}</div>
                    </div>
                </div>
            )}

            {/* Tier Limits Banner */}
            {tierLimits && (
                <div className="cg-routes-wantlistpage-20" style={{ backgroundColor: tierLimits.rules_remaining > 0 ? 'color-mix(in srgb, var(--accent-teal) 8%, transparent)' : 'var(--accent-yellow)' }}>
                    <div className="cg-routes-wantlistpage-21" style={{ color: tierLimits.rules_remaining > 0 ? 'var(--accent-teal)' : 'var(--color-danger)' }}>
                        <strong>{tierLimits.tier.toUpperCase()}</strong> tier: {tierLimits.current_rules} / {tierLimits.limits.max_active_rules} rules used
                        {tierLimits.limits.instant_alerts_enabled && ' • Instant alerts enabled'}
                    </div>
                    {tierLimits.rules_remaining === 0 && (
                        <Link to="/upgrade" className="cg-routes-wantlistpage-22" >
                            Upgrade for more →
                        </Link>
                    )}
                </div>
            )}

            {/* Tabs */}
            <div className="cg-routes-wantlistpage-23" >
                <button
                    onClick={() => setActiveTab('rules')}
                    className="cg-routes-wantlistpage-24" style={{ borderBottom: activeTab === 'rules' ? '2px solid var(--accent-teal)' : '2px solid transparent', color: activeTab === 'rules' ? 'var(--accent-teal)' : 'var(--color-text-muted)', fontWeight: activeTab === 'rules' ? 600 : 400 }}
                >
                    Wantlist Rules ({rules.length})
                </button>
                <button
                    onClick={() => setActiveTab('deals')}
                    className="cg-routes-wantlistpage-25" style={{ borderBottom: activeTab === 'deals' ? '2px solid var(--accent-teal)' : '2px solid transparent', color: activeTab === 'deals' ? 'var(--accent-teal)' : 'var(--color-text-muted)', fontWeight: activeTab === 'deals' ? 600 : 400 }}
                >
                    Deal Alerts ({deals.length})
                    {stats && stats.unread_matches > 0 && (
                        <span className="cg-routes-wantlistpage-26"  />
                    )}
                </button>
            </div>

            {/* Content */}
            {loading ? (
                <div className="cg-routes-wantlistpage-27" >
                    Loading...
                </div>
            ) : activeTab === 'rules' ? (
                <RulesTab
                    rules={rules}
                    onToggleTracking={toggleTracking}
                    onDelete={deleteRule}
                    onCreateDemo={createDemoMatch}
                />
            ) : (
                <DealsTab
                    deals={deals}
                    rules={rules}
                    onOpenDeal={openDeal}
                    onMarkPurchased={markPurchased}
                />
            )}

            {/* Add Rule Modal */}
            {showAddRule && (
                <AddRuleModal
                    userId={user.userId}
                    onClose={() => setShowAddRule(false)}
                    onCreated={() => {
                        setShowAddRule(false);
                        loadData();
                    }}
                />
            )}
        </div>
    );
}

// Rules Tab Component
function RulesTab({
    rules,
    onToggleTracking,
    onDelete,
    onCreateDemo
}: {
    rules: WantlistRule[];
    onToggleTracking: (id: string) => void;
    onDelete: (id: string) => void;
    onCreateDemo: (id: string) => void;
}) {
    if (rules.length === 0) {
        return (
            <div className="cg-routes-wantlistpage-28" >
                <div className="cg-routes-wantlistpage-29" >🎯</div>
                <h2 className="cg-routes-wantlistpage-30" >No wantlist rules yet</h2>
                <p className="cg-routes-wantlistpage-31" >
                    Add comics you're looking for and set your max price to get deal alerts.
                </p>
            </div>
        );
    }

    return (
        <div className="cg-routes-wantlistpage-32" >
            {rules.map(rule => (
                <div
                    key={rule.id}
                    className="cg-routes-wantlistpage-33" style={{ opacity: rule.tracking_enabled ? 1 : 0.6 }}
                >
                    <div className="cg-routes-wantlistpage-34" >
                        <div className="cg-routes-wantlistpage-35" >
                            <div className="cg-routes-wantlistpage-36" >
                                <h3 className="cg-routes-wantlistpage-37" >
                                    {rule.series_name} #{rule.issue_number}
                                </h3>
                                {rule.tracking_enabled ? (
                                    <span className="cg-routes-wantlistpage-38" >
                                        WATCHING
                                    </span>
                                ) : (
                                    <span className="cg-routes-wantlistpage-39" >
                                        PAUSED
                                    </span>
                                )}
                            </div>
                            <p className="cg-routes-wantlistpage-40" >
                                {rule.publisher && `${rule.publisher} • `}
                                Max ${rule.currency} ${rule.max_buy_price.toFixed(2)}
                                {rule.filters.condition_floor !== 'any' && ` • ${rule.filters.condition_floor.replace('_', ' ')}`}
                            </p>
                            <div className="cg-routes-wantlistpage-41" >
                                {rule.marketplaces.map(mp => (
                                    <span
                                        key={mp}
                                        className="cg-routes-wantlistpage-42"
                                    >
                                        {mp}
                                    </span>
                                ))}
                                <span className="cg-routes-wantlistpage-43" >
                                    {rule.alert_frequency}
                                </span>
                            </div>
                        </div>

                        <div className="cg-routes-wantlistpage-44" >
                            {/* Demo button for testing */}
                            <button
                                onClick={() => onCreateDemo(rule.id)}
                                title="Create test deal"
                                className="cg-routes-wantlistpage-45"
                            >
                                Test
                            </button>
                            <button
                                onClick={() => onToggleTracking(rule.id)}
                                className="cg-routes-wantlistpage-46" style={{ backgroundColor: rule.tracking_enabled ? 'var(--color-warning-light)' : 'var(--color-success-light)', color: rule.tracking_enabled ? 'var(--accent-yellow)' : 'var(--color-success)' }}
                            >
                                {rule.tracking_enabled ? 'Pause' : 'Resume'}
                            </button>
                            <button
                                onClick={() => onDelete(rule.id)}
                                className="cg-routes-wantlistpage-47"
                            >
                                🗑
                            </button>
                        </div>
                    </div>
                </div>
            ))}
        </div>
    );
}

// Deals Tab Component
function DealsTab({
    deals,
    rules,
    onOpenDeal,
    onMarkPurchased
}: {
    deals: DealMatch[];
    rules: WantlistRule[];
    onOpenDeal: (deal: DealMatch) => void;
    onMarkPurchased: (id: string) => void;
}) {
    const getRuleForDeal = (deal: DealMatch) => rules.find(r => r.id === deal.wantlist_rule_id);

    if (deals.length === 0) {
        return (
            <div className="cg-routes-wantlistpage-48" >
                <div className="cg-routes-wantlistpage-49" >🔍</div>
                <h2 className="cg-routes-wantlistpage-50" >No deals found yet</h2>
                <p className="cg-routes-wantlistpage-51" >
                    We're watching marketplaces for your wantlist items. Check back soon!
                </p>
            </div>
        );
    }

    return (
        <div className="cg-routes-wantlistpage-52" >
            {deals.map(deal => {
                const rule = getRuleForDeal(deal);
                const isUnread = !deal.clicked_at;

                return (
                    <div
                        key={deal.id}
                        className="cg-routes-wantlistpage-53" style={{ borderLeft: isUnread ? '4px solid var(--accent-teal)' : '4px solid transparent', opacity: deal.is_expired || deal.purchased ? 0.6 : 1 }}
                    >
                        <div className="cg-routes-wantlistpage-54" >
                            <div className="cg-routes-wantlistpage-55" >
                                <div className="cg-routes-wantlistpage-56" >
                                    <h3 className="cg-routes-wantlistpage-57" >
                                        {deal.listing_title.length > 60
                                            ? deal.listing_title.substring(0, 60) + '...'
                                            : deal.listing_title
                                        }
                                    </h3>
                                    {deal.purchased && (
                                        <span className="cg-routes-wantlistpage-58" >
                                            PURCHASED
                                        </span>
                                    )}
                                    {deal.is_expired && (
                                        <span className="cg-routes-wantlistpage-59" >
                                            EXPIRED
                                        </span>
                                    )}
                                </div>
                                <p className="cg-routes-wantlistpage-60" >
                                    {rule?.series_name} #{rule?.issue_number} • {deal.provider} • {deal.seller_name}
                                    {deal.seller_feedback && ` (${deal.seller_feedback})`}
                                </p>
                                <div className="cg-routes-wantlistpage-61" >
                                    <div>
                                        <span className="cg-routes-wantlistpage-62" >
                                            ${deal.total_cost.toFixed(2)}
                                        </span>
                                        {deal.shipping_cost && (
                                            <span className="cg-routes-wantlistpage-63" >
                                                (incl. ${deal.shipping_cost.toFixed(2)} shipping)
                                            </span>
                                        )}
                                    </div>
                                    <div className="cg-routes-wantlistpage-64" >
                                        <span className="cg-routes-wantlistpage-65" >
                                            Save ${deal.savings.toFixed(2)} ({deal.savings_percent.toFixed(0)}%)
                                        </span>
                                    </div>
                                </div>
                            </div>

                            <div className="cg-routes-wantlistpage-66" >
                                {!deal.purchased && !deal.is_expired && (
                                    <>
                                        <button
                                            onClick={() => onOpenDeal(deal)}
                                            className="cg-routes-wantlistpage-67"
                                        >
                                            View Deal →
                                        </button>
                                        <button
                                            onClick={() => onMarkPurchased(deal.id)}
                                            className="cg-routes-wantlistpage-68"
                                        >
                                            Bought It
                                        </button>
                                    </>
                                )}
                            </div>
                        </div>
                    </div>
                );
            })}
        </div>
    );
}

// Add Rule Modal
function AddRuleModal({
    userId,
    onClose,
    onCreated
}: {
    userId: string;
    onClose: () => void;
    onCreated: () => void;
}) {
    const [formData, setFormData] = useState({
        series_name: '',
        issue_number: '',
        publisher: '',
        max_buy_price: '',
        condition_floor: 'any',
        listing_type: 'any',
        alert_frequency: 'instant',
        marketplaces: ['ebay']
    });
    const [submitting, setSubmitting] = useState(false);

    const handleSubmit = async (e: React.FormEvent) => {
        e.preventDefault();

        if (!formData.series_name || !formData.issue_number || !formData.max_buy_price) {
            toast.error('Please fill in required fields');
            return;
        }

        setSubmitting(true);
        try {
            const response = await fetch(`${API_BASE_URL}/wantlist/rules`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    user_id: userId,
                    issue_id: `${formData.series_name}_${formData.issue_number}`.toLowerCase().replace(/\s+/g, '_'),
                    series_name: formData.series_name,
                    issue_number: formData.issue_number,
                    publisher: formData.publisher || null,
                    max_buy_price: parseFloat(formData.max_buy_price),
                    filters: {
                        condition_floor: formData.condition_floor,
                        listing_type: formData.listing_type,
                        exclude_lots: true
                    },
                    marketplaces: formData.marketplaces,
                    alert_frequency: formData.alert_frequency
                })
            });

            if (response.ok) {
                toast.success('Added to wantlist!');
                onCreated();
            } else {
                const error = await response.json();
                toast.error(error.detail || 'Failed to add rule');
            }
        } catch {
            toast.error('Failed to add rule');
        } finally {
            setSubmitting(false);
        }
    };

    return (
        <div className="cg-routes-wantlistpage-69" >
            <div className="cg-routes-wantlistpage-70" >
                <div className="cg-routes-wantlistpage-71" >
                    <h2 className="cg-routes-wantlistpage-72" >Add to Wantlist</h2>
                    <button onClick={onClose} className="cg-routes-wantlistpage-73" >
                        ×
                    </button>
                </div>

                <form onSubmit={handleSubmit}>
                    <div className="cg-routes-wantlistpage-74" >
                        <label className="cg-routes-wantlistpage-75" >
                            Series Name *
                        </label>
                        <input
                            type="text"
                            value={formData.series_name}
                            onChange={(e) => setFormData({ ...formData, series_name: e.target.value })}
                            placeholder="e.g., Amazing Spider-Man"
                            className="cg-routes-wantlistpage-76"
                        />
                    </div>

                    <div className="cg-routes-wantlistpage-77" >
                        <div>
                            <label className="cg-routes-wantlistpage-78" >
                                Issue # *
                            </label>
                            <input
                                type="text"
                                value={formData.issue_number}
                                onChange={(e) => setFormData({ ...formData, issue_number: e.target.value })}
                                placeholder="e.g., 300"
                                className="cg-routes-wantlistpage-79"
                            />
                        </div>
                        <div>
                            <label className="cg-routes-wantlistpage-80" >
                                Publisher
                            </label>
                            <input
                                type="text"
                                value={formData.publisher}
                                onChange={(e) => setFormData({ ...formData, publisher: e.target.value })}
                                placeholder="e.g., Marvel"
                                className="cg-routes-wantlistpage-81"
                            />
                        </div>
                    </div>

                    <div className="cg-routes-wantlistpage-82" >
                        <label className="cg-routes-wantlistpage-83" >
                            Max Buy Price (USD) *
                        </label>
                        <input
                            type="number"
                            value={formData.max_buy_price}
                            onChange={(e) => setFormData({ ...formData, max_buy_price: e.target.value })}
                            placeholder="e.g., 50.00"
                            min="0"
                            step="0.01"
                            className="cg-routes-wantlistpage-84"
                        />
                        <p className="cg-routes-wantlistpage-85" >
                            You'll be alerted when listings are found below this price (including shipping)
                        </p>
                    </div>

                    <div className="cg-routes-wantlistpage-86" >
                        <div>
                            <label className="cg-routes-wantlistpage-87" >
                                Condition
                            </label>
                            <select
                                value={formData.condition_floor}
                                onChange={(e) => setFormData({ ...formData, condition_floor: e.target.value })}
                                className="cg-routes-wantlistpage-88"
                            >
                                <option value="any">Any Condition</option>
                                <option value="graded_only">Graded Only (CGC/CBCS)</option>
                                <option value="nm_plus">NM+ (9.4+)</option>
                                <option value="nm">NM (9.0+)</option>
                                <option value="vf">VF (7.0+)</option>
                                <option value="fine">Fine (5.0+)</option>
                            </select>
                        </div>
                        <div>
                            <label className="cg-routes-wantlistpage-89" >
                                Listing Type
                            </label>
                            <select
                                value={formData.listing_type}
                                onChange={(e) => setFormData({ ...formData, listing_type: e.target.value })}
                                className="cg-routes-wantlistpage-90"
                            >
                                <option value="any">Any</option>
                                <option value="buy_it_now">Buy It Now Only</option>
                                <option value="auction">Auction Only</option>
                            </select>
                        </div>
                    </div>

                    <div className="cg-routes-wantlistpage-91" >
                        <label className="cg-routes-wantlistpage-92" >
                            Alert Frequency
                        </label>
                        <select
                            value={formData.alert_frequency}
                            onChange={(e) => setFormData({ ...formData, alert_frequency: e.target.value })}
                            className="cg-routes-wantlistpage-93"
                        >
                            <option value="instant">Instant (Pro)</option>
                            <option value="hourly">Hourly Digest</option>
                            <option value="daily">Daily Digest</option>
                        </select>
                    </div>

                    <div className="cg-routes-wantlistpage-94" >
                        <button
                            type="button"
                            onClick={onClose}
                            className="cg-routes-wantlistpage-95"
                        >
                            Cancel
                        </button>
                        <button
                            type="submit"
                            disabled={submitting}
                            className="cg-routes-wantlistpage-96" style={{ backgroundColor: submitting ? 'var(--color-text-faint)' : 'var(--accent-teal)', cursor: submitting ? 'default' : 'pointer' }}
                        >
                            {submitting ? 'Adding...' : 'Add to Wantlist'}
                        </button>
                    </div>
                </form>
            </div>
        </div>
    );
}
