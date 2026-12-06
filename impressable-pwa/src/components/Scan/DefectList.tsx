import { Defect } from '../../types/nodeTypes';
import { CommunityStatsBadge } from './CommunityStatsBadge';
import { getAnnotationStyleFor } from '../../data/annotationStyles';
import { ProGate } from './ProGate';

interface DefectListProps {
    defects: Defect[];
    onDefectClick?: (defect: Defect) => void;
    isPro?: boolean;
}

export function DefectList({ defects, onDefectClick, isPro = false }: DefectListProps) {
    if (defects.length === 0) {
        return <p>No defects detected.</p>;
    }

    return (
        <ul className="cg-components-scan-defectlist-1" >
            {defects.map((defect) => {
                const style = getAnnotationStyleFor(defect.type);
                const categoryLabel = style.category.replace(/_/g, ' ');
                const isCleanable = defect.fix_method_category === 'cleaning';
                // Prefer the server-resolved `pressable` boolean (from the
                // subtype resolver) when available; fall back to the legacy
                // categorical `pressability` field for older payloads.
                const pressable = defect.pressable !== undefined
                    ? defect.pressable
                    : ['high', 'medium'].includes(defect.pressability);
                // Show the resolved subtype name when it differs from the
                // class label (e.g., "Spine Tick" under a spine_stress class).
                const showSubtype = defect.subtype_name && defect.subtype !== defect.type;
                return (
                    <li key={defect.id}
                        onClick={() => onDefectClick?.(defect)}
                        className="cg-components-scan-defectlist-2" style={{ border: `1px solid ${style.stroke}`, cursor: onDefectClick ? 'pointer' : 'default' }}
                        onMouseEnter={e => onDefectClick && (e.currentTarget.style.backgroundColor = 'var(--color-surface-2)')}
                        onMouseLeave={e => onDefectClick && (e.currentTarget.style.backgroundColor = 'var(--color-surface)')}
                    >
                        <div className="cg-components-scan-defectlist-3" >
                            <strong>{style.label}</strong>
                            <span className="cg-components-scan-defectlist-4" style={{ border: `1px solid ${style.stroke}`, color: style.stroke, backgroundColor: style.fill }}>
                                {categoryLabel}
                            </span>
                        </div>
                        {showSubtype && (
                            <div className="cg-components-scan-defectlist-5" >
                                Subtype: <span className="cg-components-scan-defectlist-6" >{defect.subtype_name}</span>
                            </div>
                        )}
                        <div className="cg-components-scan-defectlist-7" >
                            {defect.severity && (
                                <span className="cg-components-scan-defectlist-8" style={{ backgroundColor: getSeverityColor(defect.severity) }}>
                                    {defect.severity.toUpperCase()}
                                </span>
                            )}
                            <span>
                                Fix: <ProGate isPro={isPro}>{defect.fix_method_category.replace(/_/g, ' ')}</ProGate>
                            </span>
                            {isCleanable ? (
                                <span className="cg-components-scan-defectlist-9" ><ProGate isPro={isPro}>Cleanable</ProGate></span>
                            ) : (
                                <span style={{ color: pressable ? 'var(--color-success)' : 'var(--color-danger)' }}>
                                    Pressable: <ProGate isPro={isPro}>{pressable ? 'Yes' : 'No'}</ProGate>
                                </span>
                            )}
                        </div>
                        <CommunityStatsBadge defectType={defect.type} />
                    </li>
                );
            })}
        </ul>
    );
}

function getSeverityColor(severity: string): string {
    const colors: Record<string, string> = {
        'minor': 'var(--color-success)',
        'moderate': 'var(--accent-yellow)',
        'major': 'var(--color-danger)',
        'critical': 'var(--color-danger)',
        'severe': 'var(--color-danger)'
    };
    return colors[severity.toLowerCase()] || 'var(--accent-blue)';
}
