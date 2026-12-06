import { LogOut, Menu, PackageOpen, ScanLine, Settings, Wrench } from 'lucide-react';
import { Link, NavLink, useNavigate } from 'react-router-dom';
import { useAuth } from '../../../contexts/AuthContext';
import { useAccountCapabilities } from '../../../hooks/useAccountCapabilities';
import './TopBar.css';

export interface TopBarProps { onMenuClick?: () => void; }

const navItems = [
  { label: 'Upload', path: '/scan', icon: ScanLine },
  { label: 'Collection', path: '/collection', icon: PackageOpen },
  { label: 'Tools', path: '/tools', icon: Wrench, dealer: true },   // not part of the alpha (M2.9)
];

export default function TopBar({ onMenuClick }: TopBarProps) {
  const { user, email, signOut } = useAuth();
  const navigate = useNavigate();
  const { dealerImport } = useAccountCapabilities();
  const leave = async () => { try { await signOut(); } catch { /* the page is already signed out */ } navigate('/'); };
  return <header className="topbar">
    <div className="topbar__brand-wrap">
      <button type="button" className="topbar__icon-button topbar__menu" onClick={onMenuClick} aria-label="Open menu"><Menu /></button>
      <Link to="/" className="topbar__wordmark" aria-label="GradeCast home"><span>Grade</span><strong>Cast</strong></Link>
    </div>
    <nav className="topbar__nav" aria-label="Primary navigation">
      {navItems.filter(item => dealerImport || !('dealer' in item)).map(({ label, path, icon: Icon }) => <NavLink key={path} to={path} className={({ isActive }) => `topbar__nav-item ${isActive ? 'active' : ''}`}><Icon /><span>{label}</span></NavLink>)}
    </nav>
    <div className="topbar__actions">
      {user ? <Link to="/settings" className="topbar__user"><span className="topbar__avatar">{(email?.[0] ?? 'U').toUpperCase()}</span><span className="topbar__user-copy"><strong>{email?.split('@')[0] ?? 'Member'}</strong></span></Link> : <Link to="/auth" className="topbar__sign-in">Sign in</Link>}
      <Link to="/settings" className="topbar__settings" aria-label="Settings"><Settings /></Link>
      {user && <button type="button" className="topbar__icon-button topbar__sign-out" onClick={() => void leave()} aria-label="Sign out" title="Sign out"><LogOut /></button>}
    </div>
  </header>;
}
