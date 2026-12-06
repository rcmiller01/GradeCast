import { AnalyzeResponse } from '../../types/nodeTypes';

interface IdentityDisplayProps {
    result: AnalyzeResponse;
    onChangeEdition?: () => void;
}

export function IdentityDisplay({ result, onChangeEdition }: IdentityDisplayProps) {
    const isVariant = result.variant_detected || (result.candidates && result.candidates.length > 1);
    const variantName = result.candidates?.find(c => c.id === result.issue_id)?.name;

    // Extract base title and variant info if possible
    // Note: This relies on how we formatted names in the backend
    const displayTitle = result.comic_name || 'Unknown Comic';
    const displayIssue = result.issue_number ? `#${result.issue_number}` : '';

    // Simple parsing to hide redundant info if name is fully qualified
    // But for now, let's trust the props

    return (
        <div className="cg-components-scan-identitydisplay-1" >
            <div>
                <h2 className="cg-components-scan-identitydisplay-2" >
                    {displayTitle} {displayIssue}
                </h2>
                <div className="cg-components-scan-identitydisplay-3" >
                    <span className="cg-components-scan-identitydisplay-4" >
                        {result.publisher} • {result.publication_year}
                    </span>

                    {isVariant && (
                        <span className="cg-components-scan-identitydisplay-5" >
                            {variantName || 'Variant'}
                        </span>
                    )}
                </div>
            </div>

            {onChangeEdition && isVariant && (
                <button
                    onClick={onChangeEdition}
                    title="Change Edition / Variant"
                    className="cg-components-scan-identitydisplay-6"
                >
                    <span>Change Edition</span>
                </button>
            )}
        </div>
    );
}
