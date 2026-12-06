import { BarChart3, BookOpen, ClipboardCheck, Settings } from 'lucide-react';
import { NavLink } from 'react-router-dom';
import './BottomNav.css';

const navItems = [
  { label: 'Collection', path: '/collection', icon: BookOpen },
  { label: 'Tools', path: '/tools', icon: BarChart3 },
  { label: 'Queue', path: '/audit-queue', icon: ClipboardCheck },
  { label: 'Settings', path: '/settings', icon: Settings },
];

export interface BottomNavProps { className?: string; }

export default function BottomNav({ className = '' }: BottomNavProps) {
  return <nav className={`bottom-nav ${className}`} aria-label="Mobile navigation"><ul className="bottom-nav__list">{navItems.map(({ label, path, icon: Icon }) => <li key={path}><NavLink to={path} className={({ isActive }) => `bottom-nav__link ${isActive ? 'active' : ''}`}><Icon /><span>{label}</span></NavLink></li>)}</ul></nav>;
}
