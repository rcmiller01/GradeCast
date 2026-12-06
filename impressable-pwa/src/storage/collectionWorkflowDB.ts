import { openDB, type DBSchema } from 'idb';
import { getAllCollectionItems } from './collectionDB';
import type { CollectionItem } from '../types/collection';

export interface CatalogIssue {
  gcd_id: string; title: string; issue_number: string; publisher: string;
  year?: number; publication_date?: string; variant?: string; source: 'gcd';
}
export interface InventoryEntry { owner: string; id: string; item: CollectionItem; addedAt: number; listingDraft?: string; serverBacked?: boolean; }
export interface WantedEntry { owner: string; id: string; issue: CatalogIssue; addedAt: number; }
interface WorkflowDB extends DBSchema {
  inventory: {key: [string, string]; value: InventoryEntry; indexes: {'by-owner': string}};
  wantlist: {key: [string, string]; value: WantedEntry; indexes: {'by-owner': string}};
}
const connect = () => openDB<WorkflowDB>('gradecast-collection-workflow', 1, {upgrade(db) {
  for (const name of ['inventory', 'wantlist'] as const) {
    db.createObjectStore(name, {keyPath: ['owner', 'id']}).createIndex('by-owner', 'owner');
  }
}});
function requireOwner(owner: string) { if (!owner.trim()) throw new Error('Sign in to save account data'); }
export async function addToInventory(owner: string, item: CollectionItem) {
  requireOwner(owner);
  const db = await connect();
  try {
    const tx = db.transaction('inventory', 'readwrite');
    // Same collection copy is idempotent; distinct copies of an issue remain separate.
    if (!await tx.store.get([owner, item.id])) await tx.store.add({owner, id: item.id, item, addedAt: Date.now()});
    await tx.done;
  } finally { db.close(); }
}
export async function listInventory(owner: string) {
  requireOwner(owner);
  const items = (await getAllCollectionItems(owner)).filter(item => item.collectionState === 'owned');
  const db = await connect();
  try {
    const local = await db.getAllFromIndex('inventory', 'by-owner', owner);
    const merged = new Map(local.filter(row => !row.serverBacked).map(row => [row.id, row]));
    for (const item of items) {
      const saved = local.find(row => row.id === item.id);
      merged.set(item.id, {owner, id:item.id, item, addedAt:item.dateAdded,
        listingDraft:saved?.listingDraft, serverBacked:true});
    }
    return [...merged.values()];
  } finally { db.close(); }
}
export async function saveInventoryDraft(owner: string, id: string, listingDraft: string) {
  requireOwner(owner);
  const current = (await listInventory(owner)).find(row => row.id === id);
  const db = await connect();
  try {
    const tx = db.transaction('inventory', 'readwrite');
    const row = await tx.store.get([owner, id]) ?? current;
    if (!row) throw new Error('Inventory item not found');
    await tx.store.put({...row, listingDraft});
    await tx.done;
  } finally { db.close(); }
}
export async function addToWantlist(owner: string, issue: CatalogIssue) {
  requireOwner(owner); const db = await connect();
  try { await db.put('wantlist', {owner, id: issue.gcd_id, issue, addedAt: Date.now()}); } finally { db.close(); }
}
export async function listWantlist(owner: string) {
  requireOwner(owner); const db = await connect();
  try { return await db.getAllFromIndex('wantlist', 'by-owner', owner); } finally { db.close(); }
}
/** Take one entry out of this browser's own wantlist (used once it is saved to the account on the server). */
export async function removeFromLocalWantlist(owner: string, id: string) {
  requireOwner(owner); const db = await connect();
  try { await db.delete('wantlist', [owner, id]); } finally { db.close(); }
}
