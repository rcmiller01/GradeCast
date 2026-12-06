/**
 * Capture Buffer — temporary image storage for offline-captured photos.
 *
 * Uses the Origin Private File System (OPFS) when available.
 * Falls back to the Cache Storage API for browsers that don't support OPFS.
 *
 * IMPORTANT — storage rules:
 *   Images stored here are a TEMPORARY UNSYNCED BUFFER only.
 *   Once images are successfully uploaded to S3 the local copy should be
 *   deleted (or at least not relied upon as source of truth).
 *   IndexedDB stores pointers (opfs_filename) and hashes; NOT the bytes.
 *
 * Directory structure in OPFS:
 *   premium/{job_id}/{slot}.jpg
 *
 * Cache Storage (fallback) cache name: "premium-capture-v1"
 *   URL pattern: premium://{job_id}/{slot}
 */

const OPFS_ROOT_DIR = 'premium';
const CACHE_NAME = 'premium-capture-v1';

// ---------------------------------------------------------------------------
// Feature detection
// ---------------------------------------------------------------------------

async function hasOPFS(): Promise<boolean> {
    try {
        const root = await navigator.storage.getDirectory();
        return typeof root.getDirectoryHandle === 'function';
    } catch {
        return false;
    }
}

// ---------------------------------------------------------------------------
// OPFS helpers
// ---------------------------------------------------------------------------

async function opfsJobDir(jobId: string): Promise<FileSystemDirectoryHandle> {
    const root = await navigator.storage.getDirectory();
    const premiumDir = await root.getDirectoryHandle(OPFS_ROOT_DIR, { create: true });
    return premiumDir.getDirectoryHandle(jobId, { create: true });
}

async function opfsWrite(jobId: string, filename: string, data: ArrayBuffer): Promise<void> {
    const dir = await opfsJobDir(jobId);
    const fh = await dir.getFileHandle(filename, { create: true });
    // Use sync access handle if available (worker context), else writable stream
    try {
        // @ts-expect-error — createSyncAccessHandle is worker-only
        const sah = await fh.createSyncAccessHandle();
        sah.write(data);
        sah.flush();
        sah.close();
    } catch {
        const writable = await fh.createWritable();
        await writable.write(data);
        await writable.close();
    }
}

async function opfsRead(jobId: string, filename: string): Promise<ArrayBuffer | null> {
    try {
        const dir = await opfsJobDir(jobId);
        const fh = await dir.getFileHandle(filename);
        const file = await fh.getFile();
        return file.arrayBuffer();
    } catch {
        return null;
    }
}

async function opfsDelete(jobId: string, filename: string): Promise<void> {
    try {
        const dir = await opfsJobDir(jobId);
        await dir.removeEntry(filename);
    } catch {
        // ignore — may already be gone
    }
}

async function opfsDeleteJob(jobId: string): Promise<void> {
    try {
        const root = await navigator.storage.getDirectory();
        const premiumDir = await root.getDirectoryHandle(OPFS_ROOT_DIR, { create: false });
        await premiumDir.removeEntry(jobId, { recursive: true });
    } catch {
        // ignore
    }
}

// ---------------------------------------------------------------------------
// Cache Storage fallback
// ---------------------------------------------------------------------------

function cacheKey(jobId: string, filename: string): string {
    return `premium://${jobId}/${filename}`;
}

async function cacheWrite(
    jobId: string,
    filename: string,
    data: ArrayBuffer,
    contentType: string,
): Promise<void> {
    const cache = await caches.open(CACHE_NAME);
    await cache.put(
        cacheKey(jobId, filename),
        new Response(data, { headers: { 'Content-Type': contentType } }),
    );
}

async function cacheRead(jobId: string, filename: string): Promise<ArrayBuffer | null> {
    try {
        const cache = await caches.open(CACHE_NAME);
        const resp = await cache.match(cacheKey(jobId, filename));
        if (!resp) return null;
        return resp.arrayBuffer();
    } catch {
        return null;
    }
}

async function cacheDelete(jobId: string, filename: string): Promise<void> {
    try {
        const cache = await caches.open(CACHE_NAME);
        await cache.delete(cacheKey(jobId, filename));
    } catch {
        // ignore
    }
}

// ---------------------------------------------------------------------------
// SHA-256 hash helper
// ---------------------------------------------------------------------------

export async function sha256(buffer: ArrayBuffer): Promise<string> {
    const hash = await crypto.subtle.digest('SHA-256', buffer);
    return Array.from(new Uint8Array(hash))
        .map((b) => b.toString(16).padStart(2, '0'))
        .join('');
}

// ---------------------------------------------------------------------------
// Public API
// ---------------------------------------------------------------------------

/**
 * Store an image for a specific job + slot.
 * Returns the filename used in OPFS (slot + ".jpg") and the SHA-256 hash.
 */
export async function storeImage(
    jobId: string,
    slot: string,
    imageBytes: ArrayBuffer,
    contentType: string = 'image/jpeg',
): Promise<{ opfs_filename: string; hash: string; size_bytes: number }> {
    const filename = `${slot}.jpg`;
    const hash = await sha256(imageBytes);

    if (await hasOPFS()) {
        await opfsWrite(jobId, filename, imageBytes);
    } else {
        await cacheWrite(jobId, filename, imageBytes, contentType);
    }

    return { opfs_filename: filename, hash, size_bytes: imageBytes.byteLength };
}

/**
 * Read image bytes for a specific job + slot.
 * Returns null if not found.
 */
export async function loadImage(jobId: string, opfs_filename: string): Promise<ArrayBuffer | null> {
    if (await hasOPFS()) {
        return opfsRead(jobId, opfs_filename);
    }
    return cacheRead(jobId, opfs_filename);
}

/**
 * Remove a specific slot image from the capture buffer.
 * Call after a successful S3 upload to free local storage.
 */
export async function deleteImage(jobId: string, opfs_filename: string): Promise<void> {
    if (await hasOPFS()) {
        await opfsDelete(jobId, opfs_filename);
    } else {
        await cacheDelete(jobId, opfs_filename);
    }
}

/**
 * Remove all images for a job (e.g. after successful full sync or explicit abandon).
 */
export async function deleteJobImages(jobId: string): Promise<void> {
    if (await hasOPFS()) {
        await opfsDeleteJob(jobId);
        return;
    }
    // Cache Storage: delete all keys matching the job
    try {
        const cache = await caches.open(CACHE_NAME);
        const keys = await cache.keys();
        const prefix = `premium://${jobId}/`;
        await Promise.all(
            keys
                .filter((r) => r.url.startsWith(prefix))
                .map((r) => cache.delete(r)),
        );
    } catch {
        // ignore
    }
}

/**
 * Read an image and return it as a Blob, suitable for FormData / fetch body.
 */
export async function loadImageAsBlob(
    jobId: string,
    opfs_filename: string,
    contentType: string = 'image/jpeg',
): Promise<Blob | null> {
    const buf = await loadImage(jobId, opfs_filename);
    if (!buf) return null;
    return new Blob([buf], { type: contentType });
}

/**
 * Read an image and return a local object URL for preview.
 * Caller is responsible for calling URL.revokeObjectURL() when done.
 */
export async function loadImageAsObjectURL(
    jobId: string,
    opfs_filename: string,
    contentType: string = 'image/jpeg',
): Promise<string | null> {
    const blob = await loadImageAsBlob(jobId, opfs_filename, contentType);
    if (!blob) return null;
    return URL.createObjectURL(blob);
}
