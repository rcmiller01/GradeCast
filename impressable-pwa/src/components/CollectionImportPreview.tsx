import { ParsedImportRow } from '../utils/collectionImport';
import type { CollectionItem } from '../types/collection';

interface CollectionImportPreviewProps {
    rows: ParsedImportRow[];
    onConfirm: (validItems: CollectionItem[]) => void;
    onCancel: () => void;
}

export function CollectionImportPreview({ rows, onConfirm, onCancel }: CollectionImportPreviewProps) {
    const validRows = rows.filter(r => r.item !== null && r.errors.length === 0);
    const errorRows = rows.filter(r => r.item === null || r.errors.length > 0);
    const validCount = validRows.length;
    const errorCount = errorRows.length;

    const handleConfirm = () => {
        const validItems = validRows
            .map(r => r.item)
            .filter((item): item is CollectionItem => item !== null);
        onConfirm(validItems);
    };

    return (
        <div className="cg-components-collectionimportpreview-1" >
            <div className="cg-components-collectionimportpreview-2" >
                {/* Header */}
                <div className="cg-components-collectionimportpreview-3" >
                    <h2 className="cg-components-collectionimportpreview-4" >
                        Import Preview
                    </h2>
                </div>

                {/* Summary */}
                <div className="cg-components-collectionimportpreview-5" >
                    <div className="cg-components-collectionimportpreview-6" >
                        <div>
                            <div className="cg-components-collectionimportpreview-7" >
                                Total Rows
                            </div>
                            <div className="cg-components-collectionimportpreview-8" >
                                {rows.length}
                            </div>
                        </div>
                        <div>
                            <div className="cg-components-collectionimportpreview-9" >
                                Valid Items
                            </div>
                            <div className="cg-components-collectionimportpreview-10" >
                                {validCount}
                            </div>
                        </div>
                        <div>
                            <div className="cg-components-collectionimportpreview-11" >
                                Errors
                            </div>
                            <div className="cg-components-collectionimportpreview-12" >
                                {errorCount}
                            </div>
                        </div>
                    </div>
                </div>

                {/* Error List */}
                {errorCount > 0 && (
                    <div className="cg-components-collectionimportpreview-13" >
                        <h3 className="cg-components-collectionimportpreview-14" >
                            Rows with Errors ({errorCount})
                        </h3>
                        <div className="cg-components-collectionimportpreview-15" >
                            {errorRows.map(row => (
                                <div
                                    key={row.rowNumber}
                                    className="cg-components-collectionimportpreview-16"
                                >
                                    <div className="cg-components-collectionimportpreview-17" >
                                        <span className="cg-components-collectionimportpreview-18" >
                                            Row {row.rowNumber}
                                        </span>
                                        {row.raw.issue && (
                                            <span className="cg-components-collectionimportpreview-19" >
                                                {row.raw.issue}
                                            </span>
                                        )}
                                    </div>
                                    <ul className="cg-components-collectionimportpreview-20" >
                                        {row.errors.slice(0, 3).map((error, idx) => (
                                            <li key={idx}>{error}</li>
                                        ))}
                                        {row.errors.length > 3 && (
                                            <li className="cg-components-collectionimportpreview-21" >
                                                ...and {row.errors.length - 3} more error(s)
                                            </li>
                                        )}
                                    </ul>
                                </div>
                            ))}
                        </div>
                    </div>
                )}

                {/* No Errors Message */}
                {errorCount === 0 && validCount > 0 && (
                    <div className="cg-components-collectionimportpreview-22" >
                        <div className="cg-components-collectionimportpreview-23" >
                            ✓ All rows are valid!
                        </div>
                        <div className="cg-components-collectionimportpreview-24" >
                            Ready to import {validCount} item{validCount !== 1 ? 's' : ''} to your collection.
                        </div>
                    </div>
                )}

                {/* All Errors Message */}
                {validCount === 0 && (
                    <div className="cg-components-collectionimportpreview-25" >
                        <div className="cg-components-collectionimportpreview-26" >
                            No valid items to import
                        </div>
                        <div className="cg-components-collectionimportpreview-27" >
                            Please fix the errors in the CSV file and try again.
                        </div>
                    </div>
                )}

                {/* Actions */}
                <div className="cg-components-collectionimportpreview-28" >
                    <button
                        onClick={onCancel}
                        className="cg-components-collectionimportpreview-29"
                    >
                        Cancel
                    </button>
                    <button
                        onClick={handleConfirm}
                        disabled={validCount === 0}
                        className="cg-components-collectionimportpreview-30" style={{ backgroundColor: validCount > 0 ? 'var(--color-success)' : 'var(--color-border-dark)', cursor: validCount > 0 ? 'pointer' : 'not-allowed' }}
                    >
                        Import {validCount} Item{validCount !== 1 ? 's' : ''}
                    </button>
                </div>
            </div>
        </div>
    );
}
