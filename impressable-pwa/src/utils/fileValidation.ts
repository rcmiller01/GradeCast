/**
 * File validation utilities for image uploads
 */

export interface ValidationResult {
    valid: boolean;
    error?: string;
    warning?: string;
}

const MAX_FILE_SIZE = 10 * 1024 * 1024; // 10 MB
const WARN_FILE_SIZE = 5 * 1024 * 1024; // 5 MB
const ALLOWED_TYPES = ['image/jpeg', 'image/png'];

/**
 * Validate a single file for upload
 * @param file - The file to validate
 * @returns ValidationResult with valid flag and optional error/warning messages
 */
export function validateImageFile(file: File): ValidationResult {
    // Check file type
    if (!ALLOWED_TYPES.includes(file.type)) {
        return {
            valid: false,
            error: `Invalid file type: ${file.type}. Only JPEG and PNG images are supported.`,
        };
    }

    // Check file size - reject if too large
    if (file.size > MAX_FILE_SIZE) {
        const sizeMB = (file.size / (1024 * 1024)).toFixed(2);
        return {
            valid: false,
            error: `File size (${sizeMB} MB) exceeds maximum limit of 10 MB. Please compress or resize the image.`,
        };
    }

    // Warn if large but acceptable
    if (file.size > WARN_FILE_SIZE) {
        const sizeMB = (file.size / (1024 * 1024)).toFixed(2);
        return {
            valid: true,
            warning: `File size is ${sizeMB} MB. Large files may slow down processing. Consider compressing for better performance.`,
        };
    }

    return { valid: true };
}

/**
 * Validate multiple files for batch upload
 * @param files - Array of files to validate
 * @returns Object with valid files and any error messages
 */
export function validateImageFiles(files: File[]): {
    validFiles: File[];
    invalidFiles: { file: File; reason: string }[];
    warnings: string[];
} {
    const validFiles: File[] = [];
    const invalidFiles: { file: File; reason: string }[] = [];
    const warnings: string[] = [];

    for (const file of files) {
        const result = validateImageFile(file);

        if (result.valid) {
            validFiles.push(file);
            if (result.warning) {
                warnings.push(`${file.name}: ${result.warning}`);
            }
        } else if (result.error) {
            invalidFiles.push({ file, reason: result.error });
        }
    }

    return { validFiles, invalidFiles, warnings };
}

/**
 * Format file size in human-readable format
 * @param bytes - Size in bytes
 * @returns Formatted string (e.g., "2.5 MB")
 */
export function formatFileSize(bytes: number): string {
    if (bytes === 0) return '0 Bytes';
    const k = 1024;
    const sizes = ['Bytes', 'KB', 'MB', 'GB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return Math.round(bytes / Math.pow(k, i) * 100) / 100 + ' ' + sizes[i];
}
