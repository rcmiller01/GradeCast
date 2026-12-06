import { useState, useEffect, useCallback, useRef } from 'react';
import { AnalyzeResponse, FullGradingSession } from '../types/nodeTypes';
import { RoiResult } from '../types/roi';
import { createCollectionItemFromAnalysis, createCollectionItemFromSession, type IdentityOverride } from '../utils/collectionMappers';
import {
    addCollectionItem, getAllCollectionItems, updateCollectionItem, collectionItemVisibleTo,
    discardCollectionEdit, retryCollectionEdit, retryCollectionEdits, saveCollectionEdit, type CollectionEdit, type SaveEditResult,
} from '../storage/collectionDB';
import { CollectionItem, AcquisitionSource } from '../types/collection';
import { isDuplicate } from '../utils/duplicateDetection';

export function useCollection(owner?: string) {
    const [items, setItems] = useState<CollectionItem[]>([]);
    const [loading, setLoading] = useState(true);
    const [isAdding, setIsAdding] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const requestVersion = useRef(0);

    const refresh = useCallback(async () => {
        const version = ++requestVersion.current;
        setLoading(true);
        try {
            const data = await getAllCollectionItems(owner);
            if (version !== requestVersion.current) return;
            // Sort by dateAdded desc (newest first)
            data.sort((a, b) => b.dateAdded - a.dateAdded);
            setItems(data);
            setError(null);
        } catch (err) {
            if (version !== requestVersion.current) return;
            console.error('Failed to fetch collection:', err);
            setError(err instanceof Error ? err.message : 'Unknown error');
        } finally {
            if (version === requestVersion.current) setLoading(false);
        }
    }, [owner]);

    useEffect(() => {
        refresh();
        return () => { requestVersion.current++; };
    }, [refresh]);

    const addToCollection = async (
        analysis: AnalyzeResponse,
        roi: RoiResult,
        image: string | Blob
    ): Promise<{ success: boolean; message?: string }> => {
        setIsAdding(true);
        setError(null);

        try {
            // Check for duplicates
            const hasDuplicate = isDuplicate({
                ...createCollectionItemFromAnalysis(analysis, roi, ['']),
                issue: analysis.issue_id,
                currentGrade: analysis.current_grade,
                potentialGrade: analysis.potential_grade
            } as CollectionItem, items, 'direct');

            if (hasDuplicate) {
                return { success: false, message: 'Item already in collection' };
            }

            let imageUrl: string;

            if (typeof image === 'string') {
                imageUrl = image;
            } else {
                // Convert blob to base64 data URL
                imageUrl = await new Promise((resolve, reject) => {
                    const reader = new FileReader();
                    reader.onloadend = () => resolve(reader.result as string);
                    reader.onerror = reject;
                    reader.readAsDataURL(image);
                });
            }

            const item = createCollectionItemFromAnalysis(analysis, roi, [imageUrl]);
            await addCollectionItem(item);
            await refresh(); // Refresh list after adding
            return { success: true };
        } catch (err) {
            console.error('Failed to add to collection:', err);
            const msg = err instanceof Error ? err.message : 'Unknown error';
            setError(msg);
            return { success: false, message: msg };
        } finally {
            setIsAdding(false);
        }
    };

    const addItem = async (
        item: CollectionItem
    ): Promise<{ success: boolean; message?: string }> => {
        setIsAdding(true);
        setError(null);

        try {
            // Check for duplicates using centralized logic
            const hasDuplicate = isDuplicate(item, items, 'collection');

            if (hasDuplicate) {
                return { success: false, message: 'Item already in collection' };
            }

            await addCollectionItem(item);
            await refresh(); // Refresh list after adding
            return { success: true };
        } catch (err) {
            console.error('Failed to add item to collection:', err);
            const msg = err instanceof Error ? err.message : 'Unknown error';
            setError(msg);
            return { success: false, message: msg };
        } finally {
            setIsAdding(false);
        }
    };



    const addSessionToCollection = async (
        session: FullGradingSession,
        images: string[],
        identity?: IdentityOverride
    ): Promise<{ success: boolean; message?: string }> => {
        setIsAdding(true);
        setError(null);

        try {
            // Create item from session with optional identity metadata
            const item = createCollectionItemFromSession(session, images, identity);

            // Check for duplicates
            const hasDuplicate = isDuplicate(item, items, 'collection');

            if (hasDuplicate) {
                return { success: false, message: 'Item already in collection' };
            }

            await addCollectionItem(item);
            await refresh();
            return { success: true };
        } catch (err) {
            console.error('Failed to add session to collection:', err);
            const msg = err instanceof Error ? err.message : 'Unknown error';
            setError(msg);
            return { success: false, message: msg };
        } finally {
            setIsAdding(false);
        }
    };

    const updateGrade = async (
        itemId: string,
        newGrade: string,
        newPotentialGrade?: string
    ): Promise<{ success: boolean; message?: string }> => {
        setIsAdding(true);
        setError(null);

        try {
            const item = items.find(i => i.id === itemId);
            if (!item) throw new Error('Item not found');

            const updatedItem = {
                ...item,
                currentGrade: newGrade,
                potentialGrade: newPotentialGrade || item.potentialGrade
            };

            await updateCollectionItem(updatedItem, owner);
            await refresh();
            return { success: true };
        } catch (err) {
            console.error('Failed to update grade:', err);
            const msg = err instanceof Error ? err.message : 'Unknown error';
            setError(msg);
            return { success: false, message: msg };
        } finally {
            setIsAdding(false);
        }
    };

    const updatePurchaseInfo = async (
        itemId: string,
        purchasePrice?: number,
        purchaseDate?: number,
        acquisitionSource?: AcquisitionSource
    ): Promise<{ success: boolean; message?: string }> => {
        setIsAdding(true);
        setError(null);

        try {
            const item = items.find(i => i.id === itemId);
            if (!item) throw new Error('Item not found');

            const updatedItem: CollectionItem = {
                ...item,
                purchasePrice: purchasePrice ?? item.purchasePrice,
                purchaseDate: purchaseDate ?? item.purchaseDate,
                acquisitionSource: acquisitionSource ?? item.acquisitionSource
            };

            await updateCollectionItem(updatedItem, owner);
            await refresh();
            return { success: true };
        } catch (err) {
            console.error('Failed to update purchase info:', err);
            const msg = err instanceof Error ? err.message : 'Unknown error';
            setError(msg);
            return { success: false, message: msg };
        } finally {
            setIsAdding(false);
        }
    };

    // Edits that reach the server (alpha M2.4). Each puts the changed row into the list at once, saved
    // or not, so a failed save is seen and never silently replaced by the next fetch.
    const place = (item: CollectionItem | undefined) => {
        if (item) setItems(previous => previous.map(existing => existing.id === item.id ? item : existing));
    };
    const saveEdit = async (itemId: string, edit: CollectionEdit): Promise<SaveEditResult> => {
        const result = await saveCollectionEdit(itemId, edit, owner);
        place(result.item);
        return result;
    };
    const retryEdit = async (itemId: string): Promise<SaveEditResult> => {
        const result = await retryCollectionEdit(itemId, owner);
        place(result.item);
        return result;
    };
    const retryAll = async (): Promise<{ saved: number; failed: number }> => {
        const result = await retryCollectionEdits(owner);
        await refresh();
        return result;
    };
    const discardEdit = async (itemId: string): Promise<void> => {
        place(await discardCollectionEdit(itemId, owner));
    };

    return {
        // Wanted comics are rows of the same collection on the server; they belong on the wantlist page.
        items: items.filter(item => collectionItemVisibleTo(item, owner) && item.collectionState !== 'wishlist'),
        loading,
        refresh,
        saveEdit,
        retryEdit,
        retryAll,
        discardEdit,
        addToCollection,
        addSessionToCollection,
        updateGrade,
        updatePurchaseInfo,
        addItem,
        isAdding,
        error
    };
}
