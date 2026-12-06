import type { HTMLAttributes, ReactNode } from 'react';
import type { AccentLane } from '../Button/Button';
import '../ComicKit.css';

export interface IconTileProps extends HTMLAttributes<HTMLSpanElement> { icon: ReactNode; accentLane?: AccentLane; size?: 'sm' | 'md' | 'lg'; }

export default function IconTile({ icon, accentLane = 'teal', size = 'md', className = '', ...props }: IconTileProps) {
  return <span className={`icon-tile icon-tile--${size} accent-${accentLane} ${className}`} aria-hidden="true" {...props}>{icon}</span>;
}
