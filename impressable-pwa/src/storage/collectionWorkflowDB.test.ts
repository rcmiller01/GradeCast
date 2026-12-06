import { describe, expect, it, vi } from 'vitest';
import { addToInventory, listInventory, saveInventoryDraft, addToWantlist, listWantlist, type CatalogIssue } from './collectionWorkflowDB';
import type { CollectionItem } from '../types/collection';

vi.mock('./collectionDB',()=>({getAllCollectionItems:vi.fn(async()=>[])}));

describe('local collection workflow',()=>{
  it('persists distinct copies, deduplicates repeated adds, and isolates owners',async()=>{
    const owner=crypto.randomUUID(); const item={id:'copy-1',issue:'Synthetic #1'} as CollectionItem;
    await Promise.all([addToInventory(owner,item),addToInventory(owner,item)]);
    await addToInventory(owner,{...item,id:'copy-2'});
    await saveInventoryDraft(owner,'copy-1','My listing draft');
    await addToInventory(owner,item);
    expect((await listInventory(owner))).toHaveLength(2);
    expect((await listInventory(owner))[0].listingDraft).toBe('My listing draft');
    expect(await listInventory('foreign-'+owner)).toEqual([]);
    await expect(saveInventoryDraft('foreign-'+owner,'copy-1','bad')).rejects.toThrow();
    await expect(addToInventory('',item)).rejects.toThrow();
  });
  it('persists GCD identities without duplicate wantlist entries',async()=>{
    const owner=crypto.randomUUID(); const issue={gcd_id:'456',title:'Synthetic',issue_number:'1',publisher:'Test',source:'gcd'} as CatalogIssue;
    await addToWantlist(owner,issue); await addToWantlist(owner,issue);
    expect((await listWantlist(owner)).map(r=>r.issue)).toEqual([issue]);
    expect(await listWantlist('foreign-'+owner)).toEqual([]);
  });
});
