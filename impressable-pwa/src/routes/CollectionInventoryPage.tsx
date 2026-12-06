import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { useAuth } from '../contexts/AuthContext';
import { CollectionNav } from '../components/CollectionNav';
import { listInventory, saveInventoryDraft, type InventoryEntry } from '../storage/collectionWorkflowDB';
import { downloadTextFile } from '../utils/download';

export function CollectionInventoryPage() {
  const {user} = useAuth();
  const [loaded, setLoaded] = useState<{owner:string; rows:InventoryEntry[]}>();
  const [query, setQuery] = useState('');
  const [error, setError] = useState('');
  const [editing, setEditing] = useState<string>();
  const [draft, setDraft] = useState('');
  const [message, setMessage] = useState('');
  useEffect(() => {
    let active = true; setLoaded(undefined); setEditing(undefined); setDraft(''); setMessage(''); setError('');
    if (user) void listInventory(user.userId).then(rows => { if(active) setLoaded({owner:user.userId, rows}); })
      .catch(() => { if(active) setError('Could not load inventory.'); });
    return () => {active=false;};
  }, [user?.userId]);
  const rows = loaded?.owner === user?.userId ? loaded?.rows : undefined;
  async function save() {
    if(!user || !editing) return;
    try {
      await saveInventoryDraft(user.userId, editing, draft);
      setLoaded({owner:user.userId, rows:await listInventory(user.userId)});
      setMessage('Listing draft saved on this browser.');
    } catch { setError('Could not save the listing draft.'); }
  }
  return <section className="workflow-page"><CollectionNav /><h1>Inventory</h1>
    <p>Your owned collection, including completed audits, is available here to prepare for sale.</p>
    <p className="workflow-note">Collection items sync across devices. Listing drafts stay in this browser; marketplace publishing is not enabled.</p>
    {!user ? <Link to="/auth">Sign in to view inventory</Link> : <>
      <div className="workflow-search"><label>Search inventory<input value={query} onChange={e=>setQuery(e.target.value)} placeholder="Title, issue, publisher" /></label></div>
      {error && <p role="alert">{error}</p>}{message && <p role="status">{message}</p>}
      {!rows && !error && <p>Loading inventory…</p>}
      {rows?.length === 0 && <p>No books in inventory yet. <Link to="/collection">Choose a book from your collection</Link>.</p>}
      <ul className="workflow-list">{rows?.filter(r=>`${r.item.issue} ${r.item.publisher ?? ''}`.toLowerCase().includes(query.toLowerCase())).map(row=><li key={row.id}>
        <div><strong>{row.item.issue}</strong><p>{row.item.publisher} · {row.item.currentGrade ? `Recorded grade ${row.item.currentGrade}` : 'Grade not recorded in collection copy'}</p><small>{row.listingDraft ? 'Draft saved' : 'Ready to prepare'}</small></div>
        <button onClick={()=>{setEditing(row.id); setMessage(''); setDraft(row.listingDraft ?? `${row.item.issue}\n${row.item.publisher ?? ''}\nApp-estimated grade: ${row.item.currentGrade} (not a certified grade)\n\n${row.item.notes ?? ''}`);}}>Prepare listing</button>
      </li>)}</ul>
      {editing && rows?.some(r=>r.id===editing) && <section className="settings-card"><h2>Listing draft</h2>
        <label htmlFor="inventory-draft">Description for your sales site</label>
        <textarea id="inventory-draft" rows={9} value={draft} onChange={e=>setDraft(e.target.value)} style={{width:'100%',margin:'12px 0'}} />
        <div className="settings-actions"><button onClick={()=>void save()}>Save draft</button>
          <button onClick={()=>downloadTextFile('comic-listing.txt',draft,'text/plain')}>Download draft</button>
          <button disabled title="Real marketplace connections are not configured">Publish to sales site — not connected</button>
          <button onClick={()=>setEditing(undefined)}>Close</button></div>
      </section>}
    </>}
  </section>;
}
