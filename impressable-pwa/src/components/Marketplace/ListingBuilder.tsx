import { useState, useEffect } from 'react';
import { toast } from 'sonner';
import { useDebounce } from '../../hooks/useDebounce';
import type { CollectionItem } from '../../types/collection';
import type { ListingDraft, ListingResult, MarketplacePlatform, ListingFormat } from '../../types/marketplace';
import { buildListingDraftFromCollectionItem, publishListing } from '../../services/marketplaceService';
import { addListingDraft, updateListingDraft } from '../../storage/listingDB';

export interface ListingBuilderProps {
    item: CollectionItem | null;
    existingDraft?: ListingDraft;
    onClose: () => void;
    onSuccess: (draft: ListingDraft, result?: ListingResult) => void;
}

export function ListingBuilder({ item, existingDraft, onClose, onSuccess }: ListingBuilderProps) {
    const [platform, setPlatform] = useState<MarketplacePlatform>('ebay');
    const [format, setFormat] = useState<ListingFormat>('auction');
    const [durationDays, setDurationDays] = useState(7);
    const [priceOverride, setPriceOverride] = useState<string>('');
    const [title, setTitle] = useState('');
    const [description, setDescription] = useState('');
    const [errors, setErrors] = useState<Record<string, string>>({});
    const [isDirty, setIsDirty] = useState(false);
    const [isSaving, setIsSaving] = useState(false);
    const [isAutoSaving, setIsAutoSaving] = useState(false);
    const [isPublishing, setIsPublishing] = useState(false);
    const [lastSaved, setLastSaved] = useState<Date | null>(null);

    // Debounce form values for auto-save
    const debouncedTitle = useDebounce(title, 2000);
    const debouncedDescription = useDebounce(description, 2000);
    const debouncedPrice = useDebounce(priceOverride, 2000);
    const debouncedDuration = useDebounce(durationDays, 2000);
    const debouncedFormat = useDebounce(format, 2000);
    const debouncedPlatform = useDebounce(platform, 2000);

    // Auto-save effect
    useEffect(() => {
        if (!existingDraft || !isDirty || !item) return;

        const autoSave = async () => {
            setIsAutoSaving(true);
            try {
                const draft = buildListingDraftFromCollectionItem(item, {
                    platform: debouncedPlatform,
                    format: debouncedFormat,
                    durationDays: debouncedDuration,
                    priceOverride: debouncedPrice ? parseFloat(debouncedPrice) : undefined
                });

                draft.title = debouncedTitle;
                draft.description = debouncedDescription;
                draft.id = existingDraft.id;
                draft.createdAt = existingDraft.createdAt;

                await updateListingDraft(draft);
                setLastSaved(new Date());
                // Don't reset isDirty on auto-save, as we want to warn on close if not manually saved/published?
                // Actually, if it's saved to DB, it IS saved. So we can reset isDirty.
                setIsDirty(false);
            } catch (error) {
                console.error('Auto-save failed:', error);
            } finally {
                setIsAutoSaving(false);
            }
        };

        autoSave();
    }, [debouncedTitle, debouncedDescription, debouncedPrice, debouncedDuration, debouncedFormat, debouncedPlatform]);

    // Initialize form from existing draft or build from item
    useEffect(() => {
        if (existingDraft) {
            setPlatform(existingDraft.platform);
            setFormat(existingDraft.format);
            setDurationDays(existingDraft.durationDays);
            setPriceOverride(existingDraft.price.toString());
            setTitle(existingDraft.title);
            setDescription(existingDraft.description);
        } else if (item) {
            const draft = buildListingDraftFromCollectionItem(item, {
                platform,
                format,
                durationDays
            });
            setTitle(draft.title);
            setDescription(draft.description);
            setPriceOverride(''); // Leave empty to show suggestion
        }
    }, [item, existingDraft]);

    // Track changes
    useEffect(() => {
        if (!item && !existingDraft) return;
        setIsDirty(true);
    }, [platform, format, durationDays, priceOverride, title, description]);

    // Reset dirty state on initial load
    useEffect(() => {
        setIsDirty(false);
    }, [item?.id, existingDraft?.id]);

    if (!item) return null;

    const suggestedPrice = item.roi.potentialValue || item.roi.currentValue || 0;
    const finalPrice = priceOverride ? parseFloat(priceOverride) : suggestedPrice;

    const validate = (): boolean => {
        const newErrors: Record<string, string> = {};

        if (!title.trim()) {
            newErrors.title = 'Title is required';
        } else if (title.length > 80) {
            newErrors.title = 'Title must be 80 characters or less';
        }

        if (finalPrice <= 0) {
            newErrors.price = 'Price must be greater than 0';
        }

        setErrors(newErrors);
        return Object.keys(newErrors).length === 0;
    };

    const handleSaveDraft = async () => {
        if (!validate()) return;

        setIsSaving(true);
        try {
            const draft = buildListingDraftFromCollectionItem(item, {
                platform,
                format,
                durationDays,
                priceOverride: finalPrice
            });

            // Override with user edits
            draft.title = title;
            draft.description = description;

            if (existingDraft) {
                draft.id = existingDraft.id;
                draft.createdAt = existingDraft.createdAt;
                await updateListingDraft(draft);
            } else {
                await addListingDraft(draft);
            }

            onSuccess(draft);
            setIsDirty(false);
            toast.success('Draft saved successfully');
        } catch (error) {
            console.error('Failed to save draft:', error);
            setErrors({ submit: 'Failed to save draft' });
            toast.error('Failed to save draft');
        } finally {
            setIsSaving(false);
        }
    };

    const handlePublish = async () => {
        if (!validate()) return;

        if (!window.confirm('Are you sure you want to publish this listing? This action cannot be undone.')) {
            return;
        }

        setIsPublishing(true);
        try {
            const draft = buildListingDraftFromCollectionItem(item, {
                platform,
                format,
                durationDays,
                priceOverride: finalPrice
            });

            draft.title = title;
            draft.description = description;
            draft.status = 'ready';

            if (existingDraft) {
                draft.id = existingDraft.id;
                draft.createdAt = existingDraft.createdAt;
            }

            // Save draft first
            if (existingDraft) {
                await updateListingDraft(draft);
            } else {
                await addListingDraft(draft);
            }

            // Publish to marketplace (using provider pattern)
            const result = await publishListing(draft);

            // Update draft status based on result
            draft.status = result.success ? 'listed' : 'error';
            await updateListingDraft(draft);

            onSuccess(draft, result);
            setIsDirty(false);
            if (result.success) {
                toast.success('Listing published successfully!');
            } else {
                toast.error(`Failed to publish: ${result.error}`);
            }
        } catch (error) {
            console.error('Failed to publish listing:', error);
            setErrors({ submit: 'Failed to publish listing' });
            toast.error('Failed to publish listing');
        } finally {
            setIsPublishing(false);
        }
    };

    return (
        <div className="cg-components-marketplace-listingbuilder-1" >
            <div className="cg-components-marketplace-listingbuilder-2" >
                {/* Header */}
                <div className="cg-components-marketplace-listingbuilder-3" >
                    <h2 className="cg-components-marketplace-listingbuilder-4" >
                        {existingDraft ? 'Edit Listing' : 'Create Listing'}
                    </h2>
                    <p className="cg-components-marketplace-listingbuilder-5" >
                        {item.issue}
                    </p>
                </div>

                {/* Form */}
                <div className="cg-components-marketplace-listingbuilder-6" >
                    {/* Platform Selection */}
                    <div className="cg-components-marketplace-listingbuilder-7" >
                        <label className="cg-components-marketplace-listingbuilder-8" >
                            Marketplace Platform
                        </label>
                        <div className="cg-components-marketplace-listingbuilder-9" >
                            {(['ebay', 'comicconnect', 'mycomicshop'] as MarketplacePlatform[]).map(p => (
                                <label key={p} className="cg-components-marketplace-listingbuilder-10" >
                                    <input
                                        type="radio"
                                        value={p}
                                        checked={platform === p}
                                        onChange={(e) => setPlatform(e.target.value as MarketplacePlatform)}
                                        className="cg-components-marketplace-listingbuilder-11"
                                    />
                                    <span className="cg-components-marketplace-listingbuilder-12" >
                                        {p === 'mycomicshop' ? 'MyComicShop' : p === 'comicconnect' ? 'ComicConnect' : 'eBay'}
                                    </span>
                                </label>
                            ))}
                        </div>
                    </div>

                    {/* Listing Format */}
                    <div className="cg-components-marketplace-listingbuilder-13" >
                        <label className="cg-components-marketplace-listingbuilder-14" >
                            Listing Format
                        </label>
                        <div className="cg-components-marketplace-listingbuilder-15" >
                            <label className="cg-components-marketplace-listingbuilder-16" >
                                <input
                                    type="radio"
                                    value="auction"
                                    checked={format === 'auction'}
                                    onChange={(e) => setFormat(e.target.value as ListingFormat)}
                                    className="cg-components-marketplace-listingbuilder-17"
                                />
                                Auction
                            </label>
                            <label className="cg-components-marketplace-listingbuilder-18" >
                                <input
                                    type="radio"
                                    value="fixed_price"
                                    checked={format === 'fixed_price'}
                                    onChange={(e) => setFormat(e.target.value as ListingFormat)}
                                    className="cg-components-marketplace-listingbuilder-19"
                                />
                                Fixed Price
                            </label>
                        </div>
                    </div>

                    {/* Duration */}
                    <div className="cg-components-marketplace-listingbuilder-20" >
                        <label className="cg-components-marketplace-listingbuilder-21" >
                            Duration (days)
                        </label>
                        <select
                            value={durationDays}
                            onChange={(e) => setDurationDays(parseInt(e.target.value))}
                            className="cg-components-marketplace-listingbuilder-22"
                        >
                            {[3, 5, 7, 10, 14, 30].map(days => (
                                <option key={days} value={days}>{days} days</option>
                            ))}
                        </select>
                    </div>

                    {/* Price */}
                    <div className="cg-components-marketplace-listingbuilder-23" >
                        <label className="cg-components-marketplace-listingbuilder-24" >
                            Price (USD)
                        </label>
                        <input
                            type="number"
                            value={priceOverride}
                            onChange={(e) => setPriceOverride(e.target.value)}
                            placeholder={`Suggested: $${suggestedPrice.toFixed(2)}`}
                            step="0.01"
                            min="0"
                            className="cg-components-marketplace-listingbuilder-25" style={{ border: errors.price ? '1px solid var(--color-danger)' : '1px solid var(--color-border-dark)' }}
                        />
                        {errors.price && (
                            <div className="cg-components-marketplace-listingbuilder-26" >
                                {errors.price}
                            </div>
                        )}
                        <div className="cg-components-marketplace-listingbuilder-27" >
                            Final price: ${finalPrice.toFixed(2)}
                        </div>
                    </div>

                    {/* Title */}
                    <div className="cg-components-marketplace-listingbuilder-28" >
                        <label className="cg-components-marketplace-listingbuilder-29" >
                            Title
                        </label>
                        <input
                            type="text"
                            value={title}
                            onChange={(e) => setTitle(e.target.value)}
                            className="cg-components-marketplace-listingbuilder-30" style={{ border: errors.title ? '1px solid var(--color-danger)' : '1px solid var(--color-border-dark)' }}
                        />
                        {errors.title && (
                            <div className="cg-components-marketplace-listingbuilder-31" >
                                {errors.title}
                            </div>
                        )}
                    </div>

                    {/* Description */}
                    <div className="cg-components-marketplace-listingbuilder-32" >
                        <label className="cg-components-marketplace-listingbuilder-33" >
                            Description
                        </label>
                        <textarea
                            value={description}
                            onChange={(e) => setDescription(e.target.value)}
                            rows={8}
                            className="cg-components-marketplace-listingbuilder-34"
                        />
                    </div>

                    {/* Images Preview */}
                    {item.images && item.images.length > 0 && (
                        <div className="cg-components-marketplace-listingbuilder-35" >
                            <label className="cg-components-marketplace-listingbuilder-36" >
                                Images ({item.images.length})
                            </label>
                            <div className="cg-components-marketplace-listingbuilder-37" >
                                {item.images.map((_, idx) => (
                                    <div key={idx} className="cg-components-marketplace-listingbuilder-38" >
                                        #{idx + 1}
                                    </div>
                                ))}
                            </div>
                        </div>
                    )}

                    {/* Submit Error */}
                    {errors.submit && (
                        <div className="cg-components-marketplace-listingbuilder-39" >
                            {errors.submit}
                        </div>
                    )}
                </div>

                {/* Actions */}
                <div className="cg-components-marketplace-listingbuilder-40" >
                    {isAutoSaving && <span className="cg-components-marketplace-listingbuilder-41" >Saving...</span>}
                    {!isAutoSaving && lastSaved && <span className="cg-components-marketplace-listingbuilder-42" >Saved {lastSaved.toLocaleTimeString()}</span>}
                    <button
                        onClick={() => {
                            if (isDirty && !window.confirm('You have unsaved changes. Are you sure you want to close?')) {
                                return;
                            }
                            onClose();
                        }}
                        disabled={isSaving || isPublishing}
                        className="cg-components-marketplace-listingbuilder-43" style={{ cursor: isSaving || isPublishing ? 'not-allowed' : 'pointer', opacity: isSaving || isPublishing ? 0.5 : 1 }}
                    >
                        Cancel
                    </button>
                    <button
                        onClick={handleSaveDraft}
                        disabled={isSaving || isPublishing}
                        className="cg-components-marketplace-listingbuilder-44" style={{ cursor: isSaving || isPublishing ? 'not-allowed' : 'pointer', opacity: isSaving || isPublishing ? 0.5 : 1 }}
                    >
                        {isSaving ? 'Saving...' : 'Save Draft'}
                    </button>
                    <button
                        onClick={handlePublish}
                        disabled={isSaving || isPublishing}
                        className="cg-components-marketplace-listingbuilder-45" style={{ cursor: isSaving || isPublishing ? 'not-allowed' : 'pointer', opacity: isSaving || isPublishing ? 0.5 : 1 }}
                    >
                        {isPublishing ? 'Publishing...' : 'Publish Listing'}
                    </button>
                </div>
            </div>
        </div>
    );
}
