import React, { useCallback } from 'react';
import { toast } from 'sonner';
import { validateImageFiles } from '../../utils/fileValidation';

interface BatchUploadProps {
    onFilesSelected: (files: File[]) => void;
    disabled?: boolean;
}

export function BatchUpload({ onFilesSelected, disabled }: BatchUploadProps) {
    const handleFileChange = useCallback((event: React.ChangeEvent<HTMLInputElement>) => {
        const files = event.target.files;
        if (!files) return;

        let filesToValidate = Array.from(files);

        // Check batch limit first
        if (filesToValidate.length > 10) {
            toast.warning(`You selected ${filesToValidate.length} images. Only the first 10 will be processed.`);
            filesToValidate = filesToValidate.slice(0, 10);
        }

        // Validate all files
        const { validFiles, invalidFiles, warnings } = validateImageFiles(filesToValidate);

        // Show errors for invalid files
        if (invalidFiles.length > 0) {
            invalidFiles.forEach(({ file, reason }) => {
                toast.error(`${file.name}: ${reason.split('.')[0]}`);
            });
        }

        // Show warnings
        if (warnings.length > 0) {
            warnings.forEach(warning => toast.warning(warning));
        }

        // Only proceed with valid files
        if (validFiles.length > 0) {
            if (invalidFiles.length > 0) {
                toast.info(`Processing ${validFiles.length} of ${filesToValidate.length} selected files`);
            }
            onFilesSelected(validFiles);
        } else {
            toast.error('No valid files selected');
            event.target.value = ''; // Reset input
        }
    }, [onFilesSelected]);

    return (
        <div className="cg-components-batch-batchupload-1" style={{ cursor: disabled ? 'not-allowed' : 'pointer' }}>
            <input
                type="file"
                accept="image/*"
                capture="environment"
                multiple
                onChange={handleFileChange}
                disabled={disabled}
                className="cg-components-batch-batchupload-2"
                id="batch-upload"
            />
            <label htmlFor="batch-upload" style={{ cursor: disabled ? 'not-allowed' : 'pointer' }}>
                <p className="cg-components-batch-batchupload-3" >
                    Batch Upload
                </p>
                <p className="cg-components-batch-batchupload-4" >
                    Select multiple JPEG or PNG files (max 10 MB each, 10 files per batch)
                </p>
            </label>
        </div>
    );
}
