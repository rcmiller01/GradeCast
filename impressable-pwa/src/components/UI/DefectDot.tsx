import type { HTMLAttributes } from 'react';

export type DefectSeverity = 'low' | 'medium' | 'high';
export interface DefectDotProps extends HTMLAttributes<HTMLSpanElement> { severity?: DefectSeverity; tooltip?: string; }

export function DefectDot({ severity = 'low', tooltip, title, className = '', ...props }: DefectDotProps) {
  return <span {...props} className={`defect-dot defect-dot--${severity} ${className}`.trim()} title={tooltip ?? title} role={tooltip || title ? 'img' : undefined} aria-label={tooltip ?? title} />;
}

export default DefectDot;
