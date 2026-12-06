import React, { useEffect, useState } from 'react';
import { useLocation } from 'react-router-dom';
import ContextualBottomNav from '../ContextualBottomNav';
import { Sidebar } from '../Sidebar';
import { TopBar } from '../TopBar';
import './AppLayout.css';

export interface AppLayoutProps { children?: React.ReactNode; statusContent?: React.ReactNode; }

const SIDEBAR_COLLAPSED_STORAGE_KEY = 'impressable.sidebar.collapsed.v1';

function loadSidebarCollapsed(): boolean {
  if (typeof window === 'undefined') return false;
  try {
    return window.localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY) === 'true';
  } catch {
    return false;
  }
}

export default function AppLayout({ children, statusContent }: AppLayoutProps) {
  const location = useLocation();
  const [sidebarCollapsed, setSidebarCollapsed] = useState(loadSidebarCollapsed);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  useEffect(() => setMobileMenuOpen(false), [location.pathname]);
  useEffect(() => {
    try {
      window.localStorage.setItem(SIDEBAR_COLLAPSED_STORAGE_KEY, String(sidebarCollapsed));
    } catch {
      // Navigation still works when browser storage is unavailable.
    }
  }, [sidebarCollapsed]);
  return <div className={`app-layout ${sidebarCollapsed ? 'app-layout--collapsed' : ''}`}>
    <TopBar onMenuClick={() => setMobileMenuOpen(true)} />
    <Sidebar isCollapsed={sidebarCollapsed} onToggleCollapse={() => setSidebarCollapsed(value => !value)} />
    {mobileMenuOpen && <div className="mobile-menu-overlay" onClick={() => setMobileMenuOpen(false)}><div className="mobile-menu" onClick={event => event.stopPropagation()}><Sidebar /></div></div>}
    <div className="app-main">{statusContent}<main className="app-content">{children}</main></div>
    <ContextualBottomNav />
  </div>;
}
