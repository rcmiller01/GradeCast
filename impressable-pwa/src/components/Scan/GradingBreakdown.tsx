import React from 'react';

interface GradingBreakdownProps {
    deductionBreakdown?: Record<string, number>;
    capsApplied?: string[];
}

export const GradingBreakdown: React.FC<GradingBreakdownProps> = ({ deductionBreakdown, capsApplied }) => {
    if ((!deductionBreakdown || Object.keys(deductionBreakdown).length === 0) && (!capsApplied || capsApplied.length === 0)) {
        return null;
    }

    return (
        <div className="cg-components-scan-gradingbreakdown-1" >
            <h4 className="cg-components-scan-gradingbreakdown-2" >
                Grading Logic Breakdown
            </h4>

            {deductionBreakdown && Object.keys(deductionBreakdown).length > 0 && (
                <div className="cg-components-scan-gradingbreakdown-3" >
                    <p className="cg-components-scan-gradingbreakdown-4" >
                        Deductions
                    </p>
                    <ul className="cg-components-scan-gradingbreakdown-5" >
                        {Object.entries(deductionBreakdown).map(([category, amount]) => (
                            <li key={category} className="cg-components-scan-gradingbreakdown-6" >
                                <span className="cg-components-scan-gradingbreakdown-7" >{category}</span>
                                <span className="cg-components-scan-gradingbreakdown-8" >-{amount.toFixed(2)}</span>
                            </li>
                        ))}
                    </ul>
                </div>
            )}

            {capsApplied && capsApplied.length > 0 && (
                <div>
                    <p className="cg-components-scan-gradingbreakdown-9" >
                        Caps Applied
                    </p>
                    <ul className="cg-components-scan-gradingbreakdown-10" >
                        {capsApplied.map((cap, index) => (
                            <li key={index} className="cg-components-scan-gradingbreakdown-11" >
                                <span className="cg-components-scan-gradingbreakdown-12" >⚠️</span>
                                {formatCapString(cap)}
                            </li>
                        ))}
                    </ul>
                </div>
            )}
        </div>
    );
};

function formatCapString(cap: string): string {
    // e.g. "page_quality:cream" -> "Page Quality (Cream)"
    // e.g. "staple_rust" -> "Staple Rust"
    if (cap.includes(':')) {
        const [type, value] = cap.split(':');
        return `${formatLabel(type)} (${formatLabel(value)})`;
    }
    return formatLabel(cap);
}

function formatLabel(str: string): string {
    return str.split('_').map(word => word.charAt(0).toUpperCase() + word.slice(1)).join(' ');
}
