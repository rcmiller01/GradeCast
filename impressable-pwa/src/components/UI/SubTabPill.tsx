import type { ButtonHTMLAttributes, ReactNode } from 'react';

export interface SubTabPillProps extends ButtonHTMLAttributes<HTMLButtonElement> { active?: boolean; }
export function SubTabPill({ active = false, className = '', ...props }: SubTabPillProps) {
  return <button {...props} type={props.type ?? 'button'} className={`sub-tab-pill sub-tab-pill--${active ? 'active' : 'inactive'} ${className}`.trim()} aria-pressed={active} />;
}

export function SubTabPillRow({ children, className = '' }: { children: ReactNode; className?: string }) {
  return <div className={`sub-tab-pills ${className}`.trim()}>{children}</div>;
}
export default SubTabPill;
