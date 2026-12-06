import { useState } from 'react';
import { ComicSearch } from './ComicSearch';
import type { ComicSearchResult } from '../../services/comicSearch';

export interface CollectionItemFormData {
    title: string;
    issue_number: string;
    publisher: string;
    year?: number;
    volume?: number;
    variant?: string;
    state: 'owned' | 'wishlist' | 'disposed';
    notes?: string;
    tags?: string[];

    // Owned details
    acquisition_cost?: number;
    acquisition_date?: string;
    acquisition_source?: string;
    location?: string;
    raw_grade?: number;
    is_slabbed?: boolean;
    slab_grade?: number;
    slab_company?: string;
}

interface CollectionFormProps {
    initialData?: Partial<CollectionItemFormData>;
    onSubmit: (data: CollectionItemFormData) => void | Promise<void>;
    onCancel?: () => void;
    submitLabel?: string;
}

const ACQUISITION_SOURCES = [
    { value: 'purchase_lcs', label: 'Local Comic Shop' },
    { value: 'purchase_online', label: 'Online (eBay, etc.)' },
    { value: 'purchase_convention', label: 'Convention' },
    { value: 'trade', label: 'Trade' },
    { value: 'gift', label: 'Gift' },
    { value: 'inheritance', label: 'Inheritance' },
    { value: 'other', label: 'Other' },
];

const SLAB_COMPANIES = ['CGC', 'CBCS', 'PGX', 'Other'];

export function CollectionForm({ initialData, onSubmit, onCancel, submitLabel = 'Save' }: CollectionFormProps) {
    const [formData, setFormData] = useState<CollectionItemFormData>({
        title: initialData?.title || '',
        issue_number: initialData?.issue_number || '',
        publisher: initialData?.publisher || '',
        year: initialData?.year,
        volume: initialData?.volume,
        variant: initialData?.variant || '',
        state: initialData?.state || 'owned',
        notes: initialData?.notes || '',
        tags: initialData?.tags || [],
        acquisition_cost: initialData?.acquisition_cost,
        acquisition_date: initialData?.acquisition_date,
        acquisition_source: initialData?.acquisition_source || 'other',
        location: initialData?.location || '',
        raw_grade: initialData?.raw_grade,
        is_slabbed: initialData?.is_slabbed || false,
        slab_grade: initialData?.slab_grade,
        slab_company: initialData?.slab_company || '',
    });

    const [isSubmitting, setIsSubmitting] = useState(false);
    const [showSearch, setShowSearch] = useState(false);

    const handleComicSelect = (comic: ComicSearchResult) => {
        setFormData(prev => ({
            ...prev,
            title: comic.series_name,
            issue_number: comic.issue_number,
            publisher: comic.publisher,
            year: comic.year,
            variant: comic.variant || prev.variant,
        }));
        setShowSearch(false);
    };

    const handleChange = (field: keyof CollectionItemFormData, value: CollectionItemFormData[keyof CollectionItemFormData]) => {
        setFormData(prev => ({ ...prev, [field]: value }));
    };

    const handleSubmit = async (e: React.FormEvent) => {
        e.preventDefault();
        setIsSubmitting(true);
        try {
            await onSubmit(formData);
        } finally {
            setIsSubmitting(false);
        }
    };

    const inputStyle: React.CSSProperties = {
        width: '100%',
        padding: '0.5rem',
        border: '1px solid var(--color-border-dark)',
        borderRadius: '0.375rem',
        fontSize: '1rem',
    };

    const labelStyle: React.CSSProperties = {
        display: 'block',
        marginBottom: '0.5rem',
        fontWeight: '500',
        color: 'var(--color-text)',
    };

    const fieldStyle: React.CSSProperties = {
        marginBottom: '1rem',
    };

    return (
        <form onSubmit={handleSubmit} className="cg-components-collection-collectionform-1" >
            <div className="cg-components-collection-collectionform-2" >
                <h2 className="cg-components-collection-collectionform-3" >
                    {initialData ? 'Edit Comic' : 'Add to Collection'}
                </h2>
                {!showSearch && (
                    <button
                        type="button"
                        onClick={() => setShowSearch(true)}
                        className="cg-components-collection-collectionform-4"
                    >
                        🔍 Search Database
                    </button>
                )}
            </div>

            {/* Comic Search Component */}
            {showSearch && (
                <ComicSearch
                    onSelect={handleComicSelect}
                    onClose={() => setShowSearch(false)}
                />
            )}

            {/* Basic Info */}
            <div className="cg-components-collection-collectionform-5" >
                <h3 className="cg-components-collection-collectionform-6" >
                    Comic Information
                </h3>

                <div style={fieldStyle}>
                    <label style={labelStyle}>Title *</label>
                    <input
                        type="text"
                        value={formData.title}
                        onChange={(e) => handleChange('title', e.target.value)}
                        style={inputStyle}
                        required
                        placeholder="e.g., Amazing Spider-Man"
                    />
                </div>

                <div className="cg-components-collection-collectionform-7" >
                    <div style={fieldStyle}>
                        <label style={labelStyle}>Publisher</label>
                        <input
                            type="text"
                            value={formData.publisher}
                            onChange={(e) => handleChange('publisher', e.target.value)}
                            style={inputStyle}
                            placeholder="e.g., Marvel"
                        />
                    </div>

                    <div style={fieldStyle}>
                        <label style={labelStyle}>Issue #</label>
                        <input
                            type="text"
                            value={formData.issue_number}
                            onChange={(e) => handleChange('issue_number', e.target.value)}
                            style={inputStyle}
                            placeholder="e.g., 300"
                        />
                    </div>
                </div>

                <div className="cg-components-collection-collectionform-8" >
                    <div style={fieldStyle}>
                        <label style={labelStyle}>Year</label>
                        <input
                            type="number"
                            value={formData.year || ''}
                            onChange={(e) => handleChange('year', e.target.value ? parseInt(e.target.value) : undefined)}
                            style={inputStyle}
                            placeholder="e.g., 1988"
                        />
                    </div>

                    <div style={fieldStyle}>
                        <label style={labelStyle}>Volume</label>
                        <input
                            type="number"
                            value={formData.volume || ''}
                            onChange={(e) => handleChange('volume', e.target.value ? parseInt(e.target.value) : undefined)}
                            style={inputStyle}
                            placeholder="1"
                        />
                    </div>

                    <div style={fieldStyle}>
                        <label style={labelStyle}>Variant</label>
                        <input
                            type="text"
                            value={formData.variant}
                            onChange={(e) => handleChange('variant', e.target.value)}
                            style={inputStyle}
                            placeholder="e.g., McFarlane Cover"
                        />
                    </div>
                </div>

                <div style={fieldStyle}>
                    <label style={labelStyle}>State</label>
                    <select
                        value={formData.state}
                        onChange={(e) => handleChange('state', e.target.value)}
                        style={inputStyle}
                    >
                        <option value="owned">Owned</option>
                        <option value="wishlist">Wishlist</option>
                        <option value="disposed">Disposed</option>
                    </select>
                </div>
            </div>

            {/* Owned Details */}
            {formData.state === 'owned' && (
                <div className="cg-components-collection-collectionform-9" >
                    <h3 className="cg-components-collection-collectionform-10" >
                        Acquisition Details
                    </h3>

                    <div className="cg-components-collection-collectionform-11" >
                        <div style={fieldStyle}>
                            <label style={labelStyle}>
                                Purchase Price
                                <span className="cg-components-collection-collectionform-12" >
                                    (for ROI tracking)
                                </span>
                            </label>
                            <input
                                type="number"
                                step="0.01"
                                value={formData.acquisition_cost || ''}
                                onChange={(e) => handleChange('acquisition_cost', e.target.value ? parseFloat(e.target.value) : undefined)}
                                style={inputStyle}
                                placeholder="0.00"
                            />
                        </div>

                        <div style={fieldStyle}>
                            <label style={labelStyle}>Purchase Date</label>
                            <input
                                type="date"
                                value={formData.acquisition_date || ''}
                                onChange={(e) => handleChange('acquisition_date', e.target.value)}
                                style={inputStyle}
                            />
                        </div>
                    </div>

                    <div className="cg-components-collection-collectionform-13" >
                        <div style={fieldStyle}>
                            <label style={labelStyle}>Source</label>
                            <select
                                value={formData.acquisition_source}
                                onChange={(e) => handleChange('acquisition_source', e.target.value)}
                                style={inputStyle}
                            >
                                {ACQUISITION_SOURCES.map(source => (
                                    <option key={source.value} value={source.value}>
                                        {source.label}
                                    </option>
                                ))}
                            </select>
                        </div>

                        <div style={fieldStyle}>
                            <label style={labelStyle}>Storage Location</label>
                            <input
                                type="text"
                                value={formData.location}
                                onChange={(e) => handleChange('location', e.target.value)}
                                style={inputStyle}
                                placeholder="e.g., Box 3"
                            />
                        </div>
                    </div>

                    <div style={fieldStyle}>
                        <label className="cg-components-collection-collectionform-14" style={{ ...labelStyle }}>
                            <input
                                type="checkbox"
                                checked={formData.is_slabbed}
                                onChange={(e) => handleChange('is_slabbed', e.target.checked)}
                                className="cg-components-collection-collectionform-15"
                            />
                            Slabbed/Graded
                        </label>
                    </div>

                    {formData.is_slabbed && (
                        <div className="cg-components-collection-collectionform-16" >
                            <div style={fieldStyle}>
                                <label style={labelStyle}>Slab Grade</label>
                                <input
                                    type="number"
                                    step="0.5"
                                    min="0.5"
                                    max="10"
                                    value={formData.slab_grade || ''}
                                    onChange={(e) => handleChange('slab_grade', e.target.value ? parseFloat(e.target.value) : undefined)}
                                    style={inputStyle}
                                    placeholder="9.8"
                                />
                            </div>

                            <div style={fieldStyle}>
                                <label style={labelStyle}>Grading Company</label>
                                <select
                                    value={formData.slab_company}
                                    onChange={(e) => handleChange('slab_company', e.target.value)}
                                    style={inputStyle}
                                >
                                    <option value="">Select...</option>
                                    {SLAB_COMPANIES.map(company => (
                                        <option key={company} value={company}>
                                            {company}
                                        </option>
                                    ))}
                                </select>
                            </div>
                        </div>
                    )}

                    {!formData.is_slabbed && (
                        <div style={fieldStyle}>
                            <label style={labelStyle}>
                                Your Grade Estimate
                                <span className="cg-components-collection-collectionform-17" >
                                    (0.5 - 10.0)
                                </span>
                            </label>
                            <input
                                type="number"
                                step="0.5"
                                min="0.5"
                                max="10"
                                value={formData.raw_grade || ''}
                                onChange={(e) => handleChange('raw_grade', e.target.value ? parseFloat(e.target.value) : undefined)}
                                style={inputStyle}
                                placeholder="e.g., 8.5"
                            />
                        </div>
                    )}
                </div>
            )}

            {/* Notes */}
            <div style={fieldStyle}>
                <label style={labelStyle}>Notes</label>
                <textarea
                    value={formData.notes}
                    onChange={(e) => handleChange('notes', e.target.value)}
                    className="cg-components-collection-collectionform-18" style={{ ...inputStyle }}
                    placeholder="Any additional notes..."
                />
            </div>

            {/* Actions */}
            <div className="cg-components-collection-collectionform-19" >
                {onCancel && (
                    <button
                        type="button"
                        onClick={onCancel}
                        className="cg-components-collection-collectionform-20"
                    >
                        Cancel
                    </button>
                )}
                <button
                    type="submit"
                    disabled={isSubmitting || !formData.title}
                    className="cg-components-collection-collectionform-21" style={{ backgroundColor: formData.title ? 'var(--accent-teal)' : 'var(--color-border-dark)', cursor: formData.title ? 'pointer' : 'not-allowed' }}
                >
                    {isSubmitting ? 'Saving...' : submitLabel}
                </button>
            </div>
        </form>
    );
}
