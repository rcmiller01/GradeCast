import type { ReactNode } from 'react';

export interface ActionBarProps { children: ReactNode; className?: string; }
export function ActionBar({ children, className = '' }: ActionBarProps) {
  return <div className={`action-bar ${className}`.trim()}>{children}</div>;
}
export default ActionBar;
