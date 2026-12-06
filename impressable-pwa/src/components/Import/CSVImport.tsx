import { useState, useRef } from 'react';
import { uploadCSVForImport, validateCSVImport } from '../../api/nodeApi';

interface ImportValidationResult {
    success: boolean;
    total_rows: number;
    valid_count: number;
    error_count: number;
    detected_format?: string;
    valid_items: Array<{
        row: number;
        data: Record<string, unknown>;
    }>;
    error_rows: Array<{
        row: number;
        data: Record<string, unknown>;
        errors: string[];
    }>;
    message: string;
}

interface ImportResult {
    success: boolean;
    total: number;
    imported: number;
    failed: number;
    imported_items: Array<{
        id: number;
        title: string;
        row: number;
    }>;
    failed_items: Array<{
        title: string;
        row: number;
        error: string;
    }>;
    message: string;
}

export function CSVImport() {
    const [file, setFile] = useState<File | null>(null);
    const [validationResult, setValidationResult] = useState<ImportValidationResult | null>(null);
    const [importResult, setImportResult] = useState<ImportResult | null>(null);
    const [isValidating, setIsValidating] = useState(false);
    const [isImporting, setIsImporting] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [autoMatchGCD, setAutoMatchGCD] = useState(true);
    const fileInputRef = useRef<HTMLInputElement>(null);

    const handleFileSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
        const selectedFile = e.target.files?.[0];
        if (selectedFile) {
            setFile(selectedFile);
            setValidationResult(null);
            setImportResult(null);
            setError(null);
        }
    };

    const handleValidate = async () => {
        if (!file) return;

        setIsValidating(true);
        setError(null);

        try {
            const result = await validateCSVImport(file, autoMatchGCD);
            setValidationResult(result);
        } catch (err: unknown) {
            setError((err instanceof Error ? err.message : null) || 'Validation failed');
        } finally {
            setIsValidating(false);
        }
    };

    const handleImport = async () => {
        if (!file) return;

        setIsImporting(true);
        setError(null);

        try {
            const result = await uploadCSVForImport(file, autoMatchGCD, true);
            setImportResult(result);
        } catch (err: unknown) {
            setError((err instanceof Error ? err.message : null) || 'Import failed');
        } finally {
            setIsImporting(false);
        }
    };

    const handleReset = () => {
        setFile(null);
        setValidationResult(null);
        setImportResult(null);
        setError(null);
        if (fileInputRef.current) {
            fileInputRef.current.value = '';
        }
    };

    return (
        <div className="cg-components-import-csvimport-1" >
            <h1 className="cg-components-import-csvimport-2" >
                Import Collection from CSV
            </h1>

            <div className="cg-components-import-csvimport-3" >
                <h2 className="cg-components-import-csvimport-4" >
                    CSV Format Guide
                </h2>
                <p className="cg-components-import-csvimport-5" >
                    Upload a CSV file with your comic collection. The importer automatically detects formats from:
                </p>
                <ul className="cg-components-import-csvimport-6" >
                    <li><strong>ComicBookRealm (CBR)</strong> - Includes purchase prices and current values</li>
                    <li><strong>CLZ Comics</strong> - Popular collection management app</li>
                    <li><strong>Generic CSV</strong> - Flexible column mapping for any format</li>
                </ul>
                <div className="cg-components-import-csvimport-7" >
                    <strong>Required columns:</strong>
                    <ul className="cg-components-import-csvimport-8" >
                        <li><code>title</code> (or series, series_name)</li>
                    </ul>
                </div>
                <div className="cg-components-import-csvimport-9" >
                    <strong>Optional columns:</strong>
                    <ul className="cg-components-import-csvimport-10" >
                        <li><code>issue_number</code>, <code>publisher</code>, <code>year</code>, <code>volume</code>, <code>variant</code></li>
                        <li><code>purchase_price</code> (or acquisition_cost, cost, price_paid)</li>
                        <li><code>purchase_date</code> (or acquisition_date)</li>
                        <li><code>acquisition_source</code> (or source, store)</li>
                        <li><code>grade</code> (or raw_grade, condition)</li>
                        <li><code>location</code>, <code>notes</code>, <code>tags</code></li>
                    </ul>
                </div>
                <p className="cg-components-import-csvimport-11" >
                    Compatible with CLZ Comics exports and most spreadsheet formats.
                </p>
            </div>

            {/* File Upload */}
            <div className="cg-components-import-csvimport-12" style={{ backgroundColor: file ? 'var(--color-success-light)' : 'var(--color-surface)' }}>
                <input
                    ref={fileInputRef}
                    type="file"
                    accept=".csv"
                    onChange={handleFileSelect}
                    className="cg-components-import-csvimport-13"
                    id="csv-file-input"
                />
                <label
                    htmlFor="csv-file-input"
                    className="cg-components-import-csvimport-14"
                >
                    Choose CSV File
                </label>
                {file && (
                    <div className="cg-components-import-csvimport-15" >
                        <p className="cg-components-import-csvimport-16" >{file.name}</p>
                        <p className="cg-components-import-csvimport-17" >
                            {(file.size / 1024).toFixed(2)} KB
                        </p>
                    </div>
                )}
            </div>

            {/* Options */}
            <div className="cg-components-import-csvimport-18" >
                <label className="cg-components-import-csvimport-19" >
                    <input
                        type="checkbox"
                        checked={autoMatchGCD}
                        onChange={(e) => setAutoMatchGCD(e.target.checked)}
                        className="cg-components-import-csvimport-20"
                    />
                    <span>Auto-match comics to Grand Comics Database (recommended)</span>
                </label>
            </div>

            {/* Actions */}
            <div className="cg-components-import-csvimport-21" >
                <button
                    onClick={handleValidate}
                    disabled={!file || isValidating || isImporting}
                    className="cg-components-import-csvimport-22" style={{ backgroundColor: file ? 'var(--color-success)' : 'var(--color-border-dark)', cursor: file ? 'pointer' : 'not-allowed' }}
                >
                    {isValidating ? 'Validating...' : 'Validate CSV'}
                </button>

                {validationResult && validationResult.valid_count > 0 && (
                    <button
                        onClick={handleImport}
                        disabled={isImporting}
                        className="cg-components-import-csvimport-23"
                    >
                        {isImporting ? 'Importing...' : `Import ${validationResult.valid_count} Comics`}
                    </button>
                )}

                {(validationResult || importResult) && (
                    <button
                        onClick={handleReset}
                        className="cg-components-import-csvimport-24"
                    >
                        Start Over
                    </button>
                )}
            </div>

            {/* Error */}
            {error && (
                <div className="cg-components-import-csvimport-25" >
                    <p className="cg-components-import-csvimport-26" >Error</p>
                    <p className="cg-components-import-csvimport-27" >{error}</p>
                </div>
            )}

            {/* Validation Results */}
            {validationResult && !importResult && (
                <div className="cg-components-import-csvimport-28" >
                    <div className="cg-components-import-csvimport-29" >
                        <h2 className="cg-components-import-csvimport-30" >
                            Validation Results
                        </h2>
                        {validationResult.detected_format && (
                            <span className="cg-components-import-csvimport-31" >
                                {validationResult.detected_format}
                            </span>
                        )}
                    </div>

                    <div className="cg-components-import-csvimport-32" >
                        <div>
                            <div className="cg-components-import-csvimport-33" >Total Rows</div>
                            <div className="cg-components-import-csvimport-34" >{validationResult.total_rows}</div>
                        </div>
                        <div>
                            <div className="cg-components-import-csvimport-35" >Valid</div>
                            <div className="cg-components-import-csvimport-36" >
                                {validationResult.valid_count}
                            </div>
                        </div>
                        <div>
                            <div className="cg-components-import-csvimport-37" >Errors</div>
                            <div className="cg-components-import-csvimport-38" >
                                {validationResult.error_count}
                            </div>
                        </div>
                    </div>

                    {validationResult.error_count > 0 && (
                        <div>
                            <h3 className="cg-components-import-csvimport-39" >
                                Rows with Errors
                            </h3>
                            <div className="cg-components-import-csvimport-40" >
                                {validationResult.error_rows.map((errorRow, idx) => (
                                    <div
                                        key={idx}
                                        className="cg-components-import-csvimport-41"
                                    >
                                        <p className="cg-components-import-csvimport-42" >
                                            Row {errorRow.row}
                                        </p>
                                        <ul className="cg-components-import-csvimport-43" >
                                            {errorRow.errors.map((err, errIdx) => (
                                                <li key={errIdx} className="cg-components-import-csvimport-44" >{err}</li>
                                            ))}
                                        </ul>
                                    </div>
                                ))}
                            </div>
                        </div>
                    )}
                </div>
            )}

            {/* Import Results */}
            {importResult && (
                <div className="cg-components-import-csvimport-45" >
                    <h2 className="cg-components-import-csvimport-46" >
                        Import Complete
                    </h2>

                    <div className="cg-components-import-csvimport-47" >
                        <div>
                            <div className="cg-components-import-csvimport-48" >Total</div>
                            <div className="cg-components-import-csvimport-49" >{importResult.total}</div>
                        </div>
                        <div>
                            <div className="cg-components-import-csvimport-50" >Imported</div>
                            <div className="cg-components-import-csvimport-51" >
                                {importResult.imported}
                            </div>
                        </div>
                        <div>
                            <div className="cg-components-import-csvimport-52" >Failed</div>
                            <div className="cg-components-import-csvimport-53" >
                                {importResult.failed}
                            </div>
                        </div>
                    </div>

                    <p className="cg-components-import-csvimport-54" >
                        {importResult.message}
                    </p>

                    {importResult.failed > 0 && (
                        <div className="cg-components-import-csvimport-55" >
                            <h3 className="cg-components-import-csvimport-56" >
                                Failed Imports
                            </h3>
                            <div className="cg-components-import-csvimport-57" >
                                {importResult.failed_items.map((failedItem, idx) => (
                                    <div
                                        key={idx}
                                        className="cg-components-import-csvimport-58"
                                    >
                                        <p className="cg-components-import-csvimport-59" >
                                            {failedItem.title} (Row {failedItem.row})
                                        </p>
                                        <p className="cg-components-import-csvimport-60" >
                                            {failedItem.error}
                                        </p>
                                    </div>
                                ))}
                            </div>
                        </div>
                    )}
                </div>
            )}
        </div>
    );
}
