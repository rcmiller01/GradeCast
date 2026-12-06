/**
 * Compresses an image file to a base64 string.
 * 
 * Behavior:
 * - Resizes image if width > maxWidth (maintaining aspect ratio).
 * - Compresses to JPEG with specified quality (default 0.7).
 * - Target: ~70% size reduction for storage efficiency.
 * 
 * Error Handling:
 * - Throws error if file reading or canvas operations fail.
 * - Caller should catch errors and decide on fallback (e.g., using original file).
 */
export async function compressImage(file: File, quality = 0.7, maxWidth = 2048): Promise<string> {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.readAsDataURL(file);
        reader.onload = (event) => {
            const img = new Image();
            img.src = event.target?.result as string;
            img.onload = () => {
                const canvas = document.createElement('canvas');
                let width = img.width;
                let height = img.height;

                // Resize if too large
                if (width > maxWidth) {
                    height = Math.round((height * maxWidth) / width);
                    width = maxWidth;
                }

                canvas.width = width;
                canvas.height = height;
                const ctx = canvas.getContext('2d');
                if (!ctx) {
                    reject(new Error('Failed to get canvas context'));
                    return;
                }
                ctx.drawImage(img, 0, 0, width, height);

                // Compress
                const dataUrl = canvas.toDataURL('image/jpeg', quality);
                resolve(dataUrl);
            };
            img.onerror = (error) => reject(error);
        };
        reader.onerror = (error) => reject(error);
    });
}
