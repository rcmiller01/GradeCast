/**
 * ROI Calculator Page
 *
 * Core Pro feature for calculating pressing/grading ROI.
 * Phase 2.5: Revenue Foundation
 */

import { useState, useEffect } from 'react';
import { calculateRoi, GradingSummary } from '../utils/roiCalc';
import { RoiInput, RoiResult } from '../types/roi';
import { API_BASE_URL } from '../api/nodeApi';

// Grade options for dropdowns
const GRADES = [
    '10.0', '9.9', '9.8', '9.6', '9.4', '9.2', '9.0',
    '8.5', '8.0', '7.5', '7.0', '6.5', '6.0',
    '5.5', '5.0', '4.5', '4.0', '3.5', '3.0',
    '2.5', '2.0', '1.8', '1.5', '1.0', '0.5'
];

interface PressingRecommendation {
    service_id: string;
    service_name: string;
    pressing_cost: number;
    total_cost: number;
    expected_value_increase: number;
    net_profit: number;
    roi_percentage: number;
    turnaround_days: string;
    reputation: string;
    recommended: boolean;
}

interface RecommendationResponse {
    current_grade: string;
    potential_grade: string;
    current_value: number;
    potential_value: number;
    expected_increase: number;
    worth_pressing: boolean;
    best_value_service: string | null;
    recommendations: PressingRecommendation[];
}

export function RoiCalculatorPage() {
    // Input state
    const [currentGrade, setCurrentGrade] = useState('7.0');
    const [potentialGrade, setPotentialGrade] = useState('8.5');
    const [currentValue, setCurrentValue] = useState<number>(50);
    const [pressingCost, setPressingCost] = useState<number>(20);
    const [gradingCost, setGradingCost] = useState<number>(30);
    const [shippingCost, setShippingCost] = useState<number>(15);

    // Results state
    const [result, setResult] = useState<RoiResult | null>(null);
    const [recommendations, setRecommendations] = useState<RecommendationResponse | null>(null);
    const [loading, setLoading] = useState(false);

    // Calculate ROI when inputs change
    useEffect(() => {
        const input: RoiInput = {
            issue: 'Calculator Input',
            currentGrade,
            potentialGrade,
            costs: {
                pressing: pressingCost,
                grading: gradingCost,
                shipping: shippingCost
            }
        };

        // Use static prices for now
        const summary: GradingSummary = {
            finalGrade: currentGrade,
            finalPotentialGrade: potentialGrade
        };

        const roiResult = calculateRoi(input, summary);
        setResult(roiResult);
    }, [currentGrade, potentialGrade, pressingCost, gradingCost, shippingCost]);

    // Fetch pressing service recommendations
    const fetchRecommendations = async () => {
        setLoading(true);
        try {
            const params = new URLSearchParams({
                current_grade: currentGrade,
                potential_grade: potentialGrade,
                current_value: currentValue.toString()
            });

            const response = await fetch(`${API_BASE_URL}/pressing/recommendations?${params}`);
            if (response.ok) {
                const data = await response.json();
                setRecommendations(data);
            }
        } catch (err) {
            console.error('Failed to fetch recommendations:', err);
        } finally {
            setLoading(false);
        }
    };

    useEffect(() => {
        if (currentValue > 0) {
            fetchRecommendations();
        }
    }, [currentGrade, potentialGrade, currentValue]);

    const getRecommendationColor = (rec: string) => {
        switch (rec) {
            case 'slab_candidate': return { bg: 'var(--color-success-light)', text: 'var(--color-success)', label: 'Worth Slabbing' };
            case 'list_raw': return { bg: 'var(--color-warning-light)', text: 'var(--accent-yellow)', label: 'List Raw' };
            case 'bulk_bin': return { bg: 'var(--color-error-light)', text: 'var(--color-danger)', label: 'Not Profitable' };
            default: return { bg: 'var(--color-surface-2)', text: 'var(--accent-blue)', label: 'Unknown' };
        }
    };

    const recStyle = result ? getRecommendationColor(result.recommendation) : null;

    return (
        <div className="cg-routes-roicalculatorpage-1" >
            <div className="cg-routes-roicalculatorpage-2" >
                <h1 className="cg-routes-roicalculatorpage-3" >ROI Calculator</h1>
                <p className="cg-routes-roicalculatorpage-4" >
                    Calculate the return on investment for pressing and grading your comics.
                </p>
            </div>

            <div className="cg-routes-roicalculatorpage-5" >
                {/* Input Panel */}
                <div className="cg-routes-roicalculatorpage-6" >
                    <h2 className="cg-routes-roicalculatorpage-7" >
                        Comic Details
                    </h2>

                    <div className="cg-routes-roicalculatorpage-8" >
                        <label className="cg-routes-roicalculatorpage-9" >
                            Current Grade
                        </label>
                        <select
                            value={currentGrade}
                            onChange={(e) => setCurrentGrade(e.target.value)}
                            className="cg-routes-roicalculatorpage-10"
                        >
                            {GRADES.map(g => (
                                <option key={g} value={g}>{g}</option>
                            ))}
                        </select>
                    </div>

                    <div className="cg-routes-roicalculatorpage-11" >
                        <label className="cg-routes-roicalculatorpage-12" >
                            Potential Grade (After Pressing)
                        </label>
                        <select
                            value={potentialGrade}
                            onChange={(e) => setPotentialGrade(e.target.value)}
                            className="cg-routes-roicalculatorpage-13"
                        >
                            {GRADES.map(g => (
                                <option key={g} value={g}>{g}</option>
                            ))}
                        </select>
                    </div>

                    <div className="cg-routes-roicalculatorpage-14" >
                        <label className="cg-routes-roicalculatorpage-15" >
                            Current Estimated Value ($)
                        </label>
                        <input
                            type="number"
                            value={currentValue}
                            onChange={(e) => setCurrentValue(parseFloat(e.target.value) || 0)}
                            min="0"
                            step="5"
                            className="cg-routes-roicalculatorpage-16"
                        />
                    </div>

                    <h3 className="cg-routes-roicalculatorpage-17" >
                        Costs
                    </h3>

                    <div className="cg-routes-roicalculatorpage-18" >
                        <div>
                            <label className="cg-routes-roicalculatorpage-19" >
                                Pressing ($)
                            </label>
                            <input
                                type="number"
                                value={pressingCost}
                                onChange={(e) => setPressingCost(parseFloat(e.target.value) || 0)}
                                min="0"
                                className="cg-routes-roicalculatorpage-20"
                            />
                        </div>
                        <div>
                            <label className="cg-routes-roicalculatorpage-21" >
                                Grading ($)
                            </label>
                            <input
                                type="number"
                                value={gradingCost}
                                onChange={(e) => setGradingCost(parseFloat(e.target.value) || 0)}
                                min="0"
                                className="cg-routes-roicalculatorpage-22"
                            />
                        </div>
                        <div>
                            <label className="cg-routes-roicalculatorpage-23" >
                                Shipping ($)
                            </label>
                            <input
                                type="number"
                                value={shippingCost}
                                onChange={(e) => setShippingCost(parseFloat(e.target.value) || 0)}
                                min="0"
                                className="cg-routes-roicalculatorpage-24"
                            />
                        </div>
                    </div>
                </div>

                {/* Results Panel */}
                <div>
                    {/* ROI Summary Card */}
                    {result && (
                        <div className="cg-routes-roicalculatorpage-25" >
                            <h2 className="cg-routes-roicalculatorpage-26" >
                                ROI Analysis
                            </h2>

                            {/* Recommendation Badge */}
                            {recStyle && (
                                <div className="cg-routes-roicalculatorpage-27" style={{ backgroundColor: recStyle.bg, color: recStyle.text }}>
                                    {recStyle.label}
                                </div>
                            )}

                            <div className="cg-routes-roicalculatorpage-28" >
                                <div className="cg-routes-roicalculatorpage-29" >
                                    <div className="cg-routes-roicalculatorpage-30" >Current Value</div>
                                    <div className="cg-routes-roicalculatorpage-31" >
                                        ${result.currentValue.toFixed(2)}
                                    </div>
                                    <div className="cg-routes-roicalculatorpage-32" >
                                        Grade: {result.currentGrade}
                                    </div>
                                </div>

                                <div className="cg-routes-roicalculatorpage-33" >
                                    <div className="cg-routes-roicalculatorpage-34" >Potential Value</div>
                                    <div className="cg-routes-roicalculatorpage-35" >
                                        ${result.potentialValue.toFixed(2)}
                                    </div>
                                    <div className="cg-routes-roicalculatorpage-36" >
                                        Grade: {result.potentialGrade}
                                    </div>
                                </div>
                            </div>

                            <div className="cg-routes-roicalculatorpage-37" style={{ backgroundColor: result.estimatedProfit > 0 ? 'var(--color-success-light)' : 'var(--color-error-light)' }}>
                                <div className="cg-routes-roicalculatorpage-38" style={{ color: result.estimatedProfit > 0 ? 'var(--color-success)' : 'var(--color-danger)' }}>
                                    Estimated Profit
                                </div>
                                <div className="cg-routes-roicalculatorpage-39" style={{ color: result.estimatedProfit > 0 ? 'var(--color-success)' : 'var(--color-danger)' }}>
                                    ${result.estimatedProfit.toFixed(2)}
                                </div>
                                <div className="cg-routes-roicalculatorpage-40" >
                                    After ${pressingCost + gradingCost + shippingCost} in costs
                                </div>
                            </div>

                            {result.reasoningTags && result.reasoningTags.length > 0 && (
                                <div className="cg-routes-roicalculatorpage-41" >
                                    <div className="cg-routes-roicalculatorpage-42" >
                                        Factors:
                                    </div>
                                    <div className="cg-routes-roicalculatorpage-43" >
                                        {result.reasoningTags.map((tag, i) => (
                                            <span
                                                key={i}
                                                className="cg-routes-roicalculatorpage-44"
                                            >
                                                {tag.replace(/_/g, ' ')}
                                            </span>
                                        ))}
                                    </div>
                                </div>
                            )}

                            <div className="cg-routes-roicalculatorpage-45" >
                                Price source: {result.priceSource}
                                {result.isStale && ' (stale data)'}
                            </div>
                        </div>
                    )}

                    {/* Pressing Service Recommendations */}
                    {recommendations && (
                        <div className="cg-routes-roicalculatorpage-46" >
                            <h2 className="cg-routes-roicalculatorpage-47" >
                                Pressing Services
                            </h2>

                            {recommendations.worth_pressing ? (
                                <div className="cg-routes-roicalculatorpage-48" >
                                    Pressing is recommended! Best value: <strong>{recommendations.best_value_service}</strong>
                                </div>
                            ) : (
                                <div className="cg-routes-roicalculatorpage-49" >
                                    Pressing may not be profitable for this book's value.
                                </div>
                            )}

                            {loading ? (
                                <div className="cg-routes-roicalculatorpage-50" >
                                    Loading recommendations...
                                </div>
                            ) : (
                                <div>
                                    {recommendations.recommendations.map((rec) => (
                                        <div
                                            key={rec.service_id}
                                            className="cg-routes-roicalculatorpage-51" style={{ backgroundColor: rec.recommended ? 'var(--color-success-light)' : 'transparent' }}
                                        >
                                            <div>
                                                <div className="cg-routes-roicalculatorpage-52" >
                                                    {rec.service_name}
                                                    {rec.recommended && (
                                                        <span className="cg-routes-roicalculatorpage-53" >
                                                            BEST VALUE
                                                        </span>
                                                    )}
                                                </div>
                                                <div className="cg-routes-roicalculatorpage-54" >
                                                    ${rec.pressing_cost} pressing | {rec.turnaround_days} days
                                                </div>
                                            </div>
                                            <div className="cg-routes-roicalculatorpage-55" >
                                                <div className="cg-routes-roicalculatorpage-56" style={{ color: rec.net_profit > 0 ? 'var(--color-success)' : 'var(--color-danger)' }}>
                                                    {rec.net_profit > 0 ? '+' : ''}${rec.net_profit.toFixed(0)}
                                                </div>
                                                <div className="cg-routes-roicalculatorpage-57" >
                                                    {rec.roi_percentage.toFixed(0)}% ROI
                                                </div>
                                            </div>
                                        </div>
                                    ))}
                                </div>
                            )}
                        </div>
                    )}
                </div>
            </div>

            {/* Pro Feature Notice */}
            <div className="cg-routes-roicalculatorpage-58" >
                <span className="cg-routes-roicalculatorpage-59" >PRO</span>
                <span className="cg-routes-roicalculatorpage-60" >
                    Unlock live market data, historical trends, and personalized recommendations with
                </span>
                <strong className="cg-routes-roicalculatorpage-61" > GradeCast Pro</strong>
                <span className="cg-routes-roicalculatorpage-62" > — $9.99/month</span>
            </div>
        </div>
    );
}
