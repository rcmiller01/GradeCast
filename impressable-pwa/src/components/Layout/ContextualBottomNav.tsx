import type { CSSProperties } from 'react';
import { BookOpen, Camera, Clock3, FileUp, History, Settings, Star } from 'lucide-react';
import { NavLink, useLocation } from 'react-router-dom';

// The first tab used to be "Dashboard", a portfolio of estimated values. Prices are off for the alpha (M2.8).
const collectionItems = [
  { label: 'Upload', path: '/scan', icon: FileUp },
  { label: 'Collection', path: '/collection/list', icon: BookOpen },
  { label: 'Wantlist', path: '/collection/wantlist', icon: Star },
  { label: 'History', path: '/collection/history', icon: History },
];
const scanItems = [
  { label: 'Capture', path: '/scan', icon: Camera },
  { label: 'History', path: '/scan/history', icon: Clock3 },
];     // "Guides" opened the tools directory, which is not part of the alpha (M2.9)

export default function ContextualBottomNav() {
  const { pathname } = useLocation();
  const isScan = pathname.startsWith('/scan');
  const items = isScan ? scanItems : collectionItems;
  return <nav aria-label="Section navigation" style={styles.nav}>
    <ul style={{ ...styles.list, gridTemplateColumns: `repeat(${items.length + 1}, 1fr)` }}>
      {items.map(({ label, path, icon: Icon }) => <li key={path}><NavLink to={path} end style={({ isActive }) => ({ ...styles.link, ...(isActive ? styles.active : {}) })}>
        <Icon size={20} strokeWidth={1.8} /><span>{label}</span>
      </NavLink></li>)}
      <li><NavLink to="/settings" style={({ isActive }) => ({ ...styles.link, ...(isActive ? styles.active : {}), ...(pathname !== '/settings' ? styles.settingsIdle : {}) })}>
        <Settings size={20} strokeWidth={1.8} /><span>Settings</span>
      </NavLink></li>
    </ul>
  </nav>;
}

const styles: Record<string, CSSProperties> = {
  nav: { display: 'none', position: 'fixed', right: 0, bottom: 0, left: 0, zIndex: 100, paddingBottom: 'env(safe-area-inset-bottom, 0px)', background: 'var(--surface)', borderTop: '1px solid var(--border)' },
  list: { display: 'grid', gridTemplateColumns: 'repeat(5, 1fr)', minHeight: 56, padding: 0, margin: 0, listStyle: 'none' },
  link: { display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 3, minHeight: 56, color: 'var(--text-secondary)', fontSize: 10, textDecoration: 'none' },
  active: { color: 'var(--accent)', fontWeight: 700 },
  settingsIdle: { opacity: 0.65 },
};

if (typeof document !== 'undefined') {
  const style = document.createElement('style');
  style.textContent = '@media (max-width: 767px) { nav[aria-label="Section navigation"] { display: block !important; } }';
  document.head.appendChild(style);
}
