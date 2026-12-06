import type { ReactNode } from 'react';
import { DefectDot, type DefectSeverity } from './DefectDot';
import { GradeBadge, type GradeSource } from './GradeBadge';

export type SlabCardState = 'raw' | 'ai' | 'human' | 'blocked' | 'loading';
export type Pressability = 'high' | 'medium' | 'low';
export interface SlabCardProps {
  title?: string;
  issue?: string;
  coverUrl?: string;
  grade?: number | null;
  state?: SlabCardState;
  defects?: DefectSeverity[];
  notes?: string;
  date?: string;
  sourceIcon?: ReactNode;
  pressability?: Pressability;
  className?: string;
}

const sourceForState: Record<Exclude<SlabCardState, 'loading'>, GradeSource> = { raw: 'raw', ai: 'ai', human: 'human', blocked: 'blocked' };

export function SlabCard({ title, issue, coverUrl, grade, state = 'raw', defects = [], notes, date, sourceIcon, pressability, className = '' }: SlabCardProps) {
  if (state === 'loading') {
    return <article className={`slab-card slab-card--loading ${className}`.trim()} aria-busy="true" aria-label="Loading comic">
      <div className="slab-card__cover slab-card__cover--loading" />
      <div className="slab-card__title slab-card__cover--loading" />
      <div className="slab-card__notes slab-card__cover--loading" />
    </article>;
  }

  const isHighGrade = grade != null && grade >= 9;
  const source = sourceForState[state];
  const displayGrade = state === 'blocked' ? null : grade;
  const displayTitle = [title, issue].filter(Boolean).join(' ');

  return <article className={`slab-card ${isHighGrade ? 'slab-card--high' : ''} ${state === 'blocked' ? 'slab-card--blocked' : ''} ${className}`.trim()}>
    <div className="slab-card__cover">
      {coverUrl ? <img src={coverUrl} alt={displayTitle || 'Comic cover'} /> : <div aria-hidden="true" />}
      <div className="slab-card__grade"><GradeBadge grade={displayGrade} source={source} size="large" /></div>
    </div>
    <h3 className="slab-card__title">{displayTitle || 'Untitled comic'}</h3>
    <div className="slab-card__defects" aria-label={`${defects.length} defects`}>
      {defects.map((severity, index) => <DefectDot key={`${severity}-${index}`} severity={severity} />)}
    </div>
    {notes && <p className="slab-card__notes">{notes}</p>}
    <footer className="slab-card__footer">
      <span className="slab-card__source">{date}{sourceIcon}</span>
      {pressability && <span className={`slab-card__pressability slab-card__pressability--${pressability}`}>{pressability[0].toUpperCase() + pressability.slice(1)}</span>}
    </footer>
  </article>;
}

export default SlabCard;
