import { RoiResult } from '../../types/roi';

interface PricingDisplayProps {
    roi: RoiResult;
}

export function PricingDisplay({ roi }: PricingDisplayProps) {
    const {
        currentValue,
        potentialValue,
        estimatedProfit,
        priceSource,
        recommendation,
        isStale,
        lastUpdated
    } = roi;

    const formatCurrency = (val: number) => `$${val.toFixed(2)}`;

    if (priceSource === 'none') {
        return (
            <div className="cg-components-pricing-pricingdisplay-1" >
                No price data available for this issue/grade.
            </div>
        );
    }

    return (
        <div className="cg-components-pricing-pricingdisplay-2" >
            <div className="cg-components-pricing-pricingdisplay-3" >
                <div>
                    <div className="cg-components-pricing-pricingdisplay-4" >Recommendation</div>
                    <div className="cg-components-pricing-pricingdisplay-5" >
                        <RecommendationBadge recommendation={recommendation} />
                    </div>
                </div>
                <div className="cg-components-pricing-pricingdisplay-6" >
                    <SourceBadge source={priceSource} />
                    {isStale && (
                        <div className="cg-components-pricing-pricingdisplay-7" >
                            ⚠ Price data may be out of date
                        </div>
                    )}
                    {lastUpdated && !isStale && (
                        <div className="cg-components-pricing-pricingdisplay-8" >
                            Updated: {new Date(lastUpdated * 1000).toLocaleDateString()}
                        </div>
                    )}
                </div>
            </div>

            <div className="cg-components-pricing-pricingdisplay-9" >
                <div>
                    <div className="cg-components-pricing-pricingdisplay-10" >Current Value</div>
                    <div className="cg-components-pricing-pricingdisplay-11" >{formatCurrency(currentValue)}</div>
                </div>
                <div>
                    <div className="cg-components-pricing-pricingdisplay-12" >Potential Value</div>
                    <div className="cg-components-pricing-pricingdisplay-13" >{formatCurrency(potentialValue)}</div>
                </div>
                <div>
                    <div className="cg-components-pricing-pricingdisplay-14" >Est. Profit</div>
                    <div className="cg-components-pricing-pricingdisplay-15" style={{ color: estimatedProfit > 0 ? 'var(--color-success)' : estimatedProfit < 0 ? 'var(--color-danger)' : 'var(--accent-blue)' }}>
                        {formatCurrency(estimatedProfit)}
                    </div>
                </div>
            </div>

            {roi.reasoningTags && roi.reasoningTags.length > 0 && (
                <div className="cg-components-pricing-pricingdisplay-16" >
                    <div className="cg-components-pricing-pricingdisplay-17" >
                        {roi.reasoningTags.map(tag => {
                            if (tag === 'cap_page_quality') return "Page quality limits potential grade. ";
                            if (tag === 'cap_staples') return "Staple condition limits the upside. ";
                            if (tag === 'non_pressable_dominant') return "Most defects are not pressable. ";
                            return "";
                        })}
                    </div>
                </div>
            )}
        </div>
    );
}

function SourceBadge({ source }: { source: string }) {
    const styles: Record<string, { bg: string, color: string, label: string }> = {
        static: { bg: 'var(--color-surface-2)', color: 'var(--color-text-secondary)', label: 'Static Price' },
        live: { bg: 'color-mix(in srgb, var(--accent-teal) 12%, transparent)', color: 'var(--accent-teal-soft)', label: 'Live Price' },
        mixed: { bg: 'var(--info-subtle)', color: 'var(--info)', label: 'Mixed Pricing' },
        none: { bg: 'var(--color-surface-2)', color: 'var(--color-text-muted)', label: 'No Data' }
    };

    const style = styles[source] || styles.none;

    return (
        <span className="cg-components-pricing-pricingdisplay-18" style={{ backgroundColor: style.bg, color: style.color }}>
            {style.label}
        </span>
    );
}

function RecommendationBadge({ recommendation }: { recommendation: string }) {
    let bg = 'var(--color-surface-2)';
    let color = 'var(--color-text-secondary)';
    const label = recommendation.replace('_', ' ');

    if (recommendation === 'slab_candidate') {
        bg = 'var(--color-success-light)';
        color = 'var(--color-success)';
    } else if (recommendation === 'bulk_bin') {
        bg = 'var(--color-warning-light)';
        color = 'var(--accent-yellow)';
    } else if (recommendation === 'list_raw') {
        bg = 'color-mix(in srgb, var(--accent-teal) 20%, transparent)';
        color = 'var(--accent-teal)';
    }

    return (
        <span className="cg-components-pricing-pricingdisplay-19" style={{ color: color, backgroundColor: bg }}>
            {label}
        </span>
    );
}
