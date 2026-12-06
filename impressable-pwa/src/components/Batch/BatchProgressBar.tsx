interface BatchProgressBarProps {
    current: number;
    total: number;
    isCancelled?: boolean;
}

export function BatchProgressBar({ current, total, isCancelled }: BatchProgressBarProps) {
    const percentage = Math.min(100, Math.max(0, (current / total) * 100));

    return (
        <div className="cg-components-batch-batchprogressbar-1" >
            <div className="cg-components-batch-batchprogressbar-2" >
                <span>Processing... {current} of {total}</span>
                {isCancelled && <span className="cg-components-batch-batchprogressbar-3" >Cancelling...</span>}
                <span>{Math.round(percentage)}%</span>
            </div>
            <div className="cg-components-batch-batchprogressbar-4" >
                <div
                    className="cg-components-batch-batchprogressbar-5" style={{ width: `${percentage}%`, backgroundColor: isCancelled ? 'var(--color-danger)' : 'var(--accent-teal)' }}
                />
            </div>
        </div>
    );
}
