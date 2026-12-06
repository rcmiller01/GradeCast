import { initDB } from '../db/db';
import { fetchUploadedObjectBlob } from '../api/premiumJobsApi';
import type {
  CoverBlobRecord,
  CoverBlobStatus,
  CoverImportDetectedSide,
} from '../types/coverImport';

const OPFS_ROOT_DIR = 'cover-import';
const CACHE_NAME = 'cover-import-v1';

export interface StoreCoverBlobInput {
  batchId: string;
  itemId: string;
  side: CoverImportDetectedSide;
  blob: Blob;
  originalFilename: string;
  contentType?: string;
  now?: string;
}

export interface CoverBlobStorageSummary {
  total: number;
  local: number;
  uploaded: number;
  missing: number;
  deleted: number;
  bytes: number;
}

function safeSegment(value: string): string {
  const cleaned = value.trim().replace(/[^a-zA-Z0-9._-]+/g, '_').replace(/^_+|_+$/g, '');
  return cleaned.slice(0, 96) || 'unknown';
}

function extensionFor(filename: string, mimeType: string): string {
  const match = filename.toLowerCase().match(/\.([a-z0-9]{2,5})$/);
  if (match) return match[1];
  if (mimeType === 'image/png') return 'png';
  if (mimeType === 'image/webp') return 'webp';
  if (mimeType === 'image/heic') return 'heic';
  if (mimeType === 'image/heif') return 'heif';
  return 'jpg';
}

function storagePathFor(input: StoreCoverBlobInput, hash: string): string {
  const mimeType = input.contentType || input.blob.type || 'application/octet-stream';
  const extension = extensionFor(input.originalFilename, mimeType);
  const filename = `${input.side}-${hash.slice(0, 16)}.${extension}`;
  return [
    OPFS_ROOT_DIR,
    safeSegment(input.batchId),
    safeSegment(input.itemId),
    filename,
  ].join('/');
}

function cacheUrl(storagePath: string): string {
  const encodedPath = storagePath.split('/').map(encodeURIComponent).join('/');
  const origin = typeof location === 'undefined' ? 'https://local.comic-grader.invalid' : location.origin;
  return `${origin}/__cover_import_cache/${encodedPath}`;
}

async function opfsRoot(): Promise<FileSystemDirectoryHandle | null> {
  try {
    if (
      typeof navigator === 'undefined' ||
      !navigator.storage ||
      typeof navigator.storage.getDirectory !== 'function'
    ) {
      return null;
    }
    return await navigator.storage.getDirectory();
  } catch {
    return null;
  }
}

async function opfsDirectoryFor(storagePath: string, create: boolean): Promise<{
  dir: FileSystemDirectoryHandle;
  filename: string;
} | null> {
  const root = await opfsRoot();
  if (!root) return null;

  const parts = storagePath.split('/').filter(Boolean);
  const filename = parts.pop();
  if (!filename || parts[0] !== OPFS_ROOT_DIR) return null;

  let dir = root;
  for (const part of parts) {
    dir = await dir.getDirectoryHandle(part, { create });
  }

  return { dir, filename };
}

async function opfsWrite(storagePath: string, data: ArrayBuffer): Promise<void> {
  const target = await opfsDirectoryFor(storagePath, true);
  if (!target) throw new Error('OPFS is not available.');

  const file = await target.dir.getFileHandle(target.filename, { create: true });
  try {
    // @ts-expect-error createSyncAccessHandle is available only in worker-capable OPFS contexts.
    const syncHandle = await file.createSyncAccessHandle();
    syncHandle.write(data);
    syncHandle.flush();
    syncHandle.close();
  } catch {
    const writable = await file.createWritable();
    await writable.write(data);
    await writable.close();
  }
}

async function opfsRead(storagePath: string): Promise<ArrayBuffer | null> {
  try {
    const target = await opfsDirectoryFor(storagePath, false);
    if (!target) return null;
    const file = await target.dir.getFileHandle(target.filename);
    return (await file.getFile()).arrayBuffer();
  } catch {
    return null;
  }
}

async function opfsDelete(storagePath: string): Promise<void> {
  try {
    const target = await opfsDirectoryFor(storagePath, false);
    if (!target) return;
    await target.dir.removeEntry(target.filename);
  } catch {
    // Already gone, or OPFS unavailable.
  }
}

async function cacheAvailable(): Promise<boolean> {
  return typeof caches !== 'undefined' && typeof caches.open === 'function';
}

async function cacheWrite(storagePath: string, data: ArrayBuffer, contentType: string): Promise<void> {
  if (!(await cacheAvailable())) throw new Error('Cache Storage is not available.');
  const cache = await caches.open(CACHE_NAME);
  await cache.put(cacheUrl(storagePath), new Response(data, { headers: { 'Content-Type': contentType } }));
}

async function cacheRead(storagePath: string): Promise<ArrayBuffer | null> {
  try {
    if (!(await cacheAvailable())) return null;
    const cache = await caches.open(CACHE_NAME);
    const response = await cache.match(cacheUrl(storagePath));
    return response ? response.arrayBuffer() : null;
  } catch {
    return null;
  }
}

async function cacheDelete(storagePath: string): Promise<void> {
  try {
    if (!(await cacheAvailable())) return;
    const cache = await caches.open(CACHE_NAME);
    await cache.delete(cacheUrl(storagePath));
  } catch {
    // Already gone, or Cache Storage unavailable.
  }
}

async function sha256(buffer: ArrayBuffer): Promise<string> {
  if (typeof crypto === 'undefined' || !crypto.subtle) {
    throw new Error('SHA-256 hashing is not available in this browser.');
  }
  const hash = await crypto.subtle.digest('SHA-256', buffer);
  return Array.from(new Uint8Array(hash))
    .map((byte) => byte.toString(16).padStart(2, '0'))
    .join('');
}

async function blobToArrayBuffer(blob: Blob): Promise<ArrayBuffer> {
  if (typeof blob.arrayBuffer === 'function') {
    return blob.arrayBuffer();
  }

  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(reader.error ?? new Error('Failed to read blob bytes.'));
    reader.onload = () => {
      if (reader.result instanceof ArrayBuffer) {
        resolve(reader.result);
        return;
      }
      reject(new Error('Failed to read blob bytes as an ArrayBuffer.'));
    };
    reader.readAsArrayBuffer(blob);
  });
}

async function writeBytes(storagePath: string, data: ArrayBuffer, contentType: string): Promise<'opfs' | 'cache'> {
  if (await opfsRoot()) {
    try {
      await opfsWrite(storagePath, data);
      return 'opfs';
    } catch {
      // Fall through to Cache Storage when the browser exposes OPFS but denies writes.
    }
  }

  await cacheWrite(storagePath, data, contentType);
  return 'cache';
}

async function deleteStoredBytes(record: CoverBlobRecord): Promise<void> {
  if (record.storage_backend === 'opfs') {
    await opfsDelete(record.storage_path);
    return;
  }
  await cacheDelete(record.storage_path);
}

async function readStoredBytes(record: CoverBlobRecord): Promise<ArrayBuffer | null> {
  return record.storage_backend === 'opfs'
    ? opfsRead(record.storage_path)
    : cacheRead(record.storage_path);
}

export function makeCoverBlobId(batchId: string, itemId: string, side: CoverImportDetectedSide): string {
  return `${safeSegment(batchId)}:${safeSegment(itemId)}:${side}`;
}

export async function storeCoverBlob(input: StoreCoverBlobInput): Promise<CoverBlobRecord> {
  const data = await blobToArrayBuffer(input.blob);
  const hash = await sha256(data);
  const now = input.now ?? new Date().toISOString();
  const mimeType = input.contentType || input.blob.type || 'application/octet-stream';
  const id = makeCoverBlobId(input.batchId, input.itemId, input.side);
  const storagePath = storagePathFor(input, hash);
  const db = await initDB();
  const existing = await db.get('coverBlobRefs', id);

  const backend = await writeBytes(storagePath, data, mimeType);
  if (existing && existing.storage_path !== storagePath) {
    await deleteStoredBytes(existing);
  }

  const record: CoverBlobRecord = {
    id,
    batch_id: input.batchId,
    item_id: input.itemId,
    side: input.side,
    original_filename: input.originalFilename,
    storage_backend: backend,
    storage_path: storagePath,
    sha256: hash,
    size_bytes: data.byteLength,
    mime_type: mimeType,
    created_at: existing?.created_at ?? now,
    updated_at: now,
    status: 'local',
    uploaded_object_uri: null,
    uploaded_at: null,
  };

  await db.put('coverBlobRefs', record);
  return record;
}

export async function getCoverBlob(id: string): Promise<CoverBlobRecord | undefined> {
  const db = await initDB();
  return db.get('coverBlobRefs', id);
}

export async function listCoverBlobs(batchId?: string): Promise<CoverBlobRecord[]> {
  const db = await initDB();
  const records = batchId
    ? await db.getAllFromIndex('coverBlobRefs', 'by-batchId', batchId)
    : await db.getAll('coverBlobRefs');
  return records.sort((a, b) => a.created_at.localeCompare(b.created_at));
}

export async function loadCoverBlob(id: string): Promise<ArrayBuffer | null> {
  const record = await getCoverBlob(id);
  if (!record || record.status === 'deleted') return null;

  const data = await readStoredBytes(record);

  if (!data) {
    await updateCoverBlobStatus(id, 'missing');
    return null;
  }

  return data;
}

export async function loadCoverBlobAsBlob(id: string): Promise<Blob | null> {
  const record = await getCoverBlob(id);
  if (!record || record.status === 'deleted') return null;
  const data = await readStoredBytes(record);
  if (data) {
    return new Blob([data], { type: record.mime_type });
  }

  if (record.uploaded_object_uri) {
    try {
      const blob = await fetchUploadedObjectBlob(record.uploaded_object_uri);
      await updateCoverBlobStatus(id, 'uploaded', {
        uploaded_object_uri: record.uploaded_object_uri,
        uploaded_at: record.uploaded_at ?? new Date().toISOString(),
      });
      return blob;
    } catch {
      // Fall through and mark missing below.
    }
  }

  await updateCoverBlobStatus(id, 'missing');
  return null;
}

export async function loadCoverBlobAsObjectURL(id: string): Promise<string | null> {
  const blob = await loadCoverBlobAsBlob(id);
  return blob ? URL.createObjectURL(blob) : null;
}

export async function updateCoverBlobStatus(
  id: string,
  status: CoverBlobStatus,
  patch: Partial<Pick<CoverBlobRecord, 'uploaded_at' | 'uploaded_object_uri'>> = {},
): Promise<void> {
  const db = await initDB();
  const record = await db.get('coverBlobRefs', id);
  if (!record) return;
  await db.put('coverBlobRefs', {
    ...record,
    ...patch,
    status,
    updated_at: new Date().toISOString(),
  });
}

export async function markCoverBlobUploaded(id: string, objectUri: string, uploadedAt?: string): Promise<void> {
  await updateCoverBlobStatus(id, 'uploaded', {
    uploaded_object_uri: objectUri,
    uploaded_at: uploadedAt ?? new Date().toISOString(),
  });
}

export async function deleteCoverBlob(id: string): Promise<void> {
  const db = await initDB();
  const record = await db.get('coverBlobRefs', id);
  if (!record) return;
  await deleteStoredBytes(record);
  await db.delete('coverBlobRefs', id);
}

export async function clearCoverBlobs(batchId?: string): Promise<number> {
  const records = await listCoverBlobs(batchId);
  await Promise.all(records.map((record) => deleteStoredBytes(record)));
  const db = await initDB();
  await Promise.all(records.map((record) => db.delete('coverBlobRefs', record.id)));
  return records.length;
}

export async function getCoverBlobStorageSummary(): Promise<CoverBlobStorageSummary> {
  const records = await listCoverBlobs();
  return records.reduce<CoverBlobStorageSummary>(
    (summary, record) => {
      summary.total += 1;
      summary[record.status] += 1;
      if (record.status !== 'deleted') {
        summary.bytes += record.size_bytes;
      }
      return summary;
    },
    { total: 0, local: 0, uploaded: 0, missing: 0, deleted: 0, bytes: 0 },
  );
}
