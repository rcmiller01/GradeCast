import type { HTMLAttributes } from 'react';
import type { AccentLane } from '../Button/Button';
import '../ComicKit.css';

export interface StatusPillProps extends HTMLAttributes<HTMLSpanElement> { accentLane?: AccentLane; }

export default function StatusPill({ accentLane = 'teal', className = '', ...props }: StatusPillProps) {
  return <span className={`status-pill accent-${accentLane} ${className}`} {...props} />;
}
