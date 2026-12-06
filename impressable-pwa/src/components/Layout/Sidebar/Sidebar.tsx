import { BarChart3, BookOpen, Boxes, ChevronLeft, ChevronRight, ClipboardCheck, Clock3, FileUp, FolderUp, ListPlus, Settings, SlidersHorizontal, Trash2, Wrench } from 'lucide-react';
import { Fragment } from 'react';
import { NavLink, useNavigate } from 'react-router-dom';
import { PremiumUpsellCard } from '../../UI';
import './Sidebar.css';
import { CaptureQueueBadge } from '../../Status/CaptureQueueBadge';
import { useAccountCapabilities } from '../../../hooks/useAccountCapabilities';
import { useRecentlyDeletedCount } from '../../../hooks/useRecentlyDeleted';
import { useAuth } from '../../../contexts/AuthContext';

const groups = [
  { label: 'Workspace', items: [
    { label: 'Upload a comic', path: '/scan', icon: FileUp },
    { label: 'Audit queue', path: '/audit-queue', icon: ClipboardCheck },
    { label: 'Collection', path: '/collection', icon: BookOpen },
    { label: 'Inventory', path: '/collection/inventory', icon: SlidersHorizontal, dealer: true },   // listing drafts: not part of the alpha (M2.9)
    { label: 'Wantlist', path: '/collection/wantlist', icon: ListPlus },
    { label: 'History', path: '/history', icon: Clock3 },
    // Last in its group and below a divider (DESIGN.md, "Entry points"), so it never mixes with the rest.
    { label: 'Recently deleted', path: '/collection/deleted', icon: Trash2, divided: true },
  ] },
  { label: 'Tools', items: [
    { label: 'ROI calculator', path: '/roi', icon: BarChart3, dealer: true },   // figures the app made up: dealers only (M2.8)
    { label: 'Quick listing', path: '/listing', icon: FileUp, dealer: true },
    { label: 'Pressing services', path: '/pressing', icon: Wrench, dealer: true },
  ] },
  { label: 'Operations', items: [
    { label: 'Batch grading', path: '/batch', icon: Boxes },
    { label: 'Bulk & folder import', path: '/bulk-import', icon: FolderUp },
    { label: 'Local audit workspace', path: '/audit', icon: ClipboardCheck },
  ] },
];

export interface SidebarProps { isCollapsed?: boolean; onToggleCollapse?: () => void; }

export default function Sidebar({ isCollapsed = false, onToggleCollapse }: SidebarProps) {
  const navigate = useNavigate();
  const { dealerImport } = useAccountCapabilities();
  const { user } = useAuth();
  const deletedCount = useRecentlyDeletedCount(user?.userId);
  return <aside className={`sidebar ${isCollapsed ? 'sidebar--collapsed' : ''}`}>
    <div className="sidebar__scroll">
      {groups.filter(group => group.label === 'Workspace' || dealerImport).map(group => <div className="sidebar__group" key={group.label}>
        {!isCollapsed && <span className="sidebar__label">{group.label}</span>}
        <nav aria-label={group.label}>{group.items.filter(item => dealerImport || !('dealer' in item)).map(({ label, path, icon: Icon, ...more }) => <Fragment key={path}>{'divided' in more && <hr className="sidebar__divider" role="separator" />}<NavLink to={path} end={path === '/collection'} title={isCollapsed ? label : undefined} className={({ isActive }) => `sidebar__item ${path.startsWith('/collection/') && !('divided' in more) ? 'sidebar__subitem' : ''} ${isActive ? 'active' : ''}`}><Icon />{!isCollapsed && <span>{label}</span>}{!isCollapsed && path === '/audit-queue' && <CaptureQueueBadge />}{!isCollapsed && path === '/collection/deleted' && deletedCount > 0 && <span className="capture-queue-badge" aria-label={`${deletedCount} comics in Recently deleted`}>{deletedCount}</span>}</NavLink></Fragment>)}</nav>
      </div>)}
      {!isCollapsed && dealerImport && <PremiumUpsellCard onAction={() => navigate('/upgrade')} />}
    </div>
    <div className="sidebar__footer">
      <NavLink to="/settings" className={({ isActive }) => `sidebar__item ${isActive ? 'active' : ''}`}><Settings />{!isCollapsed && <span>Settings</span>}</NavLink>
      {onToggleCollapse && <button type="button" className="sidebar__collapse" onClick={onToggleCollapse} aria-label={isCollapsed ? 'Expand sidebar' : 'Collapse sidebar'}>{isCollapsed ? <ChevronRight /> : <ChevronLeft />}</button>}
    </div>
  </aside>;
}
