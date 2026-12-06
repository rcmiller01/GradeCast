/**
 * Upgrade Page
 *
 * Pro subscription upgrade flow with Stripe integration.
 * Phase 2.5: Revenue Foundation
 */

import { useState, useEffect } from 'react';
import { useAuth } from '../contexts/AuthContext';
import { API_BASE_URL } from '../api/nodeApi';
import { toast } from 'sonner';

interface ProFeatures {
    tier: string;
    price: number;
    currency: string;
    interval: string;
    features: string[];
    trial_days: number;
}

interface SubscriptionStatus {
    is_pro: boolean;
    subscription_id: string | null;
    status: string;
    current_period_end: number | null;
    cancel_at_period_end: boolean;
}

export function UpgradePage() {
    const { user } = useAuth();
    const [features, setFeatures] = useState<ProFeatures | null>(null);
    const [status, setStatus] = useState<SubscriptionStatus | null>(null);
    const [loading, setLoading] = useState(true);
    const [processing, setProcessing] = useState(false);

    useEffect(() => {
        loadData();
    }, [user]);

    const loadData = async () => {
        setLoading(true);
        try {
            // Fetch Pro features
            const featuresRes = await fetch(`${API_BASE_URL}/subscription/features`);
            if (featuresRes.ok) {
                setFeatures(await featuresRes.json());
            }

            // Fetch subscription status if logged in
            if (user?.userId) {
                const statusRes = await fetch(`${API_BASE_URL}/subscription/status/${user.userId}`);
                if (statusRes.ok) {
                    setStatus(await statusRes.json());
                }
            }
        } catch (err) {
            console.error('Failed to load subscription data:', err);
        } finally {
            setLoading(false);
        }
    };

    const handleUpgrade = async () => {
        if (!user) {
            toast.error('Please sign in to upgrade');
            return;
        }

        setProcessing(true);
        try {
            const response = await fetch(`${API_BASE_URL}/subscription/create-checkout`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    user_id: user.userId,
                    success_url: `${window.location.origin}/upgrade?success=true`,
                    cancel_url: `${window.location.origin}/upgrade?canceled=true`,
                })
            });

            if (response.ok) {
                const data = await response.json();
                // Redirect to Stripe checkout
                window.location.href = data.checkout_url;
            } else {
                toast.error('Failed to start checkout');
            }
        } catch {
            toast.error('Failed to connect to payment service');
        } finally {
            setProcessing(false);
        }
    };

    const handleManageSubscription = async () => {
        if (!user) return;

        setProcessing(true);
        try {
            const response = await fetch(`${API_BASE_URL}/subscription/customer-portal`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    user_id: user.userId,
                    return_url: `${window.location.origin}/upgrade`,
                })
            });

            if (response.ok) {
                const data = await response.json();
                window.location.href = data.portal_url;
            } else {
                toast.error('Failed to open subscription management');
            }
        } catch {
            toast.error('Failed to connect to service');
        } finally {
            setProcessing(false);
        }
    };

    // Demo mode activation
    const handleDemoActivation = async () => {
        if (!user) {
            toast.error('Please sign in first');
            return;
        }

        try {
            const response = await fetch(`${API_BASE_URL}/subscription/demo/activate/${user.userId}`, {
                method: 'POST'
            });

            if (response.ok) {
                toast.success('Demo Pro subscription activated!');
                loadData();
            }
        } catch {
            toast.error('Failed to activate demo');
        }
    };

    // Check for success/cancel URL params
    useEffect(() => {
        const params = new URLSearchParams(window.location.search);
        if (params.get('success') === 'true') {
            toast.success('Welcome to GradeCast Pro!');
            // Clear URL params
            window.history.replaceState({}, '', '/upgrade');
            loadData();
        } else if (params.get('canceled') === 'true') {
            toast.info('Checkout canceled');
            window.history.replaceState({}, '', '/upgrade');
        }
    }, []);

    if (loading) {
        return (
            <div className="cg-routes-upgradepage-1" >
                <p>Loading...</p>
            </div>
        );
    }

    const isPro = status?.is_pro;

    return (
        <div className="cg-routes-upgradepage-2" >
            {/* Header */}
            <div className="cg-routes-upgradepage-3" >
                <h1 className="cg-routes-upgradepage-4" >
                    {isPro ? 'You\'re a Pro!' : 'Upgrade to Pro'}
                </h1>
                <p className="cg-routes-upgradepage-5" >
                    {isPro
                        ? 'Thank you for supporting GradeCast!'
                        : 'Unlock the full potential of your comic collection'
                    }
                </p>
            </div>

            {/* Subscription Status Card */}
            {isPro && status && (
                <div className="cg-routes-upgradepage-6" >
                    <div className="cg-routes-upgradepage-7" >
                        <div>
                            <div className="cg-routes-upgradepage-8" >
                                Pro Subscription Active
                            </div>
                            {status.current_period_end && (
                                <div className="cg-routes-upgradepage-9" >
                                    {status.cancel_at_period_end
                                        ? `Cancels on ${new Date(status.current_period_end * 1000).toLocaleDateString()}`
                                        : `Renews on ${new Date(status.current_period_end * 1000).toLocaleDateString()}`
                                    }
                                </div>
                            )}
                        </div>
                        <button
                            onClick={handleManageSubscription}
                            disabled={processing}
                            className="cg-routes-upgradepage-10" style={{ cursor: processing ? 'default' : 'pointer' }}
                        >
                            Manage Subscription
                        </button>
                    </div>
                </div>
            )}

            {/* Pricing Card */}
            <div className="cg-routes-upgradepage-11" >
                {/* Header */}
                <div className="cg-routes-upgradepage-12" >
                    <div className="cg-routes-upgradepage-13" >
                        GRADECAST PRO
                    </div>
                    <div className="cg-routes-upgradepage-14" >
                        ${features?.price || 9.99}
                        <span className="cg-routes-upgradepage-15" >/month</span>
                    </div>
                    {features?.trial_days && !isPro && (
                        <div className="cg-routes-upgradepage-16" >
                            {features.trial_days}-day free trial
                        </div>
                    )}
                </div>

                {/* Features */}
                <div className="cg-routes-upgradepage-17" >
                    <ul className="cg-routes-upgradepage-18" >
                        {(features?.features || []).map((feature, idx) => (
                            <li
                                key={idx}
                                className="cg-routes-upgradepage-19" style={{ borderBottom: idx < (features?.features.length || 0) - 1 ? '1px solid var(--color-border)' : 'none' }}
                            >
                                <span className="cg-routes-upgradepage-20" >
                                    ✓
                                </span>
                                <span className="cg-routes-upgradepage-21" >{feature}</span>
                            </li>
                        ))}
                    </ul>

                    {/* CTA Button */}
                    {!isPro && (
                        <button
                            onClick={handleUpgrade}
                            disabled={processing || !user}
                            className="cg-routes-upgradepage-22" style={{ backgroundColor: processing ? 'var(--color-text-faint)' : 'var(--accent-teal)', cursor: processing || !user ? 'default' : 'pointer' }}
                        >
                            {processing
                                ? 'Processing...'
                                : user
                                    ? `Start ${features?.trial_days || 7}-Day Free Trial`
                                    : 'Sign In to Upgrade'
                            }
                        </button>
                    )}

                    {!user && (
                        <p className="cg-routes-upgradepage-23" >
                            <a href="/auth" className="cg-routes-upgradepage-24" >Sign in</a> or create an account to subscribe
                        </p>
                    )}
                </div>
            </div>

            {/* Money-back guarantee */}
            <div className="cg-routes-upgradepage-25" >
                <div className="cg-routes-upgradepage-26" >
                    30-day money-back guarantee | Cancel anytime | No questions asked
                </div>
            </div>

            {/* Comparison */}
            <div className="cg-routes-upgradepage-27" >
                <h2 className="cg-routes-upgradepage-28" >
                    Free vs Pro
                </h2>

                <div className="cg-routes-upgradepage-29" >
                    {/* Free Tier */}
                    <div className="cg-routes-upgradepage-30" >
                        <h3 className="cg-routes-upgradepage-31" >Free</h3>
                        <ul className="cg-routes-upgradepage-32" >
                            <li className="cg-routes-upgradepage-33" >✓ Basic grading analysis</li>
                            <li className="cg-routes-upgradepage-34" >✓ Local collection storage</li>
                            <li className="cg-routes-upgradepage-35" >✓ Static price estimates</li>
                            <li className="cg-routes-upgradepage-36" >✗ Live market data</li>
                            <li className="cg-routes-upgradepage-37" >✗ Cloud sync</li>
                            <li className="cg-routes-upgradepage-38" >✗ Pressing recommendations</li>
                        </ul>
                    </div>

                    {/* Pro Tier */}
                    <div className="cg-routes-upgradepage-39" >
                        <h3 className="cg-routes-upgradepage-40" >
                            Pro
                            <span className="cg-routes-upgradepage-41" >
                                RECOMMENDED
                            </span>
                        </h3>
                        <ul className="cg-routes-upgradepage-42" >
                            <li className="cg-routes-upgradepage-43" >✓ Everything in Free</li>
                            <li className="cg-routes-upgradepage-44" >✓ Live eBay sold prices</li>
                            <li className="cg-routes-upgradepage-45" >✓ Personalized ROI analysis</li>
                            <li className="cg-routes-upgradepage-46" >✓ Pressing service matching</li>
                            <li className="cg-routes-upgradepage-47" >✓ Cloud backup & sync</li>
                            <li className="cg-routes-upgradepage-48" >✓ Priority support</li>
                        </ul>
                    </div>
                </div>
            </div>

            {/* Demo Mode (Dev only) */}
            {process.env.NODE_ENV === 'development' && user && !isPro && (
                <div className="cg-routes-upgradepage-49" >
                    <p className="cg-routes-upgradepage-50" >
                        Development Mode
                    </p>
                    <button
                        onClick={handleDemoActivation}
                        className="cg-routes-upgradepage-51"
                    >
                        Activate Demo Pro (30 days)
                    </button>
                </div>
            )}
        </div>
    );
}
