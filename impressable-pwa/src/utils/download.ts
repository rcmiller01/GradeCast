/**
 * Triggers a browser download of text content as a file
 * 
 * @param filename - Name of the file to download (e.g., "collection.csv")
 * @param content - Text content to download
 * @param mimeType - MIME type of the file (e.g., "text/csv", "application/json")
 */
export function downloadTextFile(filename: string, content: string, mimeType: string): void {
    // Create a Blob from the content
    const blob = new Blob([content], { type: mimeType });

    // Generate an object URL for the blob
    const url = URL.createObjectURL(blob);

    // Create a temporary anchor element
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.style.display = 'none';

    // Append to document, click, and remove
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);

    // Revoke the object URL to free memory
    URL.revokeObjectURL(url);
}


/** Saves a file the server sent (for example the collection export) under the name it gave. */
export function downloadBlob(filename: string, blob: Blob): void {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.style.display = 'none';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
}
