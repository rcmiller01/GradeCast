import { ComicIdentity } from '../../types/nodeTypes';

interface VariantSelectorProps {
    candidates: ComicIdentity[];
    currentSelection: ComicIdentity | null;
    onSelect: (variant: ComicIdentity) => void;
    onClose: () => void;
}

export function VariantSelector({ candidates, currentSelection, onSelect, onClose }: VariantSelectorProps) {

    // Filter out items without images if possible, or use fallback
    const validCandidates = candidates.filter(c => c.name);

    return (
        <div className="cg-components-scan-variantselector-1"  onClick={onClose}>
            <div className="cg-components-scan-variantselector-2"  onClick={e => e.stopPropagation()}>

                <h3 className="cg-components-scan-variantselector-3" >Select Variant</h3>
                <p className="cg-components-scan-variantselector-4" >
                    Multiple editions found. Which one matches your book?
                </p>

                <div className="cg-components-scan-variantselector-5" >
                    {validCandidates.map((c) => {
                        const isSelected = currentSelection ? c.id === currentSelection.id : false;
                        return (
                            <div
                                key={c.id}
                                className="cg-components-scan-variantselector-6" style={{ border: isSelected ? '2px solid var(--accent-teal)' : '1px solid var(--color-surface-2)', backgroundColor: isSelected ? 'color-mix(in srgb, var(--accent-teal) 12%, transparent)' : 'var(--color-surface)' }}
                                onClick={() => onSelect(c)}
                            >
                                <div className="cg-components-scan-variantselector-7" >
                                    {c.image_url ? (
                                        <img src={c.image_url} alt={c.name} className="cg-components-scan-variantselector-8"  loading="lazy" />
                                    ) : (
                                        <span className="cg-components-scan-variantselector-9" >?</span>
                                    )}
                                </div>
                                <div className="cg-components-scan-variantselector-10" style={{ fontWeight: isSelected ? 'bold' : 'normal' }}>
                                    {c.name}
                                </div>
                            </div>
                        );
                    })}
                </div>

                <div className="cg-components-scan-variantselector-11" >
                    <button
                        onClick={onClose}
                        className="cg-components-scan-variantselector-12"
                    >
                        Cancel
                    </button>
                </div>
            </div>
        </div>
    );
}
