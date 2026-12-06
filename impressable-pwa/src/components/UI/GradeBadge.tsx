import type { HTMLAttributes } from 'react';
import { gradeInfo } from '../../utils/gradeBands';
import { useGradeScale } from '../../api/gradeScale';

export type GradeBadgeSize = 'small' | 'large' | 'hero';
export type GradeSource = 'ai' | 'human' | 'raw' | 'blocked';

export interface GradeBadgeProps extends HTMLAttributes<HTMLSpanElement> {
  grade?: number | null;
  size?: GradeBadgeSize;
  source?: GradeSource;
}

export function GradeBadge({ grade, size = 'small', source = 'human', className = '', ...props }: GradeBadgeProps) {
  const scale = useGradeScale();
  const graded = grade != null && source !== 'raw' && source !== 'blocked';
  const bandNo = graded ? gradeInfo(grade).band : undefined;
  const value = graded ? grade.toFixed(1) : '—';
  // The label comes from the node's served scale (never a table in this app). Until the scale has loaded the
  // number prints alone; the band colour still carries meaning because the number is always beside it.
  const rung = graded ? scale?.labelFor(grade) : undefined;
  const label = source === 'blocked' ? '' : source === 'raw' ? 'RAW' : rung?.short ?? '';
  const aria = graded ? [`${source === 'ai' ? 'AI grade' : 'Grade'} ${value}`, rung?.label].filter(Boolean).join(', ') : value;

  return (
    <span {...props} className={`grade-badge grade-badge--pill grade-badge--${size} ${className}`.trim()} data-band={bandNo} aria-label={aria}>
      <span className="grade-badge__value">{value}</span>
      {label && <span className="grade-badge__label">{label}</span>}
    </span>
  );
}

export default GradeBadge;
