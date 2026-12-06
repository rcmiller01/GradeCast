import { useEffect, useRef, useState } from 'react';
import { NavLink } from 'react-router-dom';
import { MoreVertical } from 'lucide-react';
import { useAuth } from '../contexts/AuthContext';
import { useAccountCapabilities } from '../hooks/useAccountCapabilities';
import { useRecentlyDeletedCount } from '../hooks/useRecentlyDeleted';
import '../routes/CollectionWorkflow.css';

/**
 * The collection's section links. Recently deleted is not a tab (DESIGN.md, "Entry points"): on a
 * desktop it is the last item of the left rail, and on a phone, where the rail is hidden, it is in
 * this More menu with its count. The More button is shown only at phone width.
 */
export function CollectionNav() {
  const { user } = useAuth();
  const deleted = useRecentlyDeletedCount(user?.userId);
  const { dealerImport } = useAccountCapabilities();     // Inventory is listing drafts: not part of the alpha (M2.9)
  const [open, setOpen] = useState(false);
  const menu = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') setOpen(false); };
    const onPress = (event: MouseEvent) => { if (!menu.current?.contains(event.target as Node)) setOpen(false); };
    document.addEventListener('keydown', onKey);
    document.addEventListener('mousedown', onPress);
    return () => { document.removeEventListener('keydown', onKey); document.removeEventListener('mousedown', onPress); };
  }, [open]);
  return <div className="collection-subnav-bar">
    <nav className="collection-subnav" aria-label="Collection sections">
      <NavLink to="/collection" end>All books</NavLink>
      {dealerImport && <NavLink to="/collection/inventory">Inventory</NavLink>}
      <NavLink to="/collection/wantlist">Wantlist</NavLink>
    </nav>
    <div className="collection-more" ref={menu}>
      <button type="button" className="collection-more__button" aria-label="More" aria-haspopup="menu" aria-expanded={open}
        onClick={() => setOpen(value => !value)}><MoreVertical aria-hidden="true" /></button>
      {open && <div className="collection-more__menu" role="menu">
        <NavLink to="/collection/deleted" role="menuitem" onClick={() => setOpen(false)}
          aria-label={deleted > 0 ? `Recently deleted, ${deleted} ${deleted === 1 ? 'comic' : 'comics'}` : 'Recently deleted'}>
          <span>Recently deleted</span>{deleted > 0 && <span className="collection-more__count">{deleted}</span>}
        </NavLink>
      </div>}
    </div>
  </div>;
}
