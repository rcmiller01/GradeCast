import { useState, useRef } from 'react';
import { nodeApi } from '../../api/nodeApi';

export function PriceImport() {
    const [uploading, setUploading] = useState(false);
    const [message, setMessage] = useState<{ type: 'success' | 'error', text: string } | null>(null);
    const fileInputRef = useRef<HTMLInputElement>(null);

    const handleFileChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
        const file = e.target.files?.[0];
        if (!file) return;

        setUploading(true);
        setMessage(null);

        try {
            const result = await nodeApi.updatePrices(file);
            setMessage({ type: 'success', text: result.message });
            if (fileInputRef.current) fileInputRef.current.value = '';
        } catch (err) {
            setMessage({ type: 'error', text: err instanceof Error ? err.message : 'Upload failed' });
        } finally {
            setUploading(false);
        }
    };

    return (
        <div className="cg-components-settings-priceimport-1" >
            <h3 className="cg-components-settings-priceimport-2" >Update Price List</h3>
            <p className="cg-components-settings-priceimport-3" >
                Upload a CSV file with columns <code>grade</code> and <code>price</code> to update the ROI calculator data.
            </p>

            <div className="cg-components-settings-priceimport-4" >
                <input
                    type="file"
                    accept=".csv"
                    onChange={handleFileChange}
                    disabled={uploading}
                    ref={fileInputRef}
                    className="cg-components-settings-priceimport-5"
                />
                {uploading && <span className="cg-components-settings-priceimport-6" >Uploading...</span>}
            </div>

            {message && (
                <div className="cg-components-settings-priceimport-7" style={{ backgroundColor: message.type === 'success' ? 'var(--color-success-light)' : 'var(--color-error-light)', color: message.type === 'success' ? 'var(--color-success)' : 'var(--color-danger)' }}>
                    {message.text}
                </div>
            )}
        </div>
    );
}
